const $ = s => document.querySelector(s);

// ---- 雲端靜態站（Cloudflare Pages）：`stockpe.py export` 會在本檔開頭加上 const STATIC = true ----
// 網頁照常呼叫 /api/...，這裡改讀匯出的 /data/...json；盤中即時價 /api/live 由 Pages Function 處理，照常送出。
const IS_STATIC = typeof STATIC !== 'undefined' && STATIC === true;
function staticPath(p, q){
  let m;
  if(['/api/cheap', '/api/track', '/api/watch', '/api/backtest', '/api/status', '/api/ailine', '/api/world', '/api/rotation', '/api/flowcast', '/api/checkup', '/api/names'].includes(p))
    return '/data/' + p.slice(5) + '.json';
  if(p === '/api/screen') return `/data/screen_${q.get('mq') === '1' ? 1 : 4}.json`;
  if(p === '/api/chipsrank') return `/data/chipsrank_${['5', '20'].includes(q.get('days')) ? q.get('days') : 1}.json`;
  if((m = /^\/api\/index\/(TWII|TWOII)$/.exec(p))) return `/data/index_${m[1]}.json`;
  if((m = /^\/api\/(stock|chips|peers)\/(\d{4})$/.exec(p))) return `/data/${m[1]}/${m[2]}.json`;
  return null;
}
if(IS_STATIC){
  const raw = window.fetch.bind(window);
  const reply = (obj, status = 200) => new Response(JSON.stringify(obj), {status, headers: {'Content-Type': 'application/json'}});
  let names = null;
  const allNames = async () => names || (names = await raw('/data/names.json').then(r => r.json()));
  // 自選清單：登入 Google 的人存在帳號裡（cloud/functions/api/watch.js，電腦、手機同一份）；
  // 沒登入就存在每個人自己的瀏覽器（localStorage），互不影響；第一次用時以站上匯出的清單當起點
  const WKEY = 'stockpe_watch';
  const wLoad = async () => {
    try { const v = JSON.parse(localStorage.getItem(WKEY)); if(Array.isArray(v)) return v; } catch(e) {}
    const d = await raw('/data/watch.json').then(r => r.ok ? r.json() : {items: []}).catch(() => ({items: []}));
    return d.items.map(({code, added}) => ({code, added}));
  };
  const wNamed = async items => { const m = new Map(await allNames()); return items.map(x => ({...x, name: m.get(x.code) || ''})); };
  const today = () => { const d = new Date(Date.now() + 8 * 3600e3); return +d.toISOString().slice(0, 10).replace(/-/g, ''); };
  async function watchApi(opt){
    let login = null;
    try {
      const r = await raw('/api/watch', opt), j = await r.json();
      if(j.account) return reply(j.items ? {...j, items: await wNamed(j.items)} : j, r.status);
      login = j.login || null;
    } catch(e) {}     // 沒有雲端函式（例如本機預覽匯出的網站）就只用瀏覽器存的
    let items = await wLoad();
    if(!opt || !opt.method || opt.method === 'GET') return reply({items: await wNamed(items), editable: true, local: true, login});
    let b = {}; try { b = JSON.parse(opt.body || '{}'); } catch(e) {}
    const s = String(b.code || '').trim().slice(0, 20), hit = (await allNames()).find(([c, n]) => c === s || n === s);
    const code = hit ? hit[0] : s;
    if(b.action === 'add'){
      if(!hit) return reply({error: '找不到這檔股票'}, 404);
      if(!items.some(x => x.code === code)) items.push({code, added: today()});
    } else {
      if(!items.some(x => x.code === code)) return reply({error: '找不到這檔股票'}, 404);
      items = items.filter(x => x.code !== code);
    }
    try { localStorage.setItem(WKEY, JSON.stringify(items)); }
    catch(e){ return reply({error: '這個瀏覽器不允許儲存（可能是無痕模式）'}, 500); }
    return reply({code, items: await wNamed(items), editable: true, local: true, login});
  }
  // 登入／登出：登入時把這個瀏覽器存的自選併進帳號，之後瀏覽器這份清空（共用電腦登出後不會留下別人的清單）
  window.accountLogin = async credential => {
    const r = await raw('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({credential})});
    const j = await r.json(); if(!r.ok) throw new Error(j.error || '登入失敗');
    let local = null; try { local = JSON.parse(localStorage.getItem(WKEY)); } catch(e) {}
    if(Array.isArray(local) && local.length){
      const m = await raw('/api/watch', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({action: 'merge', items: local})});
      if(m.ok) localStorage.setItem(WKEY, '[]');
    } else if(!Array.isArray(local)) localStorage.setItem(WKEY, '[]');
    return j.user;
  };
  window.accountLogout = () => raw('/api/logout', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
  window.fetch = async (u, opt) => {
    if(typeof u !== 'string' || !u.startsWith('/api/') || u.startsWith('/api/live')) return raw(u, opt);
    const url = new URL(u, location.origin);
    if(url.pathname === '/api/watch') return watchApi(opt);
    if(['/api/login', '/api/logout'].includes(url.pathname)) return raw(u, opt);
    if(opt && opt.method && opt.method !== 'GET') return reply({error: '雲端版只能看'}, 403);
    if(url.pathname === '/api/search'){      // 和伺服器同樣的規則：代號或名稱完全相同優先，再來是名稱包含
      const s = (url.searchParams.get('q') || '').trim().slice(0, 20);
      if(!s) return reply([]);
      await allNames();
      const hit = names.filter(([c, n]) => c === s || n === s || n.includes(s))
        .sort((a, b) => (b[0] === s) - (a[0] === s) || (b[1] === s) - (a[1] === s) || a[0].localeCompare(b[0]));
      return reply(hit.slice(0, 8).map(([code, name]) => ({code, name})));
    }
    const f = staticPath(url.pathname, url.searchParams);
    return f ? raw(f) : reply({error: 'not found'}, 404);
  };
}
// Google 登入按鈕：載入 Google 官方登入元件，登入成功後呼叫 done(user)
function googleButton(el, clientId, done, fail, look = {}){
  const go = () => {
    google.accounts.id.initialize({client_id: clientId, auto_select: false, cancel_on_tap_outside: true,
      callback: r => accountLogin(r.credential).then(done, e => fail(e.message))});
    google.accounts.id.renderButton(el, {type: 'standard', theme: isDark() ? 'filled_black' : 'outline', size: 'medium',
      text: 'signin_with', shape: 'pill', locale: 'zh-TW', ...look});
  };
  if(window.google && google.accounts) return go();
  const sc = document.createElement('script');
  sc.src = 'https://accounts.google.com/gsi/client'; sc.async = true; sc.onload = go;
  sc.onerror = () => fail('Google 登入元件載入失敗（可能被擋廣告的外掛擋住）');
  document.head.appendChild(sc);
}
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const num = (x, n=2) => x == null ? '<span class="mut">–</span>' : Number(x).toFixed(n);
const pct = (x, n=1) => x == null ? '<span class="mut">–</span>' :
  `<span class="${x > 0 ? 'up' : x < 0 ? 'down' : ''}">${x > 0 ? '+' : ''}${(x*100).toFixed(n)}%</span>`;
const dstr = d => { const s = String(d); return `${s.slice(0,4)}/${s.slice(4,6)}/${s.slice(6)}`; };
const ymstr = ym => `${String(ym).slice(0,4)}/${String(ym).slice(4)}`;

// 明暗模式：預設跟系統；開關選過就記在瀏覽器（html[data-theme]），頁首的 <script> 會在畫面出現前先套用
const DARK_MQ = matchMedia('(prefers-color-scheme: dark)');
const isDark = () => { const t = document.documentElement.dataset.theme; return t ? t === 'dark' : DARK_MQ.matches; };
// 圖表在主題改變時重畫（系統切換或按開關）
function onTheme(cb){ DARK_MQ.addEventListener('change', cb); window.addEventListener('themechange', cb); }
function setTheme(t){
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem('theme', t); } catch(e) {}
  syncThemeSwitch();
  window.dispatchEvent(new Event('themechange'));
}
function syncThemeSwitch(){
  const b = $('#themesw'); if(!b) return;
  const d = isDark();
  b.setAttribute('aria-checked', String(d));
  b.title = d ? '切換為明亮模式' : '切換為深色模式';
}
// 圖表共用：滑鼠滾輪留給頁面捲動，按住 Ctrl 再滾才縮放；觸控單指也留給頁面，雙指縮放
const TOUCHED = matchMedia('(pointer: coarse)').matches;
const ZOOM = {type: 'inside', zoomOnMouseWheel: 'ctrl', moveOnMouseWheel: false, ...(TOUCHED ? {moveOnMouseMove: false, preventDefaultMouseMove: false} : {})};
const numFont = () => css('--f-num') || 'sans-serif';
const upDn = v => v > 0 ? 'up' : v < 0 ? 'down' : '';
const spc = (v, n = 1) => v == null ? '–' : `${v > 0 ? '+' : ''}${(v * 100).toFixed(n)}%`;
// 估值尺：滑塊＝目前在近 5 年每日本益比中的位置（左便宜、右貴），細線＝中位數
const ruler = (pct, tip = '') => pct == null ? '<span class="mut">–</span>'
  : `<span class="rl" title="${tip || `5 年位階 ${pct.toFixed(0)}%（0% 最便宜，100% 最貴）；細線是中位數`}"><i></i><b style="left:${Math.max(2, Math.min(98, pct))}%"></b></span>`;
