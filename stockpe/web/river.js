// 本益比河流圖（個股頁、選股頁右側面板共用）。需要先載入 echarts 與 common.js。
//   const V = peCalc(cur, 5);                       // cur＝/api/stock 的資料；算好所選年數的本益比、分位數、位階
//   drawRiver(echarts 物件, cur, V, 帶數, 說明元素)
function quantile(sorted, p){
  if(!sorted.length) return null;
  const i = (sorted.length - 1) * p, lo = Math.floor(i), hi = Math.ceil(i);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (i - lo);
}
function peCalc(cur, years){
  const N = cur.dates.length, cutoff = cur.dates[N - 1] - years * 10000;
  let s = cur.dates.findIndex(d => d >= cutoff); if(s < 0) s = 0;
  const D = cur.dates.slice(s), C = cur.close.slice(s), E = cur.eps_est.slice(s), R = cur.eps_rep.slice(s);
  const PE = C.map((c, i) => E[i] > 0 ? c / E[i] : null), PR = C.map((c, i) => R[i] > 0 ? c / R[i] : null);
  const sorted = PE.filter(x => x != null).sort((a, b) => a - b), n = D.length - 1, pe = PE[n];
  return {D, C, E, R, PE, PR, sorted, n, pe, px: C[n], prev: n > 0 ? C[n - 1] : null,
    lo: quantile(sorted, 0.05), med: quantile(sorted, 0.5), hi: quantile(sorted, 0.95),
    rank: pe != null && sorted.length ? sorted.filter(x => x < pe).length / sorted.length * 100 : null};
}
// 河道顏色：藍＝便宜、灰＝中間、橘＝貴（紅綠留給漲跌）
const RIVER_STOPS = () => isDark() ? ['#2f6eae', '#5684b2', '#555b63', '#a5803f', '#cf8f26'] : ['#2a6fb0', '#8db7dd', '#e1e3e4', '#ecc98c', '#cf8a1c'];
function mixStops(stops, t){
  const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const x = t * (stops.length - 1), i = Math.min(Math.floor(x), stops.length - 2), f = x - i;
  const a = hex(stops[i]), b = hex(stops[i + 1]);
  return `rgb(${a.map((v, k) => Math.round(v + (b[k] - v) * f)).join(',')})`;
}
function dayAxis(X){
  const line = css('--line'), muted = css('--muted');
  return {textStyle: {fontFamily: numFont()}, animation: false, dataZoom: [{...ZOOM}],
    xAxis: {type: 'category', data: X, boundaryGap: false, axisLine: {lineStyle: {color: line}}, axisTick: {show: false},
      axisLabel: {color: muted, formatter: v => v.slice(0, 7), hideOverlap: true}}};
}
const tipBase = () => ({trigger: 'axis', backgroundColor: css('--surface'), borderColor: css('--line'), textStyle: {color: css('--ink'), fontSize: 12.5},
  axisPointer: {type: 'line', lineStyle: {color: css('--muted')}}});

