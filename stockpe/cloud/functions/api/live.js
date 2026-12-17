// Cloudflare Pages Function：盤中即時價 /api/live?codes=2330,TWII（雲端版；本機版是 pe/live.py，回傳格式相同）。
// 每次有人問就向證交所即時行情（mis）抓；同一組代號的結果在 Cloudflare 快取 50 秒（快取能不能用視網域而定，用不了就每次抓）。
// 盤中某一刻沒有成交時：用最佳買價，再不行用賣價、開盤價（雲端沒有上一次的成交價可沿用）。
const MIS = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp';
const INDEX = {TWII: 'tse_t00.tw', TWOII: 'otc_o00.tw'};
const BACK = {t00: 'TWII', o00: 'TWOII'};
const num = x => { const v = parseFloat(x); return v > 0 ? v : null; };
const first = s => num(String(s || '').split('_')[0]);
const json = (obj, maxAge) => new Response(JSON.stringify(obj), {
  headers: {'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': `public, max-age=${maxAge}`}});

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

// 加權指數到目前為止的累積成交金額（億元），5 分鐘抓一次（估全日量用，不用更密）；13:25 後 50 秒。和本機 pe/live.py 的 _fetch_vol 相同。
// 證交所忙的時候要 20 秒以上才回（2026/12/16 實測），所以最多等 3 秒，還沒回就先用上一筆、在背景抓完存起來給下一輪用。
// vt 是那一筆的時刻，頁面照它換算，所以舊幾分鐘也正確。
async function indexVolume(today, hm, origin, waitUntil){
  const cache = caches.default, key = new Request(`${origin}/__vol2/TWII`);
  let old = null;
  try { const hit = await cache.match(key); if(hit){ const v = await hit.json(); if(v.d === today) old = v; } } catch(e) {}
  if(old && Date.now() - old.at < (hm < 1325 ? 290e3 : 50e3)) return old;
  const job = (async () => {
    try {
      const r = await fetch(`https://mis.twse.com.tw/stock/api/getChartOhlcStatis.jsp?ex=tse&ch=t00.tw&fqy=1&_=${Date.now()}`,
                            {cf: {cacheTtl: 0}, signal: AbortSignal.timeout(25000)});
      if(!r.ok) return old;
      const s = (await r.json()).staticObj, v = Math.round(s.tz / 1e7) / 10;
      if(!s.key.endsWith(String(today)) || !(v > 0)) return old;
      const n = new Date(Date.now() + 8 * 3600e3);
      const out = {d: today, v, vt: n.getUTCHours() * 10000 + n.getUTCMinutes() * 100 + n.getUTCSeconds(), at: Date.now()};
      await cache.put(key, json(out, 6 * 3600));
      return out;
    } catch(e) { return old; }
  })();
  waitUntil(job);
  return Promise.race([job, new Promise(ok => setTimeout(() => ok(old), 3000))]);
}

export async function onRequestGet({request, env, waitUntil}){
  const url = new URL(request.url);
  const asked = (url.searchParams.get('codes') || '').split(','), wantAI = asked.includes('AI');
  const codes = [...new Set(asked.filter(c => INDEX[c] || /^\d{4}$/.test(c)))].slice(0, 120);
  const tp = new Date(Date.now() + 8 * 3600e3);       // 台北時間
  const hm = tp.getUTCHours() * 100 + tp.getUTCMinutes(), wd = tp.getUTCDay();
  const open = wd >= 1 && wd <= 5 && hm >= 900 && hm <= 1335;
  const today = tp.getUTCFullYear() * 10000 + (tp.getUTCMonth() + 1) * 100 + tp.getUTCDate();
  const out = {open, date: null, time: null, error: null, every: 60, q: {}};
  if(!codes.length && !wantAI) return json(out, 60);

  const cache = caches.default, key = new Request(`${url.origin}/__live/${[...codes].sort().join(',')}${wantAI ? '+AI' : ''}`);
  try { const hit = await cache.match(key); if(hit) return hit; } catch(e) {}

  let markets = {};
  try { markets = await (await env.ASSETS.fetch(new URL('/data/markets.json', url.origin))).json(); } catch(e) {}
  const keys = codes.map(c => INDEX[c] || (markets[c] ? `${markets[c] === 'otc' ? 'otc' : 'tse'}_${c}.tw` : null)).filter(Boolean);
  for(let i = 0; i < keys.length; i += 100){          // 一次超過 100 檔會回傳空的
    try {
      // 證交所對 Cloudflare 機房的連線時好時壞（2026/12/03 實測同一組代號有時 HTTP 520、有時正常），最多試 4 次。
      const u = `${MIS}?ex_ch=${encodeURIComponent(keys.slice(i, i + 100).join('|'))}&json=1&delay=0`;
      let r;
      for(let k = 0; k < 4; k++){
        if(k) await new Promise(ok => setTimeout(ok, 300 * k));
        try { r = await fetch(`${u}&_=${Date.now()}`, {cf: {cacheTtl: 0}, signal: AbortSignal.timeout(8000)}); } catch(e) { continue; }
        if(r.ok) break;
      }
      if(!r || !r.ok) throw new Error(r ? `HTTP ${r.status}` : '逾時');
      const txt = await r.text();
      let j; try { j = JSON.parse(txt); } catch(e) { throw new Error('非 JSON：' + txt.slice(0, 80)); }
      for(const x of j.msgArray || []){
        const code = BACK[x.c] || x.c, d = parseInt(x.d, 10);
        if(d !== today) continue;
        const c = num(x.z) || first(x.b) || first(x.a) || num(x.o);
        if(!c) continue;
        const o = num(x.o) || c, h = num(x.h) || c, l = num(x.l) || c;
        out.q[code] = {d, t: String(x.t || '').slice(0, 5), c, o, h: Math.max(h, c), l: Math.min(l, c),
                       v: INDEX[code] ? null : Math.round(num(x.v) || 0), y: num(x.y)};
      }
    } catch(e) { out.error = '即時行情暫時抓不到'; out.why = String(e && e.message || e).slice(0, 160); }
  }
  const ts = Object.values(out.q).map(x => x.t).sort();
  if(ts.length){ out.date = today; out.time = ts[ts.length - 1]; }
  const [ai, vol] = await Promise.all([      // 兩個同時抓，比較快
    wantAI && wd >= 1 && wd <= 5 ? aiInputs(today, String(Math.floor(hm / 100)).padStart(2, '0') + ':' + String(hm % 100).padStart(2, '0')) : null,
    out.q.TWII ? indexVolume(today, hm, url.origin, p => waitUntil(p)) : null]);
  if(ai) out.q.AI = ai; else if(wantAI && wd >= 1 && wd <= 5) out.ai_error = aiErr || '國際行情不齊';
  if(vol) Object.assign(out.q.TWII, {v: vol.v, vt: vol.vt});
  const res = json(out, out.error ? 0 : open || out.ai_error ? 50 : 600);   // 國際行情抓不到時只快取 50 秒
  if(!out.error) try { await cache.put(key, res.clone()); } catch(e) {}   // 失敗的結果不快取
  return res;
}
