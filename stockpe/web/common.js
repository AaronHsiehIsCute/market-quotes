const $ = s => document.querySelector(s);

// ---- 雲端靜態站（Cloudflare Pages）：`stockpe.py export` 會在本檔開頭加上 const STATIC = true ----
// 網頁照常呼叫 /api/...，這裡改讀匯出的 /data/...json；盤中即時價 /api/live 由 Pages Function 處理，照常送出。
const IS_STATIC = typeof STATIC !== 'undefined' && STATIC === true;
function staticPath(p, q){
  let m;
  if(['/api/cheap', '/api/track', '/api/watch', '/api/backtest', '/api/status', '/api/ailine', '/api/rotation', '/api/flowcast', '/api/names'].includes(p))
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
  b.querySelector('.knob').textContent = d ? '☾' : '☀';
}

function seg(id, cb){
  $(id).addEventListener('click', e => {
    const b = e.target.closest('button'); if(!b) return;
    $(id).querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    cb(Number(b.dataset.v));
  });
}
async function loadStatus(){
  const s = await (await fetch('/api/status')).json();
  const q = s.eps_q ? `${s.eps_q[0]}Q${s.eps_q[1]}（${s.eps_q[2]} 家已公布）` : '–';
  const m = s.market;
  // 大盤濾網：跌破年線時回測建議只持有半倉（不影響選股）
  const mk = !m ? '' : m.above
    ? `｜大盤：年線之上 <span class="up">+${(m.dist * 100).toFixed(1)}%</span>`
    : `｜<b class="down" title="加權指數低於 240 日均線。回測中這段期間只持有半倉，最大回檔約減半">大盤：跌破年線 ${(m.dist * 100).toFixed(1)}%，宜降低持股</b>`;
  $('#status').innerHTML = `最新月營收 ${s.rev_month ? ymstr(s.rev_month) : '–'}（${s.rev_count} 家已公布）｜最新季報 ${q}｜股價至 ${s.price_date ? dstr(s.price_date) : '–'}${mk}`;
  PRICE_DATE = s.price_date || 0;
  liveTag();
}

const NAV = [['/cheap', '成長估值篩選'], ['/screen', '本益比篩選'], ['/chips', '法人動向'], ['/stock', '個股總覽']];   // 回測驗證不放選單：從清單頁最底下連過去
function renderHeader(active){
  document.body.insertAdjacentHTML('afterbegin', `<header>
    <h1>即時本益比系統</h1>
    <nav>${NAV.map(([h, t]) => `<a href="${h}" class="${h === active ? 'on' : ''}">${t}</a>`).join('')}</nav>
    <div id="status">載入中…</div>
    <form id="search"><button type="button" id="themesw" class="themesw" role="switch" aria-label="深色模式">
      <span class="ico sun">☀</span><span class="ico moon">☾</span><span class="knob"></span></button>
      <span class="qwrap"><input id="q" placeholder="代號或名稱，例如 2317" size="18" autocomplete="off"
        role="combobox" aria-autocomplete="list" aria-controls="qsug" aria-expanded="false">
        <div id="qsug" role="listbox" class="hide"></div></span><button>查個股</button></form>
    <div id="acctHdr" class="acct-hdr"></div>
  </header>`);
  syncThemeSwitch();
  $('#themesw').addEventListener('click', () => setTheme(isDark() ? 'light' : 'dark'));
  DARK_MQ.addEventListener('change', syncThemeSwitch);
  searchBox();
  loadStatus();
  pctCalc();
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
      {size: 'small', text: 'signin'});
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
// 個股一律開在新分頁，清單頁保持原位
function openStock(code){
  if(location.pathname === '/stock'){ location.hash = code; }
  else window.open('/stock#' + code, '_blank');
}
function sortRows(rows, key, dir, textKeys = ['code', 'name', 'industry']){
  return rows.sort((a, b) => {
    const x = a[key], y = b[key];
    if(x == null) return 1; if(y == null) return -1;
    return (textKeys.includes(key) ? String(x).localeCompare(String(y)) : x - y) * dir;
  });
}

