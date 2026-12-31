// Cloudflare Pages Function：盤中即時價 /api/live?codes=2330,TWII（雲端版；本機版是 pe/live.py，來源、回傳格式相同）。
// 先問鉅亨網行情，抓不到或缺的再問證交所即時行情（mis）：mis 同一組代號會重複回 30–60 秒前的同一份（2026/12/31 實測）。
// 兩邊都有好幾台主機、偶爾回比較舊的值，所以和上一次的結果比，時間較早的不要。
// 指數、個股、AI、WORLD（國際行情頁）各自快取在 Cloudflare：很多人同時看也只向來源問一次；來源慢時先給上一次的值。
const CNYES = 'https://ws.api.cnyes.com/ws/api/v1/quote/quotes/';
const MIS = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp';
const INDEX = {TWII: ['TWS:TSE01:INDEX', 'tse_t00.tw'], TWOII: ['TWS:OTC01:INDEX', 'otc_o00.tw']};
const BACK = {t00: 'TWII', o00: 'TWOII'};
// 國際行情頁：[鉅亨代號, 換成當地交易日的時差（小時）]
const WORLD = {'^SOX': ['GI:SOX:INDEX', -4], '^IXIC': ['GI:IXIC:INDEX', -4], '^GSPC': ['GI:INX:INDEX', -4], TSM: ['USS:TSM:STOCK', -4],
               '^N225': ['GI:NKY:INDEX', 9], '^KS11': ['GI:KOSPI:INDEX', 9], 'TWD=X': ['FX:USDTWD:FOREX', 8], 'DX-Y.NYB': ['GI:DXY:INDEX', -4]};
const num = x => { const v = parseFloat(x); return v > 0 ? v : null; };
const first = s => num(String(s || '').split('_')[0]);
const json = (obj, maxAge) => new Response(JSON.stringify(obj), {
  headers: {'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': maxAge ? `public, max-age=${maxAge}` : 'no-store'}});
const at8 = ts => { const n = new Date(ts * 1000 + 8 * 3600e3); return {d: ymd(n), s: n.getUTCHours() * 10000 + n.getUTCMinutes() * 100 + n.getUTCSeconds()}; };
const hhmm = s => `${String(Math.floor(s / 10000)).padStart(2, '0')}:${String(Math.floor(s / 100) % 100).padStart(2, '0')}`;

// AI 合理價的即時輸入（和本機 pe/live.py 的 _ai_inputs 相同）：[Yahoo 代號, 是否用台灣今天以前的收盤]。
// 順序與 pe/ailine.py 的 SERIES 相同；美國商品日期用 −4 小時、匯率用 +1 小時換成當地交易日（見 ailine.DAY_OFF）。
const AI_SERIES = [['^SOX', 1], ['^IXIC', 1], ['^GSPC', 1], ['^VIX', 1], ['^TNX', 1], ['BZ=F', 1], ['DX-Y.NYB', 1],
                   ['TWD=X', 1], ['^KS11', 0], ['^N225', 0]];
// Yahoo 常對 Cloudflare 回 429（太多請求）。這時改讀 GitHub Actions 平日 06:10 起抓好的行情（cloud/quotes，見 README「雲端版」）。
const QUOTES = 'https://raw.githubusercontent.com/AaronHsiehIsCute/market-quotes/main/quotes.json';
let aiErr = null;
async function aiInputs(today, hhmm){
  const url = 'https://query1.finance.yahoo.com/v8/finance/spark?symbols=' +
    AI_SERIES.map(x => encodeURIComponent(x[0])).join(',') + '&range=5d&interval=1d';
  let j = null;
  for(let k = 0; k < 3 && !j; k++){
    if(k) await new Promise(ok => setTimeout(ok, 400 * k));
    try {
      const r = await fetch(url);
      if(r.ok) j = await r.json(); else { aiErr = 'HTTP ' + r.status; if(r.status === 429) break; }
    } catch(e) { aiErr = String(e && e.message || e).slice(0, 120); }
  }
  if(j){
    const bars = {};
    for(const [sym, lag] of AI_SERIES){
      const s = j[sym]; if(!s || !s.timestamp) return savedInputs(today);
      const off = sym === 'TWD=X' ? 3600 : lag ? -4 * 3600 : 0;
      bars[sym] = s.timestamp.map((t, i) => [ymd(new Date((t + off) * 1000)), s.close[i]]).filter(b => b[1]);
    }
    const v = pickInputs(bars, today, hhmm);
    if(v) return v;
  }
  return savedInputs(today);
}
// 台灣今天 05:30（美股收盤後）以後抓的才算今天的。盤中 08:00–14:30 每 30 分鐘抓一次（stockpe-timer），
// 韓日用抓到當時的盤中價（和本機一樣，頁面顯示「盤中 HH:MM」）；14:47 那次是韓日收盤（2026/12/16 起）。
async function savedInputs(today){
  try {
    const r = await fetch(QUOTES, {cf: {cacheTtl: 300}});
    if(!r.ok) throw new Error('HTTP ' + r.status);
    const q = await r.json(), at = new Date(new Date(q.at).getTime() + 8 * 3600e3);
    const hm = at.getUTCHours() * 100 + at.getUTCMinutes();
    if(ymd(at) !== today || hm < 530) throw new Error('今天的還沒抓到');
    return pickInputs(q.series, today, at.toISOString().slice(11, 16));
  } catch(e) { aiErr = `${aiErr || ''}；備用行情：${String(e && e.message || e).slice(0, 80)}`; return null; }
}
const weekend = d => [0, 6].includes(new Date(Date.UTC(Math.floor(d / 10000), Math.floor(d / 100) % 100 - 1, d % 100)).getUTCDay());
// 週末的是期貨週日晚盤的盤中值，不用。bars：{代號: [[yyyymmdd, 收盤], …]}。live：韓日是否用到今天的價格
function pickInputs(bars, today, hhmm){
  const x = {}; let live = false;
  for(const [sym, lag] of AI_SERIES){
    const bs = lag ? bars[sym].filter(b => b[0] < today && !weekend(b[0])) : bars[sym];
    if(!bs.length) return null;
    const [d, c] = bs[bs.length - 1];
    if(!lag && d === today) live = true;
    x[sym] = c;
  }
  return {d: today, t: hhmm, live, x};
}
const ymd = dt => dt.getUTCFullYear() * 10000 + (dt.getUTCMonth() + 1) * 100 + dt.getUTCDate();

