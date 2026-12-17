"""盤中即時報價：證交所即時行情（mis）每 60 秒抓一次，只放在記憶體、不寫資料庫。

- 只抓畫面上會看到的：成長估值入選股、自選股、加權／櫃買指數，加上最近 10 分鐘內有人開過的個股。
  一次請求最多 100 檔，每分鐘約 1–3 次請求；不抓全市場（請求太多會被證交所暫時封鎖）。
- 資料庫是雲端硬碟上的單一檔案，盤中每分鐘寫入會一直觸發同步、也可能和另一台的排程更新衝突，
  所以正式收盤價仍由 update／daily_update.ps1 寫入；頁面只在資料庫還沒有當天資料時疊上即時價。
- 盤中某一刻沒有成交（z 為「-」）時，沿用上一次的成交價；第一次就沒有時用最佳買價（再不行用賣價、開盤價）。
"""
import json
import threading
import time
from datetime import datetime, timezone

import requests

from . import db, fetch

URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
EVERY = 60                    # 秒
OPEN, CLOSE = 900, 1335       # 13:30 收盤，多抓到 13:35 拿最後一筆
RECENT = 600                  # 個股頁開過的個股，之後 10 分鐘內都會一起更新
INDEX = {"TWII": "tse_t00.tw", "TWOII": "otc_o00.tw"}
STATIS = "https://mis.twse.com.tw/stock/api/getChartOhlcStatis.jsp"
VOL_EVERY = 300               # 大盤累積成交金額 5 分鐘抓一次（估全日量用，不用更密）；13:25 後跟著報價抓，拿到收盤總量

_s = requests.Session()
_s.headers["User-Agent"] = "Mozilla/5.0"
_lock = threading.Lock()
_quotes = {}                  # code -> {d, t, c, o, h, l, v, y}
_seen = {}                    # code -> 最後一次被要求的時間
_market = {}                  # code -> 'sii' / 'otc'
_tried = {}                   # code -> 最後一次補抓的日期（收盤後同一檔一天只補抓一次）
_flock = threading.Lock()     # 同時間只有一個抓取
_state = {"error": None}
_started = False


def _now():
    n = datetime.now()
    return n, n.weekday() < 5 and OPEN <= n.hour * 100 + n.minute <= CLOSE