const pxBlock = (px, diff, prev) => `<b>${px >= 10000 ? px.toLocaleString(undefined, {minimumFractionDigits: 2}) : num(px)}</b>` + (diff == null ? ''
  : `<span>${diff > 0 ? '▲' : diff < 0 ? '▼' : ''} ${Math.abs(diff).toFixed(2)} (${diff > 0 ? '+' : ''}${(diff / prev * 100).toFixed(2)}%)</span>`);

function seg(id, cb){
  $(id).addEventListener('click', e => {
    const b = e.target.closest('button'); if(!b) return;
    $(id).querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    cb(Number(b.dataset.v));
  });
}
async function loadStatus(){
  const s = await (await fetch('/api/status')).json();
  const q = s.eps_q ? `${s.eps_q[0]}Q${s.eps_q[1]}` : '–';
  $('#status').innerHTML = `股價 ${s.price_date ? dstr(s.price_date).slice(5) : '–'}・營收 ${s.rev_month ? ymstr(s.rev_month) : '–'}・季報 ${q}`;
  $('#status').title = `最新月營收 ${s.rev_count} 家已公布；最新季報 ${s.eps_q ? s.eps_q[2] : '–'} 家已公布`;
  PRICE_DATE = s.price_date || 0;
  liveTag();
}