function drawRiver(chart, cur, V, bands, noteEl){
  const {D, C, E, R, PE, sorted, pe} = V, X = D.map(dstr);
  const ink = css('--ink'), muted = css('--muted'), line = css('--line'), surface = css('--surface');
  // 獲利接近 0 的日子本益比會衝到幾百倍、把河道撐爆；畫河流帶時排除本益比超過 100 倍的日子
  const series = [], RIVER_CAP = 100;
  const capd = sorted.filter(x => x <= RIVER_CAP), cut = sorted.length - capd.length;
  const B = capd.length >= Math.max(20, sorted.length * 0.5) ? capd : sorted;
  const blo = quantile(B, 0.05), bhi = quantile(B, 0.95);
  let mult = [], ext = [];
  const gap = blo != null ? (bhi - blo) / bands : 0;
  // 右側刻度標籤；和「目前本益比」太近的刻度讓位，免得疊在一起
  const tag = (m, show = true) => ({show: show && !(pe != null && Math.abs(m - pe) < gap * 0.45), formatter: m.toFixed(1) + 'x',
    color: muted, fontSize: 11, backgroundColor: surface, padding: [1, 3], borderRadius: 3});
  if(blo != null && bhi > blo){
    mult = Array.from({length: bands + 1}, (_, i) => blo + (bhi - blo) * i / bands);
    const stops = RIVER_STOPS();
    series.push({type: 'line', stack: 'b', symbol: 'none', silent: true, lineStyle: {width: 0},
      data: E.map(e => e > 0 ? e * mult[0] : null),
      endLabel: tag(mult[0])});
    for(let i = 1; i <= bands; i++){
      series.push({type: 'line', stack: 'b', symbol: 'none', silent: true,
        lineStyle: {width: 1, color: surface}, areaStyle: {color: mixStops(stops, (i - 0.5) / bands), opacity: 0.85},
        data: E.map(e => e > 0 ? e * (mult[i] - mult[i - 1]) : null),
        endLabel: tag(mult[i], bands <= 8 || i % 2 === 0)});
    }
    // 目前本益比低於河流帶時，用同樣的間距往下補刻度到蓋過目前的位置（虛線、不上色）。
    // 高於河流帶時不補：多半是獲利接近 0，往上補會把整張圖壓扁，只標目前本益比
    if(pe != null) for(let m = blo - gap; m > 0 && ext.length < bands && m + gap > pe; m -= gap) ext.push(m);
    ext.forEach((m, i) => series.push({type: 'line', symbol: 'none', silent: true, z: 1,
      lineStyle: {width: 1, type: 'dashed', color: muted, opacity: 0.45}, data: E.map(e => e > 0 ? +(e * m).toFixed(2) : null),
      endLabel: tag(m, bands <= 8 || i % 2 === 1 || i === ext.length - 1)}));
  }
  series.push({type: 'line', name: '收盤價', symbol: 'none', z: 10, lineStyle: {width: 2, color: ink}, itemStyle: {color: ink}, data: C,
    endLabel: {show: pe != null, formatter: pe == null ? '' : pe.toFixed(1) + 'x', color: surface, fontSize: 11.5, fontWeight: 700,
      backgroundColor: ink, padding: [2, 4], borderRadius: 3}});
  const rmarks = reportMarks(D, cur.reports);
  if(rmarks.size) series.push(reportSeries(rmarks, 0, 1));
  const levels = mult.concat(ext).sort((a, b) => a - b);
  const lows = C.concat(E.map(e => e > 0 && mult.length ? e * levels[0] : Infinity)).filter(isFinite);
  chart.setOption({...dayAxis(X), grid: {left: 48, right: 54, top: 12, bottom: 28},
    yAxis: [{type: 'value', min: Math.floor(Math.min(...lows) * 0.92), axisLabel: {color: muted},
      splitLine: {lineStyle: {color: line}}}, {type: 'value', min: 0, max: 1, show: false, axisPointer: {show: false}}],
    tooltip: {...tipBase(), confine: true, formatter: ps => {
      const i = ps[0].dataIndex, e = E[i];
      let h = `<b>${X[i]}</b><br>收盤 <b>${C[i]}</b>　即時本益比 <b>${PE[i] == null ? '–' : PE[i].toFixed(1)}</b>` +
        `<br>推估近12月 EPS ${e == null ? '–' : e.toFixed(2)}　已公布 ${R[i] == null ? '–' : R[i].toFixed(2)}` +
        (rmarks.has(i) ? `<br><span style="color:${css('--accent')}">■ 財報公布 ${rmarks.get(i)}</span>` : '');
      if(e > 0 && mult.length){
        h += '<table style="margin-top:4px;border-collapse:collapse;width:auto">';
        for(let k = levels.length - 1; k >= 0; k--){
          const here = C[i] >= e * levels[k] && (k === levels.length - 1 || C[i] < e * levels[k + 1]);
          h += `<tr><td style="padding:0 10px 0 0;border:0;color:${muted}">${levels[k].toFixed(1)}x</td>` +
            `<td style="text-align:right;padding:0;border:0">${(e * levels[k]).toFixed(1)}${here ? ' ◀ 股價' : ''}</td></tr>`;
        }
        h += '</table>';
      }
      return h;
    }},
    series}, true);
  if(noteEl) noteEl.textContent = mult.length
    ? `河流帶：所選期間每日即時本益比的 P5（${blo.toFixed(1)} 倍）到 P95（${bhi.toFixed(1)} 倍）等分 ${bands} 帶${B === capd && cut ? `（排除本益比超過 ${RIVER_CAP} 倍的 ${cut} 天：獲利接近 0 時本益比失真）` : ''}；藍色偏便宜、橘色偏貴。粗線為每日收盤價，右側反白的數字是目前本益比${ext.length ? '（低於河流帶，刻度以虛線往下補齊）' : ''}；河道在每次月營收與季報公布日更新。`
    : '此期間推估 EPS 多為負值或資料不足，無法繪製河流帶。';
}
// 提醒與加分訊號（選股頁面板、個股頁共用）；r＝清單列或 /api/peers 的 self
const whyNot = r => (r.gates || []).concat(r.miss || [], r.status === 'not_cheap' ? ['本益比高於自身 5 年中位數'] : []);
// 財報解讀（web/notes.json，Claude 讀財報與法說會簡報寫的結論）與財報體檢（/api/checkup，程式自動拆解，pe/checkup.py）。
// 同一季有解讀就用解讀；沒有解讀、或體檢已經是更新的一季就用體檢（auto: true）
let READ = {}, READP = null;
const readLoad = () => READP || (READP = Promise.all(['/notes.json', '/api/checkup'].map(u => fetch(u).then(r => r.ok ? r.json() : {}).catch(() => ({})))).then(([a, b]) => {
  for(const c in b) if(!a[c] || b[c].q > a[c].q) a[c] = {...b[c], auto: true};
  return READ = a;
}));
// 下一季財報的公布期限過後，清單就不再顯示舊的標籤（個股頁照樣看得到，會註明是哪一季）
const readNow = code => { const n = READ[code], d = new Date(); return n && d.getFullYear() * 1e4 + (d.getMonth() + 1) * 100 + d.getDate() <= n.until ? n : null; };
// 提醒：有解讀的，把「可能是一次性認列」換成查到的原因
const warns = r => { const n = readNow(r.code); return (r.warnings || []).filter(t => !(n && n.own && t.startsWith(n.own))).map(t => n && n.spike ? t.replace(/，可能是一次性認列$/, '：' + n.spike) : t); };
// 清單的短標籤；系統提醒已經寫得更清楚的（業外、現金增資）就不重複
const readTag = r => { const n = readNow(r.code), t = n && n.tag; return !t || (n.auto && (r.warnings || []).some(w => (t.includes('業外') && w.startsWith('業外收益')) || (t.includes('現金增資') && w.startsWith('現金增資')))) ? null : t; };
const alerts = r => whyNot(r).map(t => `<div class="al bad">✕ <span>${esc(t)}</span></div>`).join('') +
  warns(r).map(t => `<div class="al">⚠ <span>${esc(t)}</span></div>`).join('') +
  (r.signals || []).map(t => `<div class="al ok">＋ <span>${esc(t)}</span></div>`).join('');