async function ask(symbols){
  const r = await fetch(CNYES + symbols.join(','), {cf: {cacheTtl: 0}, headers: {'User-Agent': 'Mozilla/5.0'}, signal: AbortSignal.timeout(5000)});
  if(!r.ok) throw new Error('HTTP ' + r.status);
  return ((await r.json()).data || []).filter(x => x && typeof x === 'object' && num(x['6']) && x['200007']);
}
async function cnyes(codes){
  const key = Object.fromEntries(codes.map(c => [INDEX[c] ? INDEX[c][0] : `TWS:${c}:STOCK`, c])), out = {};
  for(const x of await ask(Object.keys(key))){
    const code = key[x['0']]; if(!code) continue;
    const {d, s} = at8(x['200007']), c = num(x['6']), v = num(x['200067']);
    out[code] = {d, s, t: hhmm(s), c, o: num(x['19']) || c, h: Math.max(num(x['12']) || c, c), l: Math.min(num(x['13']) || c, c), y: num(x['21']),
                 ...(INDEX[code] ? {v: v ? Math.round(v / 1e7) / 10 : null, vt: v ? s : null} : {v: Math.round(num(x['200013']) || 0)})};
  }
  return out;
}
// 備援。某一刻沒有成交時：沿用上一筆，再不行用最佳買價、賣價、開盤價
async function mis(codes, old, env, origin){
  let markets = {};
  try { markets = await (await env.ASSETS.fetch(new URL('/data/markets.json', origin))).json(); } catch(e) {}
  const keys = codes.map(c => INDEX[c] ? INDEX[c][1] : markets[c] ? `${markets[c] === 'otc' ? 'otc' : 'tse'}_${c}.tw` : null).filter(Boolean), out = {};
  for(let i = 0; i < keys.length; i += 100){          // 一次超過 100 檔會回傳空的
    const u = `${MIS}?ex_ch=${encodeURIComponent(keys.slice(i, i + 100).join('|'))}&json=1&delay=0`;
    let r = null;                                     // 證交所對 Cloudflare 機房的連線時好時壞，試兩次
    for(let k = 0; k < 2 && !(r && r.ok); k++) try { r = await fetch(u, {cf: {cacheTtl: 0}, signal: AbortSignal.timeout(6000)}); } catch(e) {}
    if(!r || !r.ok) throw new Error(r ? `HTTP ${r.status}` : '逾時');
    for(const x of (await r.json()).msgArray || []){
      const code = BACK[x.c] || x.c, d = parseInt(x.d, 10), s = parseInt(String(x.t || '').replace(/:/g, ''), 10);
      const p = old[code] && old[code].d === d ? old[code] : {}, c = num(x.z) || p.c || first(x.b) || first(x.a) || num(x.o);
      if(!d || !s || !c) continue;
      out[code] = {d, s, t: x.t.slice(0, 5), c, o: num(x.o) || c, h: Math.max(num(x.h) || c, c), l: Math.min(num(x.l) || c, c), y: num(x.y),
                   ...(INDEX[code] ? {v: p.v || null, vt: p.vt || null} : {v: Math.round(num(x.v) || 0)})};
    }
  }
  return out;
}
// 和上一次的合併：時間較早的不要；09:00 前是試撮，不算
function newer(old, got){
  const out = {...old};
  for(const [k, q] of Object.entries(got)){ const p = out[k];
    if(q.s >= 90000 && (!p || q.d > p.d || (q.d === p.d && q.s >= p.s))) out[k] = q; }
  return out;
}
async function prices(codes, old, env, origin){
  let got = {}, why = null;
  try { got = await cnyes(codes); } catch(e) { why = '鉅亨 ' + String(e && e.message || e).slice(0, 80); }
  const miss = codes.filter(c => !got[c] && !(old[c] && !why));
  if(miss.length) try { got = {...await mis(miss, old, env, origin), ...got}; } catch(e) { why = `${why || ''}；證交所 ${String(e && e.message || e).slice(0, 80)}`; }
  if(why && !Object.keys(got).length) throw new Error(why);
  return newer(old, got);
}
async function world(old, today){
  const back = Object.fromEntries(Object.entries(WORLD).map(([k, v]) => [v[0], k])), out = {...old};
  const saved = async () => {       // VIX、殖利率、油價鉅亨沒有：用 GitHub 平日早上起每 30 分鐘存一次的行情；鉅亨連不上時全部用它
    const q = await (await fetch(QUOTES, {cf: {cacheTtl: 300}})).json(), ts = Math.floor(new Date(q.at) / 1000);
    for(const [sym, b] of Object.entries(q.series)) if(b.length > 1 && !(out[sym] && out[sym].src))
      out[sym] = {d: b[b.length - 1][0], s: ts, t: hhmm(at8(ts).s), c: b[b.length - 1][1], y: b[b.length - 2][1], on: false};
  };
  try { await saved(); } catch(e) {}
  try {
    for(const x of await ask(Object.keys(back))){
      const sym = back[x['0']], ts = x['200007']; if(!sym || (out[sym] && out[sym].src && out[sym].s > ts)) continue;
      out[sym] = {d: ymd(new Date((ts + WORLD[sym][1] * 3600) * 1000)), s: ts, t: hhmm(at8(ts).s), c: num(x['6']), y: num(x['21']), src: 1, on: x['800041'] === 2};
    }
  } catch(e) { for(const k in out) delete out[k].src; }
  return Object.keys(out).length ? out : null;
}