// ---- 盤中即時報價（/api/live；伺服器每 60 秒向證交所抓一次，只放記憶體）----
// codes()：要追蹤的代號陣列（指數用 TWII／TWOII）；cb(res)：res = {open, time, q: {代號: {d, t, c, o, h, l, v, y}}}
// 收盤後、非交易日改成 5 分鐘問一次；分頁在背景時不問。回傳的函式呼叫後立即重抓（例如換股票）。
function livePoll(codes, cb){
  let timer = 0;
  async function tick(){
    clearTimeout(timer);
    let next = 60000;
    if(!document.hidden){
      try {
        const cs = codes();
        if(cs.length){
          const r = await fetch('/api/live?codes=' + cs.join(','));
          if(r.ok){ const j = await r.json(); liveTag(j); cb(j); if(!j.open) next = 300000; }
        }
      } catch(e) {}
    }
    timer = setTimeout(tick, next);
  }
  document.addEventListener('visibilitychange', () => { if(!document.hidden) tick(); });
  tick();
  return tick;
}
// 頁首狀態列：盤中顯示「盤中 HH:MM」，收盤後（資料庫還沒寫入今天）顯示「今日 HH:MM」
let LIVE_TAG = null, LIVE_J = null, PRICE_DATE = 0, LIVE_OPEN = false;   // 狀態列重寫時（loadStatus）要把標籤接回去
function liveTag(j){
  if(j){ LIVE_J = j; LIVE_OPEN = !!j.open; } else j = LIVE_J;
  const st = $('#status'); if(!st || !j) return;
  let t = LIVE_TAG;
  if(!t){ t = LIVE_TAG = document.createElement('span'); t.id = 'liveTag'; t.className = 'tag'; t.style.marginLeft = '8px'; }
  if(!t.isConnected) st.appendChild(t);
  // 資料庫已經有今天的正式收盤時就不顯示（頁面也不會再疊即時價）
  const n = Object.keys(j.q || {}).length;
  t.classList.toggle('hide', !n || !(j.date > PRICE_DATE));
  t.textContent = j.open ? `盤中 ${j.time}` : `今日 ${j.time}`;
  t.title = j.open ? '盤中即時價（證交所即時行情，約每分鐘更新）。入選狀態仍以收盤價判斷' : '今天的最後成交價；正式收盤價會在每日更新後寫入';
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

// ---- 大盤 K 線（成長估值篩選、本益比篩選頁頂端）----
// 用和個股頁相同的 K 線元件（kchart.js）：日／週／月 K、均線、成交量分布、畫線、測量；可切換加權指數／櫃買指數。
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
function volNote(raw, i, live){
  const b = raw.v.slice(Math.max(0, i - 20), i).filter(x => x > 0), v = raw.v[i];
  if(b.length < 15 || !(v > 0)) return '';
  const avg = b.reduce((a, x) => a + x, 0) / b.length;
  let r = v / avg, est = null;
  if(live && raw.liveVT < 133000){
    if(!raw.pace || raw.liveVT < VOL_FROM) return '';
    r = v / paceFrac(raw.pace, raw.liveVT) / raw.pace.avg; est = r * avg;
  } else if(live && raw.pace) r = v / raw.pace.avg;
  const lab = VOL_LEVELS.find(x => r >= x[0])[1], p = `${Math.round(r * 100)}%`;
  const tip = est ? '照近 20 個交易日的盤中節奏，用目前的累積成交金額估今天全日量，約每 5 分鐘更新' : '和前 20 個交易日的平均成交金額比';
  return ` <span class="tag" title="${tip}">${est ? `${raw.liveVT < 100000 ? '初估' : '預估'}全日 ${Math.round(est).toLocaleString()} 億，` : ''}月均量的 ${p}・${lab}</span>`;
}
function indexCard(sel){
  const box = $(sel); if(!box) return;
  if(typeof KChart === 'undefined' || typeof echarts === 'undefined'){ box.innerHTML = '<p class="mut">K 線元件沒有載入成功（可能剛好在伺服器重啟），請重新整理頁面</p>'; return; }
  box.classList.add('kidx');
  let which = 'TWII';
  try { which = localStorage.getItem('idx') || 'TWII'; } catch(e) {}
  const kc = new KChart(box, {
    lead: '<span class="seg idx-seg"><button data-v="TWII">加權指數</button><button data-v="TWOII">櫃買指數</button></span>',
    note: '量為成交金額；紅漲綠跌；點選線條或測量可單獨刪除',
    volNote, volUnit: '億元', volLabel: '成交金額', volAxis: v => v.toLocaleString()});
  const segEl = box.querySelector('.idx-seg'), cache = {};
  const aiNote = document.createElement('div'); aiNote.className = 'kai-note'; box.appendChild(aiNote);
  let aiData;
  // AI 合理價（只有加權指數）：一行說明近 20 日合理價的變化由哪些國際因素造成
  function aiLine(A){
    if(!A || !A.latest){ aiNote.textContent = ''; return; }
    const L = aiNow || A.latest, c = A.contrib.d20, f = v => (v > 0 ? '+' : '') + Math.round(v).toLocaleString();
    const top = c.items.filter(x => Math.abs(x[1]) >= Math.max(50, Math.abs(c.fair_chg) * 0.1))
      .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 4).map(x => `${x[0]} ${f(x[1])}`).join('、');
    const g = L.gap == null ? '' : `，加權<b class="${L.gap < 0 ? 'down' : 'up'}">${L.gap < 0 ? '低於' : '高於'} ${Math.abs(L.gap * 100).toFixed(1)}%</b>`;
    const tip = L.live ? '。盤中：美股、油價等用前一晚收盤，韓股、日股用即時價（本機約每分鐘、雲端版 08:00–14:30 每 30 分鐘重算，時間是抓價的時間）；14:40 後以收盤定案'
              : L.provisional ? '。暫定：美股用前一晚收盤，韓股、日股還沒收盤先用前一天的值，14:40 後更新' : '';
    const when = L.live ? ` ${L.open ? '盤中' : '即時'} ${L.t}` : L.provisional ? ' 暫定' : '';
    aiNote.innerHTML = `<span title="依國際股市、費半、利率、油價、美元、匯率、恐慌指數推出的大盤合理位置；2018 年後有預測力，更早期無效${tip}">` +
      `AI 合理價 <b>${Math.round(L.fair).toLocaleString()}</b>（${dstr(L.d)}${when}）${g}。` +
      `近 20 日合理價 <b>${f(c.fair_chg)}</b> 點${c.actual_chg == null ? '' : `、實際 <b>${f(c.actual_chg)}</b> 點`}${top ? '：' + top : ''}</span>`;
  }
  async function load(v){
    which = v;
    try { localStorage.setItem('idx', v); } catch(e) {}
    segEl.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === v));
    if(!cache[v]){
      const r = await fetch('/api/index/' + v);
      if(!r.ok){ box.querySelector('.k-info').textContent = '尚無指數資料，執行一次 update 後就會出現'; return; }
      const p = await r.json();
      cache[v] = {key: '^' + v, d: p.d, o: p.o, h: p.h, l: p.l, c: p.c, v: p.v, pace: p.pace};
      if(v === 'TWII'){
        if(aiData === undefined) aiData = await fetch('/api/ailine').then(r => r.ok ? r.json() : null).catch(() => null);
        if(aiData) cache[v].ai = aiData;
      }
    }
    if(which === v){ kc.setData(cache[v]); aiLine(v === 'TWII' ? aiData : null); applyLive(); }
  }
  // 即時價可能比 K 線資料先回來（重新整理時），所以兩邊誰後到都要疊一次
  let lastLive = null, aiNow = null;
  function applyLive(){
    if(!lastLive) return;
    for(const v of ['TWII', 'TWOII'])
      if(cache[v] && mergeLive(cache[v], lastLive.q[v]) && which === v) kc.refresh();
    if(aiLive() && which === 'TWII'){        // 重建合理價對照、保留縮放位置重畫
      const A = aiData; kc.aiMap = new Map(A.d.map((d, i) => [d, [A.fair[i], A.lo[i], A.hi[i]]])); kc.refresh();
    }
    if(which === 'TWII') aiLine(aiData);
  }
  // 盤中 AI 合理價：用 /api/ailine 的最新係數 × /api/live 的即時國際行情（韓股、日股盤中價，美股等前一晚收盤）
  // 算今天這一點，疊到合理價線最後。資料庫已有今天的定案值（韓日收盤後）就不動。
  function aiLive(){
    const v = lastLive && lastLive.q.AI, A = aiData, m = A && A.model;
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
    const tw = cache.TWII, n = tw ? tw.d.length - 1 : -1, close = n >= 0 && tw.d[n] === v.d ? tw.c[n] : null;
    aiNow = {d: v.d, fair: f[0], live: v.live, provisional: !v.live, t: v.t, open: lastLive.open,   // 韓日還沒有今天的價格＝暫定
             gap: close ? close / f[0] - 1 : null};
    return true;
  }
  segEl.addEventListener('click', e => { const b = e.target.closest('button'); if(b) load(b.dataset.v); });
  load(which);
  livePoll(() => ['TWII', 'TWOII', 'AI'], j => { lastLive = j; applyLive(); });
}