const statGrid = a => `<div class="st">${a.filter(Boolean).map(([k, v, sub, tip]) => `<div${tip ? ` title="${esc(tip)}"` : ''}><span>${k}</span><b>${v}</b>${sub ? `<small>${sub}</small>` : ''}</div>`).join('')}</div>`;
const colored = (v, t) => v == null ? '–' : `<span class="${upDn(v)}">${t || spc(v)}</span>`;
const credit = e => e == null ? '–' : e <= 0.1 ? '高' : e <= 0.25 ? '普通' : '低';
const rulerBig = p => `<div class="rlb"><span>便宜</span>${ruler(p)}<span>貴</span></div>`;
// 法人動向預報：未來 5 日續買機率（只有成交值前 600 檔、近 20 日買超的才有）
let FCAST = null;
const fcastLoad = () => FCAST || (FCAST = fetch('/api/flowcast').then(r => r.ok ? r.json() : null).catch(() => null));
async function fcastLine(code){
  const f = await fcastLoad(), s = f && f.stk && f.stk[code]; if(!s) return '';
  const p = [['投信', s.trust], ['外資', s.foreign]].filter(x => x[1] && x[1][2] != null);
  return p.map(([n, x]) => `<span>${n}未來 5 日續買 <b class="n">${Math.round(x[2] * 100)}%</b></span>`).join('');
}
