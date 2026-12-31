"""盤中即時報價（本機版；雲端版是 cloud/functions/api/live.js，來源、格式相同）。只放記憶體，不寫資料庫。

- 來源（2026/12/31 實測後改）：先問鉅亨網行情，抓不到或缺的個股再問證交所即時行情（mis）。
  mis 同一組代號會重複回同一份 30–60 秒前的資料；鉅亨網大約每 5 秒有新值（櫃買指數每分鐘），一次可問 120 檔。
  兩邊都有好幾台主機、偶爾會回比較舊的值，所以每檔只接受時間不早於手上那筆的（_put）。
- 有頁面在問才抓：同一檔 TTL 秒內不重抓。頁面盤中每 5 秒問一次（web/common.js 的 livePoll）。
- 資料庫是雲端硬碟上的單一檔案，盤中寫入會一直觸發同步，所以正式收盤價仍由 update／prices 寫入；
  頁面只在資料庫還沒有當天資料時疊上即時價。
"""
import threading
import time
from datetime import datetime, timezone

import requests

from . import db, fetch

CNYES = "https://ws.api.cnyes.com/ws/api/v1/quote/quotes/"
QUOTES = "https://raw.githubusercontent.com/AaronHsiehIsCute/market-quotes/main/quotes.json"
MIS = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
OPEN, CLOSE = 900, 1335       # 13:30 收盤，多抓到 13:35 拿最後一筆
TTL, TTL_CLOSED = 4.5, 240    # 秒
INDEX = {"TWII": ("TWS:TSE01:INDEX", "tse_t00.tw"), "TWOII": ("TWS:OTC01:INDEX", "otc_o00.tw")}
# 國際行情頁：[鉅亨代號, 換成當地交易日的時差（小時，自 UTC）]
WORLD = {"^SOX": ("GI:SOX:INDEX", -4), "^IXIC": ("GI:IXIC:INDEX", -4), "^GSPC": ("GI:INX:INDEX", -4), "TSM": ("USS:TSM:STOCK", -4),
         "^N225": ("GI:NKY:INDEX", 9), "^KS11": ("GI:KOSPI:INDEX", 9), "TWD=X": ("FX:USDTWD:FOREX", 8), "DX-Y.NYB": ("GI:DXY:INDEX", -4)}

_s = requests.Session()
_s.headers["User-Agent"] = "Mozilla/5.0"
_quotes = {}                  # code -> {d, s, t, c, o, h, l, v, y}；s = HHMMSS
_at = {}                      # code -> 上次問的時間
_market = {}                  # code -> 'sii' / 'otc'
_flock = threading.Lock()     # 同時間只有一個抓取
_world = {"at": 0, "v": {}}