const NAV = [['/cheap', '選股'], ['/world', '國際'], ['/chips', '法人'], ['/stock', '個股']];   // 回測驗證不放選單：從選股頁「怎麼選出來的」連過去
function renderHeader(active){
  const links = NAV.map(([h, t]) => `<a href="${h}" class="${h === active ? 'on' : ''}">${t}</a>`).join('');
  document.body.insertAdjacentHTML('afterbegin', `<header id="hdr">
    <div class="top"><a class="brand" href="/cheap">即時本益比</a><nav>${links}</nav><span class="sp"></span>
      <form id="search"><span class="qwrap"><input id="q" placeholder="代號或名稱${TOUCHED ? '' : '　按 / 搜尋'}" autocomplete="off" aria-label="查個股"
        role="combobox" aria-autocomplete="list" aria-controls="qsug" aria-expanded="false">
        <div id="qsug" role="listbox" class="hide"></div></span></form>
      <button type="button" id="themesw" role="switch" aria-label="深色模式">◐</button>
      <div id="acctHdr" class="acct-hdr"></div></div>
    <div id="mk"><button class="c" data-ix="TWII" title="看加權指數 K 線與 AI 合理價"><b>加權</b></button><button class="c" data-ix="TWOII" title="看櫃買指數 K 線"><b>櫃買</b></button>
      <span class="c" id="mkAi"></span><span class="c" id="mkVol"></span><span class="c mut" id="status">載入中…</span></div>
  </header><nav id="bn">${links}</nav>`);
  syncThemeSwitch();
  $('#themesw').addEventListener('click', () => setTheme(isDark() ? 'light' : 'dark'));
  DARK_MQ.addEventListener('change', syncThemeSwitch);
  // 點大盤條的指數：選股頁直接換圖，其他頁帶過去
  $('#mk').addEventListener('click', e => {
    const b = e.target.closest('[data-ix]'); if(!b) return;
    if(active === '/cheap') dispatchEvent(new CustomEvent('pickindex', {detail: b.dataset.ix}));
    else location.href = '/cheap#' + b.dataset.ix;
  });
  addEventListener('keydown', e => {
    if(e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
    e.preventDefault(); $('#q').focus();
  });
  searchBox();
  loadStatus();
  pctCalc();
  mktLoad();
  if(IS_STATIC) accountHeader();
}
// 右上角帳號（雲端版）：沒登入顯示 Google 登入按鈕；登入後顯示帳號與登出。登入、登出後重新整理，各頁的自選一起換
async function accountHeader(){
  const el = $('#acctHdr');
  let w; try { w = await fetch('/api/watch').then(r => r.json()); } catch(e){ return; }
  if(w.account){
    const who = (w.user && w.user.email || '').split('@')[0] || '已登入';
    el.innerHTML = `<span class="mut" title="自選清單存在 ${esc(w.user && w.user.email || 'Google 帳號')}">${esc(who)}</span><button type="button" id="hdrOut">登出</button>`;
    $('#hdrOut').onclick = async () => { await accountLogout(); location.reload(); };
  } else if(w.login){
    el.innerHTML = '<span id="hdrIn" title="用 Google 帳號登入後，自選清單跟著帳號走，電腦、手機同一份"></span>';
    googleButton($('#hdrIn'), w.login, () => location.reload(), m => { el.innerHTML = `<span class="mut">${esc(m)}</span>`; },
      {size: 'medium', text: 'signin'});
  }
}
// ---- 財報公布日標記（像 TradingView 的 E）：K 線、河流圖底下一排小方塊 ----
// dates：圖上每一格的日期（遞增）；reports：[[公布日, '2026Q3'], …]。公布日落在哪一格（第一個 ≥ 公布日的格子）就標在那。
function reportMarks(dates, reports){
  const out = new Map(); if(!reports || !dates.length) return out;
  let i = 0;
  for(const [d, q] of reports){
    if(d < dates[0] || d > dates[dates.length - 1]) continue;
    while(i < dates.length && dates[i] < d) i++;
    if(i < dates.length) out.set(i, (out.get(i) ? out.get(i) + '、' : '') + q);
  }
  return out;
}
// 疊在圖最下緣的 E：用一條隱藏的 0–1 座標軸，價格怎麼縮放都固定在底部
function reportSeries(marks, xAxisIndex, yAxisIndex){
  const acc = css('--accent'), surface = css('--surface');
  return {id: 'reports', type: 'scatter', name: '財報公布', xAxisIndex, yAxisIndex, silent: true, z: 6,
    data: [...marks.keys()].map(i => [i, 0.04]), symbol: 'roundRect', symbolSize: [15, 14],
    itemStyle: {color: surface, borderColor: acc, borderWidth: 1.2},
    label: {show: true, position: 'inside', formatter: 'E', color: acc, fontSize: 9.5, fontWeight: 700}};
}

// 右上角搜尋：邊打邊列出符合的個股（代號開頭、名稱開頭優先，再來是名稱包含），↑↓ 選、Enter 開、Esc 關
let NAMES = null;
async function stockNames(){
  if(!NAMES) NAMES = await fetch('/api/names').then(r => r.ok ? r.json() : []).catch(() => []);
  return NAMES;
}
function matchStocks(list, s, n = 10){
  s = s.trim().toUpperCase(); if(!s) return [];
  const rank = ([c, nm]) => { const u = nm.toUpperCase();
    return c === s ? 0 : u === s ? 1 : c.startsWith(s) ? 2 : u.startsWith(s) ? 3 : u.includes(s) ? 4 : 9; };
  return list.map(x => [rank(x), x]).filter(([r]) => r < 9)
    .sort((a, b) => a[0] - b[0] || a[1][1].length - b[1][1].length || a[1][0].localeCompare(b[1][0])).slice(0, n).map(x => x[1]);
}
function searchBox(){
  const q = $('#q'), box = $('#qsug'), form = $('#search');
  let hits = [], sel = 0;
  const esc = t => t.replace(/[&<>]/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;'}[ch]));
  const mark = (t, s) => { const i = t.toUpperCase().indexOf(s.toUpperCase());
    return i < 0 ? esc(t) : esc(t.slice(0, i)) + '<b>' + esc(t.slice(i, i + s.length)) + '</b>' + esc(t.slice(i + s.length)); };
  const close = () => { box.classList.add('hide'); q.setAttribute('aria-expanded', 'false'); };
  const draw = () => {
    const s = q.value.trim();
    if(!s){ close(); return; }
    box.innerHTML = hits.length ? hits.map(([c, n], i) =>
      `<div role="option" data-i="${i}" class="${i === sel ? 'on' : ''}" aria-selected="${i === sel}"><span class="qc">${mark(c, s)}</span>${mark(n, s)}</div>`).join('')
      : `<div class="qnone">找不到「${esc(s)}」</div>`;
    box.classList.remove('hide'); q.setAttribute('aria-expanded', 'true');
  };
  q.addEventListener('focus', () => stockNames());
  q.addEventListener('input', async () => { hits = matchStocks(await stockNames(), q.value); sel = 0; draw(); });
  q.addEventListener('keydown', e => {
    if(box.classList.contains('hide') || !hits.length){ if(e.key === 'Escape') close(); return; }
    if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){
      e.preventDefault(); sel = (sel + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % hits.length; draw();
    } else if(e.key === 'Escape') close();
  });
  q.addEventListener('blur', () => setTimeout(close, 150));
  box.addEventListener('mousedown', e => {
    const el = e.target.closest('[data-i]'); if(!el) return;
    e.preventDefault(); go(hits[+el.dataset.i][0]);
  });
  const go = code => { close(); q.value = ''; q.blur(); openStock(code); };
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const v = q.value.trim(); if(!v) return;
    if(!hits.length) hits = matchStocks(await stockNames(), v);
    if(!hits.length){ draw(); return; }
    go(hits[Math.min(sel, hits.length - 1)][0]);
  });
}
// 右下角漲跌幅計算機：輸入起始價與目標價算漲跌幅；也可以反過來輸入漲跌幅算目標價
function pctCalc(){
  document.body.insertAdjacentHTML('beforeend', `<div id="pcalc">
    <div class="pc-panel" role="dialog" aria-label="漲跌幅計算">
      <div class="pc-head"><b>漲跌幅計算</b><button class="pc-x" title="關閉（Esc）">✕</button></div>
      <label>起始價 <input id="pcA" type="number" step="any" inputmode="decimal"></label>
      <button class="pc-swap" title="起始價與目標價互換">⇅</button>
      <label>目標價 <input id="pcB" type="number" step="any" inputmode="decimal"></label>
      <label>漲跌幅 <span class="pc-pct"><input id="pcP" type="number" step="any" inputmode="decimal"><i>%</i></span></label>
      <div class="pc-out" id="pcOut"></div>
      <div class="pc-hint mut">改目標價算漲跌幅；改漲跌幅算目標價</div>
    </div>
    <button class="pc-btn" title="漲跌幅計算機">%</button></div>`);
  const box = $('#pcalc'), A = $('#pcA'), B = $('#pcB'), P = $('#pcP'), out = $('#pcOut');
  const num = el => el.value === '' ? null : Number(el.value);
  const fmt = v => (+v.toFixed(v !== 0 && Math.abs(v) < 10 ? 4 : 2)).toLocaleString(undefined, {maximumFractionDigits: 4});
  function show(){
    const a = num(A), b = num(B);
    if(!(a > 0) || b == null){ out.innerHTML = ''; return; }
    const d = b - a, r = d / a, cls = d > 0 ? 'up' : d < 0 ? 'down' : '';
    // 反向：從目標價回到起始價要漲／跌多少（例如跌 50% 要漲 100% 才回本）
    const back = b > 0 ? a / b - 1 : null;
    out.innerHTML = `<div class="${cls}"><b>${d > 0 ? '+' : ''}${(r * 100).toFixed(2)}%</b>　${d > 0 ? '+' : ''}${fmt(d)}</div>` +
      (back == null || d === 0 ? '' : `<div class="mut">從目標價回到起始價需 ${back > 0 ? '+' : ''}${(back * 100).toFixed(2)}%</div>`);
  }
  const save = () => { try { localStorage.setItem('pcalc', JSON.stringify([A.value, B.value])); } catch(e) {} };
  A.addEventListener('input', () => { const a = num(A), p = num(P);
    if(a > 0 && B.value === '' && p != null) B.value = +(a * (1 + p / 100)).toFixed(4);
    const b = num(B); P.value = a > 0 && b != null ? +((b / a - 1) * 100).toFixed(2) : ''; show(); save(); });
  B.addEventListener('input', () => { const a = num(A), b = num(B); P.value = a > 0 && b != null ? +((b / a - 1) * 100).toFixed(2) : ''; show(); save(); });
  P.addEventListener('input', () => { const a = num(A), p = num(P); if(a > 0 && p != null) B.value = +(a * (1 + p / 100)).toFixed(4); show(); save(); });
  box.querySelector('.pc-swap').addEventListener('click', () => { [A.value, B.value] = [B.value, A.value]; B.dispatchEvent(new Event('input')); });
  const open = v => { box.classList.toggle('open', v); if(v) setTimeout(() => (A.value ? B : A).focus(), 180); };
  box.querySelector('.pc-btn').addEventListener('click', () => open(!box.classList.contains('open')));
  box.querySelector('.pc-x').addEventListener('click', () => open(false));
  box.addEventListener('keydown', e => { if(e.key === 'Escape'){ open(false); e.stopPropagation(); } });
  try { const s = JSON.parse(localStorage.getItem('pcalc')); if(s){ A.value = s[0] || ''; B.value = s[1] || ''; B.dispatchEvent(new Event('input')); } } catch(e) {}
}
// 開個股頁：同一個分頁，按上一頁回到清單原來的位置；要另開分頁就 Ctrl＋點一下
function openStock(code, e){
  if(e && (e.ctrlKey || e.metaKey || e.button === 1)) window.open('/stock#' + code, '_blank');
  else if(location.pathname === '/stock'){ location.hash = code; scrollTo(0, 0); }
  else location.href = '/stock#' + code;
}
function sortRows(rows, key, dir, textKeys = ['code', 'name', 'industry']){
  return rows.sort((a, b) => {
    const x = a[key], y = b[key];
    if(x == null) return 1; if(y == null) return -1;
    return (textKeys.includes(key) ? String(x).localeCompare(String(y)) : x - y) * dir;
  });
}