export async function onRequestGet({request, env, waitUntil}){
  const url = new URL(request.url), asked = (url.searchParams.get('codes') || '').split(',');
  const codes = [...new Set(asked.filter(c => INDEX[c] || /^\d{4}$/.test(c)))].slice(0, 120);
  const tp = new Date(Date.now() + 8 * 3600e3), hm = tp.getUTCHours() * 100 + tp.getUTCMinutes(), wd = tp.getUTCDay(), today = ymd(tp);       // 台北時間
  const week = wd >= 1 && wd <= 5, open = week && hm >= 900 && hm <= 1335, ttl = open ? 4500 : 240e3;
  const out = {open, date: null, time: null, error: null, q: {}}, cache = caches.default;
  // 一組資料：ttl 內用快取；過期就重抓，上一次的還算新時最多等 2.5 秒，抓慢了先給上一次的、在背景存好給下一輪
  async function group(name, ttl, load){
    const key = new Request(`${url.origin}/__live3/${name}`); let old = null;
    try { const hit = await cache.match(key); if(hit) old = await hit.json(); } catch(e) {}
    const age = old ? Date.now() - old.at : Infinity;
    if(age < ttl) return old.v;
    const job = (async () => {
      const v = await load(old ? old.v : {});
      if(v) try { await cache.put(key, json({at: Date.now(), v}, 12 * 3600)); } catch(e) {}
      return v || (old && old.v);
    })().catch(e => { out.why = String(e && e.message || e).slice(0, 200); if(!old) out.error = '即時行情暫時抓不到'; return old && old.v; });
    waitUntil(job);
    return age < 60e3 ? Promise.race([job, new Promise(ok => setTimeout(() => ok(old.v), 2500))]) : job;
  }
  const ix = codes.filter(c => INDEX[c]).sort(), st = codes.filter(c => !INDEX[c]).sort();
  const [a, b, ai, w] = await Promise.all([
    ix.length ? group('ix/' + ix.join(','), ttl, old => prices(ix, old, env, url.origin)) : null,
    st.length ? group('st/' + st.join(','), ttl, old => prices(st, old, env, url.origin)) : null,
    asked.includes('AI') && week ? group('ai/' + today, 50e3, () => aiInputs(today, hhmm(hm * 100))) : null,
    asked.includes('WORLD') ? group('world', 12e3, old => world(old, today)) : null]);
  for(const [k, q] of Object.entries({...a, ...b})) if(q.d === today) out.q[k] = q;
  const s = Math.max(0, ...Object.values(out.q).map(x => x.s));
  if(s){ out.date = today; out.time = hhmm(s); }
  if(ai) out.q.AI = ai; else if(asked.includes('AI') && week) out.ai_error = aiErr || '國際行情不齊';
  if(w) out.q.WORLD = w;
  return json(out, 0);
}
