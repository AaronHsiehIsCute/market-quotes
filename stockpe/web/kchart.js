// 共用 K 線元件：日／週／月 K、可勾選均線（Yahoo 式）、成交量、成交量分布（壓力／支撐）、
// 畫線與測量（每一個都可點選後單獨刪除，依日期與價格存在瀏覽器）。
// 個股頁與清單頁頂端的大盤／櫃買指數共用這一份。需要先載入 echarts 與 common.js。
//
//   const kc = new KChart(容器元素, {lead: 左側額外控制項 HTML, note: 說明文字, volUnit: '張'});
//   kc.setData({key: '2330', d, o, h, l, c, v});   // key 用來區分各自的畫線紀錄
//   可另給 ai: {d, fair, lo, hi}：AI 合理價線與 ±1 個標準差區間（大盤用），可在均線列勾選開關
(function(){
  const MA_ALL = [5, 10, 20, 60, 120, 240];
  // 六色已用 dataviz 驗證器檢查明暗兩種底色，且避開 K 棒的紅綠
  const MA_COLORS = () => isDark()
    ? ['#3987e5', '#d9692c', '#9085e9', '#c98500', '#d55181', '#2f97b8']
    : ['#2a78d6', '#e0702a', '#7b5cd6', '#c98a00', '#c2417a', '#2b8fb0'];
  const VP_BINS = 48;
  const NOTE = TOUCHED ? '' : 'Ctrl＋滾輪縮放・拖曳平移';
  let active = null;          // 鍵盤 Delete／Esc 作用的那一張圖
  // 觸控裝置（手機、平板）：單指左右滑＝平移 K 線、上下滑＝捲動頁面、按住約 0.3 秒＝十字線（拖曳看每根 K 棒）
  const TOUCH = typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches;
  const HOLD_MS = 300, SLOP = 8;

  function loadMaOn(){
    try { const s = JSON.parse(localStorage.getItem('maOn')); if(Array.isArray(s)) return new Set(s); } catch(e) {}
    return new Set([5, 20, 60]);
  }
  const fmtVol = (v, unit) => unit ? `${Math.round(v).toLocaleString()} ${unit}`
    : v >= 1e8 ? (v / 1e8).toFixed(1) + ' 億' : v >= 1e4 ? (v / 1e4).toFixed(0) + ' 萬' : Math.round(v).toLocaleString();

  function bars(raw, period){
    const out = [], n = raw.d.length;
    const key = d => {
      if(period === 30) return Math.floor(d / 100);
      const dt = new Date(Math.floor(d / 10000), Math.floor(d / 100) % 100 - 1, d % 100);
      return Math.floor((dt.getTime() / 86400000 + 3) / 7);       // 以週一為界的週序號
    };
    for(let i = 0; i < n; i++){
      const c = raw.c[i]; if(c == null) continue;
      const o = raw.o[i] ?? c, h = raw.h[i] ?? c, l = raw.l[i] ?? c, v = raw.v ? raw.v[i] || 0 : 0, d = raw.d[i];
      const k = period === 1 ? i : key(d), last = out[out.length - 1];
      if(last && last.k === k){ last.h = Math.max(last.h, h); last.l = Math.min(last.l, l); last.c = c; last.v += v; last.d = d; }
      else out.push({k, d, o, h, l, c, v});
    }
    return out;
  }
  function ma(b, n){
    const out = new Array(b.length).fill(null); let s = 0;
    for(let i = 0; i < b.length; i++){ s += b[i].c; if(i >= n) s -= b[i - n].c; if(i >= n - 1) out[i] = +(s / n).toFixed(2); }
    return out;
  }
  // 成交量分布：畫面可見範圍內，每根 K 棒的成交量平均攤在當根最低到最高之間，依價格分組加總
  function profile(b, i0, i1){
    i0 = Math.max(0, i0); i1 = Math.min(b.length - 1, i1);
    if(i1 <= i0) return null;
    let lo = Infinity, hi = -Infinity;
    for(let i = i0; i <= i1; i++){ lo = Math.min(lo, b[i].l); hi = Math.max(hi, b[i].h); }
    if(!(hi > lo)) return null;
    const step = (hi - lo) / VP_BINS, vol = new Array(VP_BINS).fill(0);
    for(let i = i0; i <= i1; i++){
      const x = b[i], a = Math.min(Math.floor((x.l - lo) / step), VP_BINS - 1), z = Math.min(Math.floor((x.h - lo) / step), VP_BINS - 1);
      if(x.h <= x.l || a === z){ vol[a] += x.v; continue; }
      for(let k = a; k <= z; k++){
        const top = Math.min(x.h, lo + (k + 1) * step), bot = Math.max(x.l, lo + k * step);
        vol[k] += x.v * Math.max(top - bot, 0) / (x.h - x.l);
      }
    }
    const total = vol.reduce((s, v) => s + v, 0); if(!(total > 0)) return null;
    const poc = vol.indexOf(Math.max(...vol));
    let va0 = poc, va1 = poc, acc = vol[poc];          // 70% 成交區：從 POC 往兩側擴張
    while(acc < total * 0.7 && (va0 > 0 || va1 < VP_BINS - 1)){
      const dn = va0 > 0 ? vol[va0 - 1] : -1, upv = va1 < VP_BINS - 1 ? vol[va1 + 1] : -1;
      if(upv >= dn){ va1++; acc += upv; } else { va0--; acc += dn; }
    }
    const mid = k => lo + (k + 0.5) * step, cur = Math.min(Math.floor((b[i1].c - lo) / step), VP_BINS - 1);
    let res = null, sup = null;
    for(let k = 0; k < VP_BINS; k++){
      if(k > cur && (res == null || vol[k] > vol[res])) res = k;
      if(k < cur && (sup == null || vol[k] > vol[sup])) sup = k;
    }
    return {lo, step, vol, poc, va0, va1, res, sup, mid, max: vol[poc], i1};
  }

  class KChart {
    constructor(root, opts = {}){
      this.root = root; this.opts = opts;
      this.period = 1; this.maOn = loadMaOn();
      this.aiOn = true; try { this.aiOn = localStorage.getItem('aiOn') !== '0'; } catch(e) {}
      this.kb = []; this.kma = {}; this.kX = []; this.raw = null;
      this.drawMode = null; this.pend = null; this.hoverPt = null; this.sel = -1;
      this.vpLast = null; this.vpLines = []; this.vpTimer = null;
      root.innerHTML = `<div class="ctl kctl">${opts.lead || ''}
          <span class="seg k-period"><button data-v="1" class="on">日K</button><button data-v="7">週K</button><button data-v="30">月K</button></span>
          <label class="mut k-vplab" title="畫面上這段期間的成交量依價格分組；最長的是成交最密集的價位"><input type="checkbox" class="k-vp" checked> 成交量分布</label>
          <span class="seg k-tools"><button data-t="line" title="在 K 線上點兩下：起點、終點；畫好後點線條可單獨刪除">✎ 畫線</button><button data-t="measure" title="點選頭、尾兩根 K 棒，計算漲跌幅；點選後可單獨刪除">↕ 測量</button></span>
          <button class="k-clear" title="刪除這張圖的全部線條與測量">清除全部</button>
          <span class="sp"></span><span class="mut k-note">${opts.note || NOTE}</span></div>
        <div class="kinfo k-info"></div><div class="marow k-ma"></div>
        <div class="kwrap"><div class="kchart"></div><button class="kdel hide" title="刪除選取的線條或測量（Delete）">✕ 刪除</button>
          <button class="kend hide" title="回到最新一根 K 棒">最新 ⇥</button></div>`;
      const q = s => root.querySelector(s);
      this.el = {info: q('.k-info'), ma: q('.k-ma'), chart: q('.kchart'), del: q('.kdel'), note: q('.k-note'), end: q('.kend'),
                 vp: q('.k-vp'), vplab: q('.k-vplab'), tools: q('.k-tools'), period: q('.k-period')};
      this.chart = echarts.init(this.el.chart);
      this.el.period.addEventListener('click', e => {
        const b = e.target.closest('button'); if(!b) return;
        this.el.period.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
        this.period = Number(b.dataset.v); this.render();
      });
      this.el.vp.addEventListener('change', () => this.vpRefresh());
      this.el.tools.addEventListener('click', e => { const b = e.target.closest('button'); if(b){ active = this; this.setTool(b.dataset.t); } });
      this.el.del.addEventListener('click', () => this.delSel());
      q('.k-clear').addEventListener('click', () => {
        if(this.loadLines().length && !confirm('刪除這張圖的全部線條與測量？')) return;
        this.saveLines([]); this.sel = -1; this.applyMarks();
      });
      this.el.ma.addEventListener('change', e => {
        if(e.target.dataset.n === 'ai'){
          this.aiOn = e.target.checked;
          try { localStorage.setItem('aiOn', this.aiOn ? '1' : '0'); } catch(err) {}
        } else {
          const n = Number(e.target.dataset.n); if(!n) return;
          e.target.checked ? this.maOn.add(n) : this.maOn.delete(n);
          try { localStorage.setItem('maOn', JSON.stringify([...this.maOn])); } catch(err) {}
        }
        const z = this.chart.getOption().dataZoom[0];            // 只換均線，不重設縮放位置
        this.render();
        if(z) this.chart.dispatchAction({type: 'dataZoom', start: z.start, end: z.end});
      });
      this.chart.on('datazoom', () => {
        clearTimeout(this.vpTimer); this.vpTimer = setTimeout(() => this.vpRefresh(), 60);
        this.endBtn();
      });
      this.el.end.addEventListener('click', () => this.toLatest());
      if(TOUCH) this.touchInit();
      this.chart.on('updateAxisPointer', e => { const a = (e.axesInfo || [])[0]; if(a) this.hover(a.value); });
      const zr = this.chart.getZr();
      zr.on('globalout', () => this.hover(this.kb.length - 1));
      zr.on('click', e => this.onClick(e));
      let raf = 0;
      zr.on('mousemove', e => {
        if(!this.drawMode || !this.pend) return;
        this.hoverPt = this.pointAt(e.offsetX, e.offsetY);
        if(!raf) raf = requestAnimationFrame(() => { raf = 0; this.applyMarks(); });
      });
      addEventListener('resize', () => { this.chart.resize(); this.applyMarks(); });
      // 建立時外框可能還沒顯示（寬度 0，例如個股資料載入前）：外框大小一變就重新調整，否則圖會是空白
      if(typeof ResizeObserver !== 'undefined'){
        let w0 = 0, h0 = 0;
        new ResizeObserver(() => {
          const w = this.el.chart.clientWidth, h = this.el.chart.clientHeight;
          if(w && h && (w !== w0 || h !== h0)){ w0 = w; h0 = h; this.chart.resize(); this.applyMarks(); }
        }).observe(this.el.chart);
      }
      onTheme(() => this.render());
    }

    setData(raw){
      this.raw = raw; this.sel = -1; this.pend = null; this.hoverPt = null;
      this.hasVol = !!raw.v && raw.v.some(x => x > 0);
      this.aiMap = null;
      if(raw.ai && raw.ai.d){ this.aiMap = new Map(); raw.ai.d.forEach((d, i) => this.aiMap.set(d, [raw.ai.fair[i], raw.ai.lo[i], raw.ai.hi[i]])); }
      this.el.vplab.classList.toggle('hide', !this.hasVol);
      this.render();
    }
    // 資料有變（盤中即時價）：重畫但保留縮放位置；正在畫線時先不動
    refresh(){
      if(!this.raw || (this.drawMode && this.pend)) return;
      const z = (this.chart.getOption().dataZoom || [])[0];
      this.hasVol = !!this.raw.v && this.raw.v.some(x => x > 0);
      this.render();
      if(z) this.chart.dispatchAction({type: 'dataZoom', start: z.start, end: z.end});
    }
    // 盤中報價：只換最後一根 K 棒那幾條資料，不動縮放、選取的線、滑鼠停著的那一根。多了一根（換日）才整張重畫
    live(){
      if(!this.raw || (this.drawMode && this.pend)) return;
      const b = bars(this.raw, this.period), n = b.length, o = this.kb;
      if(!n || o.length !== n || o[0].d !== b[0].d || o[n - 1].d !== b[n - 1].d || this.hasVol !== (!!this.raw.v && this.raw.v.some(x => x > 0))) return this.refresh();
      this.kb = b; MA_ALL.forEach(k => this.kma[k] = ma(b, k));
      if(this.aiMap) this.kai = b.map(x => this.aiMap.get(x.d) || null);
      const up = css('--up'), down = css('--down'), s = [{id: 'K', data: b.map(x => [x.o, x.c, x.l, x.h])}];
      MA_ALL.forEach(k => this.maOn.has(k) && s.push({name: 'MA' + k, data: this.kma[k]}));
      if(this.kai && this.aiOn) s.push({name: 'AI區間下緣', data: this.kai.map(a => a && a[1])}, {name: 'AI區間', data: this.kai.map(a => a && +(a[2] - a[1]).toFixed(1))},
        {name: 'AI 合理價', data: this.kai.map(a => a && a[0])});
      if(this.hasVol) s.push({name: '成交量', data: b.map((x, i) => ({value: x.v, itemStyle: {color: x.c >= (i > 0 ? b[i - 1].c : x.o) ? up : down, opacity: 0.7}}))});
      this.chart.setOption({series: s}, {lazyUpdate: true});      // 和下面的標籤合併成一次重畫
      if((this.hv == null || this.hv >= n - 1) && !this.el.ma.matches(':hover')) this.hover(n - 1, true);
      if(Date.now() - (this.vpAt || 0) > 60000) this.vpRefresh();
    }
    // ---- 畫線紀錄 ----
    lkey(){ return 'klines:' + this.raw.key; }
    loadLines(){
      if(!this.raw) return [];
      try { return (JSON.parse(localStorage.getItem(this.lkey())) || []).map(x => ({t: 'l', ...x})); } catch(e) { return []; }
    }
    saveLines(a){ try { localStorage.setItem(this.lkey(), JSON.stringify(a)); } catch(e) {} }
    idxOfDate(d){
      const kb = this.kb; let lo = 0, hi = kb.length - 1;
      while(lo < hi){ const m = (lo + hi) >> 1; if(kb[m].d >= d) hi = m; else lo = m + 1; }
      return lo;
    }
    pointAt(x, y){
      if(!this.chart.containPixel({gridIndex: 0}, [x, y])) return null;
      const [i, price] = this.chart.convertFromPixel({gridIndex: 0}, [x, y]);
      const k = Math.max(0, Math.min(this.kb.length - 1, Math.round(i)));
      return {i: k, d: this.kb[k].d, p: +price.toFixed(2)};
    }
    mGeo(o){
      const kb = this.kb, a0 = this.idxOfDate(o.d1), b0 = this.idxOfDate(o.d2), a = Math.min(a0, b0), b = Math.max(a0, b0), A = kb[a], B = kb[b];
      let lo = Infinity, hi = -Infinity;
      for(let i = a; i <= b; i++){ lo = Math.min(lo, kb[i].l); hi = Math.max(hi, kb[i].h); }
      const toDate = d => new Date(String(d).replace(/(\d{4})(\d{2})(\d{2})/, '$1-$2-$3'));
      return {a, b, A, B, lo, hi, ch: B.c / A.c - 1, days: Math.round((toDate(B.d) - toDate(A.d)) / 86400000)};
    }

    // ---- 繪圖 ----
    render(){
      if(!this.raw || !this.raw.d.length) return;
      if(this.chart.getWidth() !== this.el.chart.clientWidth) this.chart.resize();
      const b = bars(this.raw, this.period), up = css('--up'), down = css('--down'), muted = css('--muted'), line = css('--line');
      this.kb = b; this.kma = {}; MA_ALL.forEach(n => this.kma[n] = ma(b, n));
      this.kai = this.aiMap ? b.map(x => this.aiMap.get(x.d) || null) : null;
      const ai = this.kai && this.aiOn, aiCol = css('--ink2');
      const mc = MA_COLORS(), MA = MA_ALL.filter(n => this.maOn.has(n)), X = b.map(x => dstr(x.d));
      this.kX = X; this.pend = null; this.hoverPt = null; this.sel = -1;
      // 約半年日K、兩年週K、五年月K；畫面窄（手機）時每根 K 棒至少約 7px 寬，顯示根數跟著減少
      const show = Math.min(this.period === 1 ? 120 : this.period === 7 ? 104 : 60,
                            Math.max(30, Math.round((this.el.chart.clientWidth - 60) / 7)));
      this.show = show;
      const start = Math.max(0, 100 - show / b.length * 100), vol = this.hasVol;
      this.rmarks = reportMarks(b.map(x => x.d), this.raw.reports);
      const rm = this.rmarks.size > 0, ry = vol ? 2 : 1;      // 財報 E 標記用的隱藏座標軸
      // 右側只留一點邊；「滑鼠所在 K 棒」的收盤價、成交量標籤畫在圖內右緣（線的上方）
      const R = 12, L = this.el.chart.clientWidth < 500 ? 48 : 58;      // 手機左側刻度區窄一點
      const grids = vol ? [{left: L, right: R, top: 10, height: '66%'}, {left: L, right: R, top: '78%', bottom: 48}]
                        : [{left: L, right: R, top: 10, bottom: 48}];
      const gi = vol ? [0, 1] : [0];
      this.chart.setOption({
        animation: false, textStyle: {fontFamily: numFont()},
        axisPointer: {link: [{xAxisIndex: 'all'}]},
        tooltip: {trigger: 'axis', showContent: false, axisPointer: {type: 'cross', lineStyle: {color: muted}, crossStyle: {color: muted},
          label: {backgroundColor: muted}}},
        grid: grids,
        xAxis: gi.map(g => ({type: 'category', data: X, gridIndex: g, boundaryGap: true, axisLine: {lineStyle: {color: line}},
          axisTick: {show: false}, axisLabel: {show: g === gi.length - 1, color: muted, formatter: v => v.slice(0, 7), hideOverlap: true}})),
        yAxis: [{scale: true, gridIndex: 0, axisLabel: {color: muted}, splitLine: {lineStyle: {color: line}},
                 ...(rm ? {boundaryGap: ['7%', '3%']} : {})},
                ...(vol ? [{scale: true, gridIndex: 1, splitNumber: 2, splitLine: {show: false},
                  axisLabel: {color: muted, formatter: this.opts.volAxis || (v => v >= 1e8 ? (v / 1e8).toFixed(0) + '億' : v >= 1e4 ? (v / 1e4).toFixed(0) + '萬' : v)}}] : []),
                ...(rm ? [{gridIndex: 0, min: 0, max: 1, show: false, axisPointer: {show: false}}] : [])],
        // 觸控時拖曳平移由 touchInit 自己處理（分得出左右滑、上下捲頁、按住看十字線）；雙指縮放仍交給 ECharts
        dataZoom: [{...ZOOM, xAxisIndex: gi, start, end: 100},
                   {type: 'slider', xAxisIndex: gi, start, end: 100, bottom: 8, height: 22, borderColor: line,
                    textStyle: {color: muted}, fillerColor: 'rgba(128,128,128,.15)', dataBackground: {lineStyle: {color: muted}, areaStyle: {color: line}}}],
        series: [
          this.vpSeries(),
          {id: 'K', type: 'candlestick', name: 'K', z: 3, data: b.map(x => [x.o, x.c, x.l, x.h]),
           itemStyle: {color: up, color0: down, borderColor: up, borderColor0: down}},
          ...MA.map(n => { const col = mc[MA_ALL.indexOf(n)]; return {type: 'line', name: 'MA' + n, data: this.kma[n], symbol: 'none',
            lineStyle: {width: 1.4, color: col}, itemStyle: {color: col}}; }),
          // AI 合理價：±1 個標準差的淡色區間（下緣＋區間寬度堆疊）與虛線
          ...(ai ? [{type: 'line', name: 'AI區間下緣', stack: 'aiband', data: this.kai.map(a => a && a[1]), symbol: 'none', silent: true,
                     lineStyle: {opacity: 0}, z: 2},
                    {type: 'line', name: 'AI區間', stack: 'aiband', data: this.kai.map(a => a && +(a[2] - a[1]).toFixed(1)), symbol: 'none', silent: true,
                     lineStyle: {opacity: 0}, areaStyle: {color: aiCol, opacity: 0.08}, z: 2},
                    {type: 'line', name: 'AI 合理價', data: this.kai.map(a => a && a[0]), symbol: 'none', z: 4,
                     lineStyle: {width: 1.8, color: aiCol, type: [6, 4]}, itemStyle: {color: aiCol}}] : []),
          // 滑鼠所在 K 棒的收盤價／成交量：右側標籤＋淡虛線（內容在 hover() 更新）
          {id: 'hvP', type: 'line', data: [], silent: true, z: 5},
          ...(rm ? [reportSeries(this.rmarks, 0, ry)] : []),
          ...(vol ? [{id: 'hvV', type: 'line', data: [], silent: true, xAxisIndex: 1, yAxisIndex: 1, z: 5}] : []),
          ...(vol ? [{type: 'bar', name: '成交量', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 10,
            data: b.map((x, i) => ({value: x.v, itemStyle: {color: x.c >= (i > 0 ? b[i - 1].c : x.o) ? up : down, opacity: 0.7}}))}] : []),
        ]}, true);
      this.hover(b.length - 1);
      this.vpRefresh();
      this.endBtn();
      if(!this.drawMode) this.el.note.textContent = this.opts.note || NOTE;
    }
    zoomNow(){ const z = (this.chart.getOption().dataZoom || [])[0]; return z ? {start: z.start, end: z.end} : {start: 0, end: 100}; }
    // 不在最右邊（最新一根）時，右下角顯示「最新 ⇥」
    endBtn(){ this.el.end.classList.toggle('hide', this.zoomNow().end >= 99.9); }
    toLatest(){
      const {start, end} = this.zoomNow(), w = end - start;
      this.chart.dispatchAction({type: 'dataZoom', start: Math.max(0, 100 - w), end: 100});
      this.hover(this.kb.length - 1);
    }
    gridRect(){
      try { return this.chart.getModel().getComponent('grid', 0).coordinateSystem.getRect(); } catch(e) { return null; }
    }
    // 十字線：手指超出 K 線區（例如右邊緣）時夾回區內，拖到最右邊就是最新一根
    crossAt(x, y){
      const r = this.gridRect(); if(!r) return;
      x = Math.max(r.x + 1, Math.min(r.x + r.width - 1, x));
      y = Math.max(r.y + 1, Math.min(r.y + r.height - 1, y));
      this.chart.dispatchAction({type: 'showTip', x, y});
    }
    touchInit(){
      const el = this.el.chart;
      el.style.touchAction = 'pan-y';          // 上下滑交給瀏覽器捲頁；左右滑、按住由下面處理
      let t = null;
      const pos = e => { const b = el.getBoundingClientRect(), p = e.touches[0]; return {x: p.clientX - b.left, y: p.clientY - b.top}; };
      el.addEventListener('touchstart', e => {
        if(e.touches.length !== 1){ if(t) clearTimeout(t.timer); t = null; return; }
        const p = pos(e);
        t = {x0: p.x, y0: p.y, mode: null, z: this.zoomNow(), timer: setTimeout(() => {
          if(t && !t.mode){ t.mode = 'cross'; this.crossAt(t.x0, t.y0); if(navigator.vibrate) navigator.vibrate(8); }
        }, HOLD_MS)};
      }, {passive: true});
      el.addEventListener('touchmove', e => {
        if(!t) return;
        if(e.touches.length !== 1){ clearTimeout(t.timer); t = null; return; }
        const p = pos(e), dx = p.x - t.x0, dy = p.y - t.y0;
        if(!t.mode){
          if(Math.abs(dx) < SLOP && Math.abs(dy) < SLOP) return;
          clearTimeout(t.timer);
          t.mode = Math.abs(dx) > Math.abs(dy) ? 'pan' : 'scroll';
        }
        if(t.mode === 'scroll') return;            // 讓頁面捲動
        if(e.cancelable) e.preventDefault();
        if(t.mode === 'cross'){ this.crossAt(p.x, p.y); return; }
        const r = this.gridRect(); if(!r) return;
        const w = t.z.end - t.z.start;
        let s = t.z.start - dx / r.width * w; s = Math.max(0, Math.min(100 - w, s));
        this.chart.dispatchAction({type: 'dataZoom', start: s, end: s + w});
      }, {passive: false});
      const end = () => { if(t) clearTimeout(t.timer); t = null; };
      el.addEventListener('touchend', end); el.addEventListener('touchcancel', end);
    }
    hover(i, lazy){
      const kb = this.kb; if(!kb.length) return;
      i = Math.max(0, Math.min(i, kb.length - 1));
      this.hv = i;
      const x = kb[i], p = i > 0 ? kb[i - 1].c : x.o, ch = x.c - p, cls = ch > 0 ? 'up' : ch < 0 ? 'down' : '';
      const unit = this.period === 1 ? '' : this.period === 7 ? '（週）' : '（月）';
      const lv = this.raw.liveD && x.d === this.raw.liveD, vNa = lv && this.raw.v && this.raw.v[this.raw.v.length - 1] == null;
      this.el.info.innerHTML = `<span><b>${dstr(x.d)}</b>${unit}${lv ? ` <span class="tag" title="${LIVE_OPEN ? '盤中即時價' : '今天的最後成交價，正式收盤價每日更新後寫入'}">${LIVE_OPEN ? '盤中' : '今日'} ${this.raw.liveT}</span>` : ''}</span><span>開 <b>${x.o}</b></span><span>高 <b class="up">${x.h}</b></span>` +
        `<span>低 <b class="down">${x.l}</b></span><span>收 <b class="${cls}">${x.c}</b></span>` +
        `<span>漲跌 <b class="${cls}">${ch > 0 ? '+' : ''}${ch.toFixed(2)}（${ch > 0 ? '+' : ''}${(ch / p * 100).toFixed(2)}%）</b></span>` +
        (this.hasVol ? `<span>${this.opts.volLabel || '成交量'} <b>${(vNa || !x.v) && this.period === 1 ? '–' : fmtVol(x.v, this.opts.volUnit)}</b>${this.opts.volNote && this.period === 1 && !vNa ? this.opts.volNote(this.raw, i, !!lv) : ''}</span>` : '') +
        (this.rmarks && this.rmarks.has(i) ? `<span class="tag" title="證交所電子書上傳日">財報 ${this.rmarks.get(i)}</span>` : '');
      this.hoverLabels(i, lazy);
      const mc = MA_COLORS();
      this.el.ma.innerHTML = MA_ALL.map((n, j) => {
        const v = this.kma[n][i], pv = i > 0 ? this.kma[n][i - 1] : null;
        const arrow = v == null || pv == null ? '' : v > pv ? '<span class="up">▲</span>' : v < pv ? '<span class="down">▼</span>' : '';
        return `<label><input type="checkbox" data-n="${n}" ${this.maOn.has(n) ? 'checked' : ''}><i style="background:${mc[j]}"></i>MA${n} <span class="v">${v == null ? '–' : v}</span>${arrow}</label>`;
      }).join('') + (this.kai ? (() => {
        const a = this.kai[i], g = a ? x.c / a[0] - 1 : null;
        return `<label title="依國際股市、費半、利率、油價、美元、匯率、恐慌指數推出的大盤合理位置（淡色帶為 ±1 個標準差）。
2018 年後有預測力，更早期無效。">` +
          `<input type="checkbox" data-n="ai" ${this.aiOn ? 'checked' : ''}><i class="aidash"></i>AI 合理價 <span class="v">${a ? Math.round(a[0]).toLocaleString() : '–'}</span>` +
          (g == null ? '' : ` <span class="${g < 0 ? 'down' : 'up'}">${g < 0 ? '低於' : '高於'} ${Math.abs(g * 100).toFixed(1)}%</span>`) + '</label>';
      })() : '');
    }
    hoverLabels(i, lazy){
      const x = this.kb[i]; if(!x) return;
      const col = css(x.c >= (i > 0 ? this.kb[i - 1].c : x.o) ? '--up' : '--down');
      const ml = (y, text) => ({silent: true, symbol: 'none', animation: false, data: [{yAxis: y,
        lineStyle: {color: col, type: 'dotted', width: 1, opacity: 0.8},
        label: {position: 'insideEndTop', formatter: text, color: '#fff', backgroundColor: col, padding: [2, 5], borderRadius: 3, fontSize: 11.5,
                fontWeight: 600, distance: 3}}]});
      const vt = this.opts.volUnit ? Math.round(x.v).toLocaleString() : fmtVol(x.v).replace(' ', '');
      const s = [{id: 'hvP', markLine: ml(x.c, String(x.c))}];
      if(this.hasVol) s.push({id: 'hvV', markLine: x.v ? ml(x.v, vt) : {data: []}});
      this.chart.setOption({series: s}, {lazyUpdate: !!lazy});
    }
    vpSeries(){
      return {id: 'vp', type: 'custom', name: '成交量分布', silent: true, z: 1, clip: true, encode: {x: 0, y: [1, 2]}, data: [],
        renderItem: (params, api) => {
          const cs = params.coordSys, x = api.value(0), v = api.value(3), k = api.value(4), p = this.vpLast;
          if(!p || !p.max) return null;
          const top = api.coord([x, api.value(2)])[1], bot = api.coord([x, api.value(1)])[1], w = v / p.max * cs.width * 0.22;
          return {type: 'rect', shape: {x: cs.x + cs.width - w, y: top + 0.5, width: w, height: Math.max(bot - top - 1, 1)},
            style: {fill: k === p.poc ? css('--accent') : css('--muted'), opacity: k === p.poc ? 0.75 : k >= p.va0 && k <= p.va1 ? 0.45 : 0.22}};
        }};
    }
    vpRefresh(){
      const kb = this.kb; if(!kb.length) return;
      this.vpAt = Date.now();
      const z = this.chart.getOption().dataZoom[0], n = kb.length;
      const i0 = Math.floor(z.start / 100 * (n - 1)), i1 = Math.ceil(z.end / 100 * (n - 1));
      const p = this.hasVol && this.el.vp.checked ? profile(kb, i0, i1) : null;
      const ink2 = css('--ink2'), surface = css('--surface'), ml = [];
      if(p){
        const lab = (k, name, color) => ({yAxis: +p.mid(k).toFixed(2), name, lineStyle: {color, type: 'dashed', width: 1},
          label: {formatter: `${name} ${p.mid(k).toFixed(p.mid(k) < 50 ? 2 : 1)}`, position: 'insideStartTop', color: ink2,
            backgroundColor: surface, padding: [1, 4], borderRadius: 3, fontSize: 11}});
        ml.push(lab(p.poc, p.mid(p.poc) > kb[p.i1].c ? '成交密集・壓力' : '成交密集・支撐', css('--accent')));
        if(p.res != null && p.res !== p.poc) ml.push(lab(p.res, '壓力', css('--up')));
        if(p.sup != null && p.sup !== p.poc) ml.push(lab(p.sup, '支撐', css('--down')));
      }
      this.vpLast = p; this.vpLines = ml;
      this.chart.setOption({series: [{id: 'vp', data: p ? p.vol.map((v, k) => [p.i1, p.lo + k * p.step, p.lo + (k + 1) * p.step, v, k]) : []}]});
      this.applyMarks();
    }
    applyMarks(){
      const kb = this.kb, kX = this.kX; if(!kb.length) return;
      const accent = css('--accent'), ink = css('--ink'), ink2 = css('--ink2'), surface = css('--surface'), up = css('--up'), down = css('--down');
      const items = this.loadLines(), lines = [], areas = [];
      const seg = (a, b, style) => [{coord: [kX[a.i], a.p], symbol: 'circle', symbolSize: style.size || 5, ...style.item},
                                    {coord: [kX[b.i], b.p], symbol: style.end || 'circle', symbolSize: style.endSize || style.size || 5}];
      const addMeasure = (o, picked, preview) => {
        const g = this.mGeo(o); if(g.a === g.b) return;
        const col = g.ch >= 0 ? up : down;
        areas.push([{coord: [kX[g.a], g.lo], itemStyle: {color: col, opacity: picked ? 0.24 : 0.12, borderColor: picked ? ink : 'transparent', borderWidth: picked ? 1 : 0},
          label: {show: true, position: 'insideTop', color: ink2, backgroundColor: surface, padding: [3, 6], borderRadius: 4, fontSize: 12,
            formatter: `${g.ch >= 0 ? '+' : ''}${(g.ch * 100).toFixed(2)}%（${g.ch >= 0 ? '+' : ''}${(g.B.c - g.A.c).toFixed(2)}）\n${g.b - g.a} 根 K 棒・${g.days} 天`}},
          {coord: [kX[g.b], g.hi]}]);
        lines.push(seg({i: g.a, p: g.A.c}, {i: g.b, p: g.B.c}, {size: 6, end: 'arrow', endSize: 9,
          item: {lineStyle: {color: col, width: picked ? 2.6 : 1.5, type: preview ? 'dashed' : 'solid'}, label: {show: false}}}));
      };
      items.forEach((o, j) => {
        const picked = j === this.sel;
        if(o.t === 'm') addMeasure(o, picked);
        else lines.push(seg({i: this.idxOfDate(o.d1), p: o.p1}, {i: this.idxOfDate(o.d2), p: o.p2}, {size: picked ? 7 : 5,
          item: {lineStyle: {color: picked ? ink : accent, width: picked ? 2.8 : 1.6, type: 'solid'}, label: {show: false}}}));
      });
      if(this.pend && this.hoverPt){
        if(this.drawMode === 'line') lines.push(seg(this.pend, this.hoverPt, {item: {lineStyle: {color: accent, width: 1.2, type: 'dashed'}, label: {show: false}}}));
        if(this.drawMode === 'measure') addMeasure({d1: this.pend.d, d2: this.hoverPt.d}, false, true);
      }
      this.chart.setOption({series: [{id: 'K',
        markLine: {silent: true, symbol: 'none', animation: false, data: this.vpLines.concat(lines)},
        markArea: {silent: true, animation: false, data: areas}}]});
      this.placeDel(items);
    }
    placeDel(items){
      const btn = this.el.del, o = items[this.sel];
      if(!o){ btn.classList.add('hide'); return; }
      let x, y;
      if(o.t === 'm'){ const g = this.mGeo(o); [x, y] = this.chart.convertToPixel({gridIndex: 0}, [(g.a + g.b) / 2, g.hi]); }
      else {
        const p1 = this.chart.convertToPixel({gridIndex: 0}, [this.idxOfDate(o.d1), o.p1]), p2 = this.chart.convertToPixel({gridIndex: 0}, [this.idxOfDate(o.d2), o.p2]);
        x = (p1[0] + p2[0]) / 2; y = (p1[1] + p2[1]) / 2;
      }
      if(!this.chart.containPixel({gridIndex: 0}, [x, Math.max(y, 12)])){ btn.classList.add('hide'); return; }
      btn.style.left = x + 'px'; btn.style.top = Math.max(y, 30) + 'px';
      btn.classList.remove('hide');
    }
    hitTest(x, y){
      const items = this.loadLines(), px = (i, p) => this.chart.convertToPixel({gridIndex: 0}, [i, p]);
      let best = -1, bestD = 7;
      items.forEach((o, j) => {
        if(o.t === 'm') return;
        const [x1, y1] = px(this.idxOfDate(o.d1), o.p1), [x2, y2] = px(this.idxOfDate(o.d2), o.p2);
        const dx = x2 - x1, dy = y2 - y1, L = dx * dx + dy * dy;
        const t = L ? Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / L)) : 0;
        const d = Math.hypot(x - (x1 + t * dx), y - (y1 + t * dy));
        if(d < bestD){ bestD = d; best = j; }
      });
      if(best >= 0) return best;
      for(let j = items.length - 1; j >= 0; j--){
        if(items[j].t !== 'm') continue;
        const g = this.mGeo(items[j]), [ax, ay] = px(g.a - 0.5, g.hi), [bx, by] = px(g.b + 0.5, g.lo);
        if(x >= ax && x <= bx && y >= ay && y <= by) return j;
      }
      return -1;
    }
    delSel(){
      const items = this.loadLines();
      if(this.sel < 0 || this.sel >= items.length) return;
      items.splice(this.sel, 1); this.saveLines(items); this.sel = -1; this.applyMarks();
    }
    setTool(t){
      this.drawMode = this.drawMode === t ? null : t; this.pend = null; this.hoverPt = null; this.sel = -1;
      this.el.tools.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.t === this.drawMode));
      this.el.note.textContent = this.drawMode === 'line' ? '畫線：點起點，再點終點（Esc 取消）'
        : this.drawMode === 'measure' ? '測量：點頭一根 K 棒，再點尾一根（Esc 取消）' : (this.opts.note || NOTE);
      this.applyMarks();
    }
    onClick(e){
      active = this;
      if(!this.drawMode){ this.sel = this.hitTest(e.offsetX, e.offsetY); this.applyMarks(); return; }
      const pt = this.pointAt(e.offsetX, e.offsetY); if(!pt) return;
      if(!this.pend){ this.pend = pt; this.applyMarks(); return; }
      const items = this.loadLines();
      if(this.drawMode === 'line') items.push({t: 'l', d1: this.pend.d, p1: this.pend.p, d2: pt.d, p2: pt.p});
      else if(pt.i !== this.pend.i) items.push({t: 'm', d1: this.pend.d, p1: null, d2: pt.d, p2: null});
      this.saveLines(items);
      // 用一次就結束，回到一般模式並選取剛畫好的物件
      this.setTool(this.drawMode); this.sel = items.length - 1; this.applyMarks();
    }
  }

  addEventListener('keydown', e => {
    if(!active || (e.target && e.target.closest && e.target.closest('input,select,textarea'))) return;
    if(e.key === 'Escape'){ if(active.drawMode) active.setTool(active.drawMode); else { active.sel = -1; active.applyMarks(); } }
    if((e.key === 'Delete' || e.key === 'Backspace') && active.sel >= 0){ e.preventDefault(); active.delSel(); }
  });
  window.KChart = KChart;
})();