// ---- 盤中即時報價（/api/live）----
// 整頁只有一個輪詢：頁首、清單、個股圖要的代號合成一次請求，上一次回來才問下一次，不會互相搶。
// codes()：要追蹤的代號陣列（指數用 TWII／TWOII）；cb(res)：res = {open, time, q: {代號: {d, s, t, c, o, h, l, v, y}}, ch: 有新值的代號 Set}
// every：盤中幾秒更新一次。收盤後改 5 分鐘（always：不管台股開不開盤都照 every）；連不上時間隔加倍，最多 1 分鐘；分頁在背景時不問。
// 時間比手上那筆早的報價不用。回傳的函式呼叫後立即重抓（例如換股票）。
const HUB = {subs: [], q: {}, timer: 0, busy: false, again: false, fails: 0};
function livePoll(codes, cb, every = 5, always = false){
  const s = {codes, cb, every, always, due: 0};
  HUB.subs.push(s); hubPlan(0);
  return () => { s.due = 0; hubPlan(0); };
}
function hubPlan(ms){ clearTimeout(HUB.timer); HUB.timer = setTimeout(hubTick, ms); }
async function hubTick(){
  if(document.hidden) return;
  if(HUB.busy){ HUB.again = true; return; }
  const t0 = Date.now(), subs = HUB.subs.filter(s => s.due <= t0 + 400), list = subs.map(s => s.codes()), cs = [...new Set(list.flat())];
  let j = null;
  if(cs.length){
    HUB.busy = true; HUB.again = false;
    try {
      const ac = new AbortController(), tm = setTimeout(() => ac.abort(), 15000);
      const r = await fetch('/api/live?codes=' + cs.join(','), {signal: ac.signal}); if(r.ok) j = await r.json();
      clearTimeout(tm);
    } catch(e) {}
    HUB.busy = false; HUB.fails = j ? 0 : HUB.fails + 1;
  }
  // 收盤後每 5 分鐘；開盤前算好 09:00 剛過就問
  const tp = new Date(t0 + 8 * 3600e3), toOpen = ((9 * 3600 + 5) - (tp.getUTCHours() * 3600 + tp.getUTCMinutes() * 60 + tp.getUTCSeconds())) * 1000;
  const idle = toOpen > 0 && toOpen < 300e3 ? toOpen : 300e3;
  if(j){
    j.ch = new Set();
    for(const [k, q] of Object.entries(j.q)){
      const p = HUB.q[k];
      if(q.s && p && (q.d < p.d || (q.d === p.d && q.s < p.s))) j.q[k] = p;
      else { if(!q.s || !p || q.s !== p.s || q.c !== p.c || q.d !== p.d) j.ch.add(k); HUB.q[k] = q; }
    }
    liveTag(j);
  }
  subs.forEach((s, i) => {
    s.due = t0 + (!j && cs.length ? Math.min(60, 5 * 2 ** HUB.fails) * 1000 : !j || j.open || s.always ? s.every * 1000 : idle);
    if(j && list[i].length) try { s.cb(j); } catch(e) { console.error(e); }
  });
  if(HUB.subs.length) hubPlan(HUB.again ? 0 : Math.max(1000, Math.min(...HUB.subs.map(s => s.due)) - Date.now()));
}
document.addEventListener('visibilitychange', () => { if(!document.hidden){ HUB.subs.forEach(s => { s.due = 0; }); hubPlan(0); } });
// 頁首狀態列：盤中顯示「盤中 HH:MM」，收盤後（資料庫還沒寫入今天）顯示「今日 HH:MM」
let LIVE_TAG = null, LIVE_J = null, PRICE_DATE = 0, LIVE_OPEN = false;   // 狀態列重寫時（loadStatus）要把標籤接回去
function liveTag(j){
  if(j){ LIVE_OPEN = !!j.open; if(!j.time && LIVE_J) return; LIVE_J = j; } else j = LIVE_J;
  const st = $('#status'); if(!st || !j) return;
  let t = LIVE_TAG;
  if(!t){ t = LIVE_TAG = document.createElement('span'); t.id = 'liveTag'; t.className = 'tag'; t.style.marginLeft = '8px'; }
  if(!t.isConnected) st.appendChild(t);
  // 資料庫已經有今天的正式收盤時就不顯示（頁面也不會再疊即時價）
  const ix = HUB.q.TWII, tm = ix && ix.d === j.date ? String(ix.s).padStart(6, '0').replace(/(..)(..)(..)/, '$1:$2:$3') : j.time;
  t.classList.toggle('hide', !j.time || !(j.date > PRICE_DATE));
  t.textContent = j.open ? `盤中 ${tm}` : `今日 ${j.time}`;
  t.title = j.open ? '盤中即時價，每 5 秒更新一次（櫃買指數約每分鐘有新值）。入選狀態仍以收盤價判斷' : '今天的最後成交價；正式收盤價會在每日更新後寫入';
}
// 把即時報價疊到日 K 資料最後：資料庫還沒有今天才加一根，之前加過的就更新。
// raw = {d, o, h, l, c, v}；extra：要跟著延長一格（沿用最後一個值）的其他陣列
function mergeLive(raw, q, extra = []){
  const n = raw.d.length - 1;
  if(!q || n < 0 || q.d < raw.d[n]) return false;
  if(q.d === raw.d[n]){
    if(raw.liveD !== q.d) return false;      // 資料庫已經有今天的正式收盤
    raw.c[n] = q.c; raw.o[n] = q.o; raw.h[n] = q.h; raw.l[n] = q.l; if(raw.v) raw.v[n] = q.v;
  } else {
    raw.d.push(q.d); raw.c.push(q.c); raw.o.push(q.o); raw.h.push(q.h); raw.l.push(q.l); if(raw.v) raw.v.push(q.v);
    extra.forEach(a => a.push(a[a.length - 1]));
    raw.liveD = q.d;
  }
  raw.liveT = q.t; raw.liveVT = q.vt;
  return true;
}
// 個股資料（/api/stock）疊上即時價：每日陣列（推估 EPS 等）都跟著延長一格
function mergeStock(cur, q){
  const N = cur.dates.length, own = ['dates', 'close', 'open', 'high', 'low', 'vol'];
  const extra = Object.keys(cur).filter(k => !own.includes(k) && Array.isArray(cur[k]) && cur[k].length === N).map(k => cur[k]);
  const R = {d: cur.dates, c: cur.close, o: cur.open, h: cur.high, l: cur.low, v: cur.vol, liveD: cur.liveD};
  if(!mergeLive(R, q, extra)) return false;
  cur.liveD = R.liveD; cur.liveT = R.liveT;
  return true;
}
const kRaw = cur => ({key: cur.code, d: cur.dates, o: cur.open, h: cur.high, l: cur.low, c: cur.close, v: cur.vol, reports: cur.reports,
                      liveD: cur.liveD, liveT: cur.liveT});