def _f(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _first(s):
    return _f((s or "").split("_")[0])


def _base_codes():
    """固定追蹤：成長估值入選股＋自選股。"""
    out = set()
    f = db.DATA_DIR / "cheap_mq4.json"
    try:
        for r in json.loads(f.read_text(encoding="utf-8"))["rows"]:
            if r.get("status") == "pass":
                out.add(r["code"])
    except (OSError, ValueError, KeyError):
        pass
    try:
        out |= {x["code"] for x in json.loads((db.DATA_DIR / "watchlist.json").read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return out


def _load_market():
    if _market:
        return
    con = db.connect()
    try:
        _market.update(dict(con.execute("SELECT code, market FROM stocks")))
    finally:
        con.close()


def _key(code):
    if code in INDEX:
        return INDEX[code]
    m = _market.get(code)
    return None if m is None else f"{'otc' if m == 'otc' else 'tse'}_{code}.tw"


_vol = {}                     # 加權指數今天的 {d, at, v: 累積成交金額（億元）, vt: 抓到的時刻 HHMMSS}


def _fetch_vol():
    """加權指數到目前為止的累積成交金額，寫進 _quotes。失敗沿用上一次的。mis 有頻率限制，和報價錯開 3 秒。"""
    global _vol
    n = datetime.now()
    today, hm = n.year * 10000 + n.month * 100 + n.day, n.hour * 100 + n.minute
    if _vol.get("d") == today and time.time() - _vol["at"] < (VOL_EVERY if hm < 1325 else EVERY - 5):
        return
    time.sleep(3)
    try:
        s = _s.get(STATIS, params={"ex": "tse", "ch": "t00.tw", "fqy": 1}, timeout=25).json()["staticObj"]
        v = round(float(s["tz"]) / 1e8, 1)
        if s["key"].endswith(str(today)) and v > 0:
            _vol = {"d": today, "at": time.time(), "v": v, "vt": int(datetime.now().strftime("%H%M%S"))}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass


def _fetch(codes):
    """抓一批報價寫進 _quotes。回傳成功筆數。"""
    _load_market()
    keys = {k: c for c in codes if (k := _key(c))}
    ks, n = list(keys), 0
    for i in range(0, len(ks), 100):              # 一次超過 100 檔會回傳空的
        if i:
            time.sleep(0.5)
        try:
            arr = _s.get(URL, params={"ex_ch": "|".join(ks[i:i + 100]), "json": 1, "delay": 0},
                         timeout=10).json().get("msgArray", [])
        except (requests.RequestException, ValueError):
            _state["error"] = "即時行情暫時抓不到"
            continue
        for x in arr:
            code = {"t00": "TWII", "o00": "TWOII"}.get(x.get("c"), x.get("c"))
            try:
                d = int(x["d"])
            except (KeyError, TypeError, ValueError):
                continue
            old = _quotes.get(code) if (_quotes.get(code) or {}).get("d") == d else None
            c = _f(x.get("z")) or (old and old["c"]) or _first(x.get("b")) or _first(x.get("a")) or _f(x.get("o"))
            if not c:
                continue
            o, h, lo = _f(x.get("o")) or c, _f(x.get("h")) or c, _f(x.get("l")) or c
            _quotes[code] = {"d": d, "t": x.get("t", "")[:5], "c": c, "o": o, "h": max(h, c), "l": min(lo, c),
                             "v": int(_f(x.get("v")) or 0), "y": _f(x.get("y"))}
            if code in INDEX:
                keep = code == "TWII" and _vol.get("d") == d
                _quotes[code].update(v=_vol["v"] if keep else None, vt=_vol["vt"] if keep else None)
            n += 1
    if n:
        _state["error"] = None
    ix = _quotes.get("TWII")
    if n and ix and "TWII" in codes:              # 報價抓得到才抓成交金額，免得被限制時還一直打
        _fetch_vol()
        if _vol.get("d") == ix["d"]:
            ix.update(v=_vol["v"], vt=_vol["vt"])
    return n


def _wanted(now):
    with _lock:
        recent = {c for c, t in _seen.items() if now - t < RECENT}
    return _base_codes() | recent | set(INDEX)


def _loop():
    while True:
        try:
            _, is_open = _now()
            if is_open:
                with _flock:
                    _fetch(_wanted(time.time()))
        except Exception as e:  # noqa: BLE001  背景執行緒不能死
            print("live ERROR", repr(e), flush=True)
        time.sleep(EVERY)


def start():
    global _started
    if not _started:
        _started = True
        threading.Thread(target=_loop, daemon=True, name="live").start()


# ---- AI 合理價的即時輸入：國際行情（Yahoo）----
# 美股、油價、美元、匯率用「台灣今天之前」最後一個收盤（台股開盤前就定了）；韓股、日股用今天盤中最新價。
# 只在頁面要求（代號 AI）時抓，60 秒內重複要求用快取。只放記憶體。
AI_EVERY = 60
_ai = {"at": 0, "v": None}
_ailock = threading.Lock()


SPARK = "https://query1.finance.yahoo.com/v8/finance/spark"
US_OFF = -4 * 3600          # 美國商品；期貨、匯率的時差見 ailine.DAY_OFF


def _pick(bar_ts, closes, lag, today, off=0):
    """日 K 換成交易所當地日期（off 秒；spark 不給時區，期貨、匯率用 ailine.DAY_OFF，和資料庫一致）。
    週末的是期貨週日晚盤的盤中值，不用。lag：取今天以前最後一個收盤；否則取最後一根（今天盤中就是即時價）。"""
    bars = [(int(datetime.fromtimestamp(t + off, timezone.utc).strftime("%Y%m%d")), c)
            for t, c in zip(bar_ts, closes) if c]
    if lag:
        from .ailine import is_weekend
        bars = [b for b in bars if b[0] < today and not is_weekend(b[0])]
    return bars[-1] if bars else (None, None)


def _ai_inputs(today):
    """回傳 {"d": 今天, "t": 抓取時間, "x": {代號: 值}, "live": 韓日是否用到今天盤中價}；抓不到就 None。"""
    from urllib.parse import quote
    from . import ailine
    with _ailock:
        if _ai["v"] and _ai["v"]["d"] == today and time.time() - _ai["at"] < AI_EVERY:
            return _ai["v"]
        ser = ailine.SERIES[1:]
        url = f"{SPARK}?symbols={','.join(quote(x[0]) for x in ser)}&range=5d&interval=1d"
        j = None
        for k in range(3):
            try:
                r = fetch._s.get(url, timeout=8)
                if r.status_code == 200:
                    j = r.json()
                    break
            except (requests.RequestException, ValueError):
                pass
            time.sleep(0.5 * (k + 1))
        try:
            got = {x[0]: _pick(j[x[0]]["timestamp"], j[x[0]]["close"], x[3], today, ailine.DAY_OFF.get(x[0], US_OFF if x[3] else 0))
                   for x in ser}
        except (TypeError, KeyError):
            got = {}
        if not got or any(v[1] is None for v in got.values()):
            return _ai["v"] if _ai["v"] and _ai["v"]["d"] == today else None
        live = any(got[x[0]][0] == today for x in ser if not x[3])
        _ai["v"] = {"d": today, "t": datetime.now().strftime("%H:%M"), "live": live,
                    "x": {k: v[1] for k, v in got.items()}}
        _ai["at"] = time.time()
        return _ai["v"]


def get(codes):
    """回傳要求的個股／指數的最新報價。盤中沒抓過的（剛打開的個股頁）會馬上補抓。"""
    now = time.time()
    want_ai = "AI" in codes
    codes = [c for c in codes if c in INDEX or (len(c) == 4 and c.isdigit())][:120]
    with _lock:
        for c in codes:
            _seen[c] = now
    n, is_open = _now()
    today = n.year * 10000 + n.month * 100 + n.day
    # 沒有今天報價的（剛打開的個股頁、伺服器收盤後才啟動）馬上補抓；每檔一天最多補抓一次，非交易日也不會一直打
    miss = [c for c in codes if (_quotes.get(c) or {}).get("d") != today and _tried.get(c) != today]
    if miss:
        with _flock:
            _fetch(miss)
        for c in miss:
            _tried[c] = today
    q = {c: _quotes[c] for c in codes if (_quotes.get(c) or {}).get("d") == today}
    if want_ai and n.weekday() < 5:
        v = _ai_inputs(today)
        if v:
            q["AI"] = v
    px = [x for k, x in q.items() if k != "AI"]
    return {"open": is_open, "date": today if px else None, "time": max((x["t"] for x in px), default=None),
            "error": _state["error"], "every": EVERY, "q": q}