def _f(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def _first(s):
    return _f((s or "").split("_")[0])


def _put(code, q):
    """時間比手上那筆早的不要（來源偶爾會回舊值）。09:00 前是試撮，不算。"""
    old = _quotes.get(code)
    if q["s"] >= 90000 and (not old or (q["d"], q["s"]) >= (old["d"], old["s"])):
        _quotes[code] = q


def _ask(symbols, timeout=5):
    r = _s.get(CNYES + ",".join(symbols), timeout=timeout)
    return [x for x in r.json().get("data") or [] if isinstance(x, dict) and _f(x.get("6")) and x.get("200007")]


def _fetch_cnyes(codes):
    key = {(INDEX[c][0] if c in INDEX else f"TWS:{c}:STOCK"): c for c in codes}
    got = set()
    for x in _ask(key):
        code = key.get(x.get("0"))
        if not code:
            continue
        n, c = datetime.fromtimestamp(x["200007"]), float(x["6"])
        q = {"d": int(n.strftime("%Y%m%d")), "s": int(n.strftime("%H%M%S")), "t": n.strftime("%H:%M"), "c": c,
             "o": _f(x.get("19")) or c, "h": max(_f(x.get("12")) or c, c), "l": min(_f(x.get("13")) or c, c), "y": _f(x.get("21"))}
        if code in INDEX:             # 指數：累積成交金額（億元）與它的時刻
            v = _f(x.get("200067"))
            q.update(v=round(v / 1e8, 1) if v else None, vt=q["s"] if v else None)
        else:
            q["v"] = int(_f(x.get("200013")) or 0)
        _put(code, q)
        got.add(code)
    return got


def _fetch_mis(codes):
    """備援。沒有累積成交金額；某一刻沒有成交（z 為「-」）時沿用上一筆成交價，再不行用最佳買價、賣價、開盤價。"""
    if not _market:
        con = db.connect()
        try:
            _market.update(dict(con.execute("SELECT code, market FROM stocks")))
        finally:
            con.close()
    ks = [INDEX[c][1] if c in INDEX else f"{'otc' if _market[c] == 'otc' else 'tse'}_{c}.tw" for c in codes if c in INDEX or c in _market]
    for i in range(0, len(ks), 100):              # 一次超過 100 檔會回傳空的
        arr = _s.get(MIS, params={"ex_ch": "|".join(ks[i:i + 100]), "json": 1, "delay": 0}, timeout=8).json().get("msgArray", [])
        for x in arr:
            code = {"t00": "TWII", "o00": "TWOII"}.get(x.get("c"), x.get("c"))
            try:
                d, s = int(x["d"]), int(x["t"].replace(":", ""))
            except (KeyError, TypeError, ValueError):
                continue
            old = _quotes.get(code) if (_quotes.get(code) or {}).get("d") == d else {}
            c = _f(x.get("z")) or old.get("c") or _first(x.get("b")) or _first(x.get("a")) or _f(x.get("o"))
            if not c:
                continue
            q = {"d": d, "s": s, "t": x["t"][:5], "c": c, "o": _f(x.get("o")) or c, "h": max(_f(x.get("h")) or c, c),
                 "l": min(_f(x.get("l")) or c, c), "y": _f(x.get("y")), "v": int(_f(x.get("v")) or 0)}
            if code in INDEX:
                q.update(v=old.get("v"), vt=old.get("vt"))
            _put(code, q)


def _refresh(codes, ttl):
    """把超過 ttl 秒沒問的代號問一次。回傳錯誤訊息或 None。"""
    with _flock:
        now = time.time()
        stale = [c for c in codes if now - _at.get(c, 0) >= ttl]
        if not stale:
            return None
        got = set()
        try:
            got = _fetch_cnyes(stale)
        except (requests.RequestException, ValueError, AttributeError):
            pass
        miss = [c for c in stale if c not in got]
        err = None
        if miss:
            try:
                _fetch_mis(miss)
            except (requests.RequestException, ValueError):
                err = "即時行情暫時抓不到"
        for c in stale:                           # 兩邊都沒有的（停牌、下市）一分鐘後再問
            _at[c] = time.time() + (0 if c in got else 60 - ttl if ttl < 60 else 0)
        return err


def _world_now():
    """國際行情頁：{代號: {d, s, t, c, y, on}}；d 為當地交易日，t 為台灣時間，on＝交易中。
    VIX、殖利率、油價鉅亨沒有，用 GitHub 平日早上起每 30 分鐘存一次的行情（cloud/quotes）。"""
    if time.time() - _world["at"] >= 12:
        _world["at"] = time.time()
        if time.time() - _world.get("qat", 0) >= 600:
            _world["qat"] = time.time()
            try:
                j = _s.get(QUOTES, timeout=6).json()
                n = datetime.fromisoformat(j["at"].replace("Z", "+00:00")).timestamp()
                for sym, b in j["series"].items():
                    if len(b) > 1 and (sym not in WORLD or sym not in _world["v"]):
                        _world["v"][sym] = {"d": b[-1][0], "s": int(n), "t": datetime.fromtimestamp(n).strftime("%H:%M"),
                                            "c": b[-1][1], "y": b[-2][1], "on": False}
            except (requests.RequestException, ValueError, KeyError, TypeError):
                pass
        back = {v[0]: k for k, v in WORLD.items()}
        try:
            for x in _ask(back):
                sym = back.get(x.get("0"))
                if not sym:
                    continue
                ts = x["200007"]
                old = _world["v"].get(sym)
                if old and old["s"] > ts and old.get("src") == 1:
                    continue
                d = datetime.fromtimestamp(ts + WORLD[sym][1] * 3600, timezone.utc)
                _world["v"][sym] = {"d": int(d.strftime("%Y%m%d")), "s": ts, "t": datetime.fromtimestamp(ts).strftime("%H:%M"),
                                    "c": float(x["6"]), "y": _f(x.get("21")), "src": 1, "on": x.get("800041") == 2}
        except (requests.RequestException, ValueError, AttributeError):
            pass
    return _world["v"]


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
        at = datetime.now()
        try:
            got = {x[0]: _pick(j[x[0]]["timestamp"], j[x[0]]["close"], x[3], today, ailine.DAY_OFF.get(x[0], US_OFF if x[3] else 0))
                   for x in ser}
        except (TypeError, KeyError):
            got = {}
        if not got or any(v[1] is None for v in got.values()):      # Yahoo 偶爾少一項（2026/12/31 布蘭特）：改用 GitHub 存的那份，和雲端版一樣
            try:
                j = _s.get(QUOTES, timeout=6).json()
                at = datetime.fromisoformat(j["at"].replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                got = {} if int(at.strftime("%Y%m%d")) != today or at.hour * 100 + at.minute < 530 else {
                    x[0]: next((b for b in reversed(j["series"][x[0]]) if not x[3] or (b[0] < today and not ailine.is_weekend(b[0]))), (None, None)) for x in ser}
            except (requests.RequestException, ValueError, KeyError, TypeError):
                got = {}
        if not got or any(v[1] is None for v in got.values()):
            return _ai["v"] if _ai["v"] and _ai["v"]["d"] == today else None
        live = any(got[x[0]][0] == today for x in ser if not x[3])
        _ai["v"] = {"d": today, "t": at.strftime("%H:%M"), "live": live,
                    "x": {k: v[1] for k, v in got.items()}}
        _ai["at"] = time.time()
        return _ai["v"]


def get(codes):
    """回傳要求的代號的最新報價。codes 另可含 AI（合理價的國際行情輸入）、WORLD（國際行情頁）。"""
    n = datetime.now()
    today, hm = n.year * 10000 + n.month * 100 + n.day, n.hour * 100 + n.minute
    is_open = n.weekday() < 5 and OPEN <= hm <= CLOSE
    want = list(dict.fromkeys(c for c in codes if c in INDEX or (len(c) == 4 and c.isdigit())))[:120]
    err = _refresh(want, TTL if is_open else TTL_CLOSED) if want else None
    q = {c: _quotes[c] for c in want if (_quotes.get(c) or {}).get("d") == today}
    px = max((x["s"] for x in q.values()), default=None)
    if "AI" in codes and n.weekday() < 5:
        v = _ai_inputs(today)
        if v:
            q["AI"] = v
    if "WORLD" in codes:
        q["WORLD"] = _world_now()
    return {"open": is_open, "date": today if px else None, "time": f"{px // 10000:02d}:{px // 100 % 100:02d}" if px else None,
            "error": err, "q": q}