// ---- 大盤 ----
// 成交金額和近 20 個交易日平均比。盤中：用近 20 日「到這個時刻通常已成交幾成」（pace，見 pe/volpace.py）換算成預估全日量
// 門檻取自近半年的分布；09:15 前誤差太大不顯示，10:00 前標「初估」
const VOL_LEVELS = [[1.3, '爆量'], [1.1, '出量'], [0.9, '正常'], [0.75, '偏少'], [0, '量縮']], VOL_FROM = 91500;
function paceFrac(P, vt){       // vt = HHMMSS
  const t = Math.floor(vt / 100), min = h => Math.floor(h / 100) * 60 + h % 100, m = min(t) + vt % 100 / 60;
  if(t >= 1330) return 1;
  let k = P.t.length - 1; while(k >= 0 && min(P.t[k]) > m) k--;
  if(k < 0) return null;
  if(P.t[k] >= 1325) return P.frac[k];        // 13:25 起集合競價，13:30 才一次成交
  return P.frac[k] + (P.frac[k + 1] - P.frac[k]) * (m - min(P.t[k])) / (min(P.t[k + 1]) - min(P.t[k]));
}
function volInfo(raw, i, live){
  const b = raw.v.slice(Math.max(0, i - 20), i).filter(x => x > 0), v = raw.v[i];
  if(b.length < 15 || !(v > 0)) return null;
  const avg = b.reduce((a, x) => a + x, 0) / b.length;
  let r = v / avg, est = null;
  if(live && raw.liveVT < 133000){
    if(!raw.pace || raw.liveVT < VOL_FROM) return null;
    r = v / paceFrac(raw.pace, raw.liveVT) / raw.pace.avg; est = r * avg;
  } else if(live && raw.pace) r = v / raw.pace.avg;
  return {r, est, v, lab: VOL_LEVELS.find(x => r >= x[0])[1], pre: est && raw.liveVT < 100000 ? '初估' : '預估',
    tip: est ? '照近 20 個交易日的盤中節奏，用目前的累積成交金額估今天全日量' : '和前 20 個交易日的平均成交金額比'};
}
function volNote(raw, i, live){
  const V = volInfo(raw, i, live); if(!V) return '';
  return ` <span class="tag" title="${V.tip}">${V.est ? `${V.pre}全日 ${Math.round(V.est).toLocaleString()} 億，` : ''}月均量的 ${Math.round(V.r * 100)}%・${V.lab}</span>`;
}
// 大盤資料（加權、櫃買、AI 合理價）與即時價只有一份：頁首的大盤條和選股頁的大盤圖共用
const MKT = {raw: {}, ai: null, aiNow: null, live: null, p: null, subs: []};
function mktLoad(){
  return MKT.p || (MKT.p = (async () => {
    const get = u => fetch(u).then(r => r.ok ? r.json() : null).catch(() => null);
    const [a, b, ai] = await Promise.all([get('/api/index/TWII'), get('/api/index/TWOII'), get('/api/ailine')]);
    for(const [v, p] of [['TWII', a], ['TWOII', b]])
      if(p && p.d) MKT.raw[v] = {key: '^' + v, d: p.d, o: p.o, h: p.h, l: p.l, c: p.c, v: p.v, pace: p.pace};
    MKT.ai = ai && ai.latest ? ai : null;
    if(MKT.raw.TWII && MKT.ai) MKT.raw.TWII.ai = MKT.ai;
    mktStrip();
    livePoll(() => ['TWII', 'TWOII', 'AI'], j => { MKT.live = j; mktLive(); });
  })());
}
function mktLive(){
  const ch = {};
  for(const v of ['TWII', 'TWOII']){ const R = MKT.raw[v], q = MKT.live.q[v];
    if(R && q && R.liveS !== q.s && mergeLive(R, q)){ R.liveS = q.s; ch[v] = 1; } }
  // 收盤價先進資料庫、成交金額還沒公布時（顯示成 0），先用即時的累積成交金額
  for(const v of ['TWII', 'TWOII']){
    const R = MKT.raw[v], q = MKT.live.q[v], n = R ? R.d.length - 1 : -1;
    if(n >= 0 && q && q.d === R.d[n] && !R.v[n] && q.v > 0){ R.v[n] = q.v; ch[v] = 1; }
  }
  const was = MKT.aiNow && MKT.aiNow.fair + MKT.aiNow.t; if(aiLive() && MKT.aiNow.fair + MKT.aiNow.t !== was) ch.ai = ch.TWII = 1;
  if(!Object.keys(ch).length) return;      // 沒有新的就什麼都不重畫
  mktStrip();
  MKT.subs.forEach(f => f(ch));
}
// 盤中 AI 合理價：用 /api/ailine 的最新係數 × /api/live 的即時國際行情（韓股、日股盤中價，美股等前一晚收盤）
// 算今天這一點，疊到合理價線最後。資料庫已有今天的定案值（韓日收盤後）就不動。
function aiLive(){
  const v = MKT.live && MKT.live.q.AI, A = MKT.ai, m = A && A.model;
  if(!v || !m || !A.d || (A.latest.d === v.d && !A.latest.provisional)) return false;
  let z = m.ym;
  for(let k = 0; k < m.syms.length; k++){
    const x = v.x[m.syms[k]]; if(x == null || !(x > 0 || !m.lg[k])) return false;
    z += ((m.lg[k] ? Math.log(x) : x) - m.mu[k]) / m.s[k] * m.b[k];
  }
  const r = x => Math.round(x * 10) / 10, f = [r(Math.exp(z)), r(Math.exp(z - m.rs)), r(Math.exp(z + m.rs))];
  let i = A.d.indexOf(v.d);
  if(i < 0){ A.d.push(v.d); A.fair.push(f[0]); A.lo.push(f[1]); A.hi.push(f[2]); }
  else { A.fair[i] = f[0]; A.lo[i] = f[1]; A.hi[i] = f[2]; }
  const tw = MKT.raw.TWII, n = tw ? tw.d.length - 1 : -1, close = n >= 0 && tw.d[n] === v.d ? tw.c[n] : null;
  MKT.aiNow = {d: v.d, fair: f[0], live: v.live, provisional: !v.live, t: v.t, open: MKT.live.open,   // 韓日還沒有今天的價格＝暫定
               gap: close ? close / f[0] - 1 : null};
  return true;
}
// 最新的加權（盤中就是即時價）比 AI 合理價高或低多少
const aiGap = L => { const c = MKT.raw.TWII.c; return c[c.length - 1] / L.fair - 1; };
function mktStrip(){
  if(!$('#mk')) return;
  for(const [v, t] of [['TWII', '加權'], ['TWOII', '櫃買']]){
    const R = MKT.raw[v]; if(!R || R.c.length < 2) continue;
    const n = R.c.length - 1, ch = R.c[n] / R.c[n - 1] - 1;
    $(`#mk [data-ix=${v}]`).innerHTML = `<b>${t}</b><span class="n ${upDn(ch)}">${R.c[n].toLocaleString()}　${spc(ch, 2)}</span>`;
  }
  const R = MKT.raw.TWII; if(!R) return;
  const n = R.c.length - 1, L = MKT.aiNow || (MKT.ai && MKT.ai.latest);
  if(L){
    const g = aiGap(L);
    $('#mkAi').innerHTML = `AI 合理價 <span class="n">${Math.round(L.fair).toLocaleString()}</span><span class="i2">${g < 0 ? `加權低 <span class="n">${(-g * 100).toFixed(1)}%</span>` : '加權在上方'}</span>`;
    $('#mkAi').title = `${dstr(L.d)}${L.live ? ` ${L.t}` : L.provisional ? ' 暫定' : ''}；依國際股市、費半、利率、油價、美元、匯率、恐慌指數、台灣景氣推出的大盤合理位置`;
  }
  const lv = R.liveD === R.d[n], V = R.v[n] > 0 ? volInfo(R, n, lv) : null;
  $('#mkVol').innerHTML = V ? `量能 <span class="n">${Math.round(V.est || V.v).toLocaleString()} 億</span><span class="i2">${V.est ? V.pre + '全日，' : ''}月均 <span class="n">${Math.round(V.r * 100)}%</span>・${V.lab}</span>` : '';
  if(V) $('#mkVol').title = V.tip;
}
// 選股頁右側的大盤圖：和個股相同的 K 線元件；回傳 show(v) 切換指數
function indexCard(box, head){
  if(typeof KChart === 'undefined' || typeof echarts === 'undefined'){ box.innerHTML = '<p class="mut">K 線元件沒有載入成功（可能剛好在伺服器重啟），請重新整理頁面</p>'; return () => {}; }
  let which = 'TWII'; try { which = localStorage.getItem('idx') || 'TWII'; } catch(e) {}
  const kc = new KChart(box, {volNote, volUnit: '億元', volLabel: '成交金額', volAxis: v => v.toLocaleString()});
  const aiNote = document.createElement('div'); aiNote.className = 'kai-note'; box.appendChild(aiNote);
  // AI 合理價（只有加權指數）：一行說明近 20 日合理價的變化由哪些國際因素造成
  function aiLine(A){
    if(!A){ aiNote.textContent = ''; return; }
    const L = MKT.aiNow || A.latest, gap = aiGap(L), c = A.contrib.d20, f = v => (v > 0 ? '+' : '') + Math.round(v).toLocaleString();
    const top = c.items.filter(x => Math.abs(x[1]) >= Math.max(50, Math.abs(c.fair_chg) * 0.1))
      .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 4).map(x => `${x[0]} ${f(x[1])}`).join('、');
    const g = `，加權<b class="${gap < 0 ? 'down' : 'up'}">${gap < 0 ? '低於' : '高於'} ${Math.abs(gap * 100).toFixed(1)}%</b>`;
    const tip = L.live ? '。盤中：美股、油價等用前一晚收盤，韓股、日股用即時價（雲端版 08:00–14:30 每 30 分鐘重算，時間是抓價的時間）；14:40 後以收盤定案'
              : L.provisional ? '。暫定：美股用前一晚收盤，韓股、日股還沒收盤先用前一天的值，14:40 後更新' : '';
    const when = L.live ? ` ${L.open ? '盤中' : '即時'} ${L.t}` : L.provisional ? ' 暫定' : '';
    aiNote.innerHTML = `<span title="依國際股市、費半、利率、油價、美元、匯率、恐慌指數、台灣景氣推出的大盤合理位置；2018 年後有預測力，更早期無效${tip}">` +
      `AI 合理價 <b>${Math.round(L.fair).toLocaleString()}</b>（${dstr(L.d)}${when}）${g}。` +
      `近 20 日合理價 <b>${f(c.fair_chg)}</b> 點${c.actual_chg == null ? '' : `、實際 <b>${f(c.actual_chg)}</b> 點`}${top ? '：' + top : ''}</span>`;
  }
  function top(){
    const R = MKT.raw[which]; if(!R) return;
    const n = R.c.length - 1, d = R.c[n] - R.c[n - 1], live = R.liveD === R.d[n];
    head.innerHTML = `<div class="t"><h2>${which === 'TWII' ? '加權指數' : '櫃買指數'}</h2><span class="seg"><button data-v="TWII" class="${which === 'TWII' ? 'on' : ''}">加權</button><button data-v="TWOII" class="${which === 'TWOII' ? 'on' : ''}">櫃買</button></span>
      <span class="mut">${live ? `${LIVE_OPEN ? '盤中' : '今日'} ${R.liveT}` : `收盤 ${dstr(R.d[n])}`}</span></div><div class="px ${upDn(d)}">${pxBlock(R.c[n], d, R.c[n - 1])}</div>`;
  }
  let drawn = null, dirty = false;      // dirty：被個股蓋住時先不畫，切回來再一次補上
  async function show(v){
    if(v){ which = v; try { localStorage.setItem('idx', v); } catch(e) {} }
    await mktLoad();
    if(!MKT.raw[which]){ box.querySelector('.k-info').textContent = '尚無指數資料，執行一次 update 後就會出現'; return; }
    if(drawn !== which){ drawn = which; kc.setData(MKT.raw[which]); } else if(dirty) kc.live();
    dirty = false;
    top(); aiLine(which === 'TWII' ? MKT.ai : null);
  }
  MKT.subs.push(ch => {
    if(!drawn || !ch[which]) return;
    if(!box.offsetParent) dirty = true;
    if(ch.ai && which === 'TWII'){ const A = MKT.ai; kc.aiMap = new Map(A.d.map((d, i) => [d, [A.fair[i], A.lo[i], A.hi[i]]])); }
    if(dirty) return;
    kc.live(); top(); aiLine(which === 'TWII' ? MKT.ai : null);
  });
  head.addEventListener('click', e => { const b = e.target.closest('[data-v]'); if(b) show(b.dataset.v); });
  return show;
}
