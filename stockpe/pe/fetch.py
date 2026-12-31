"""資料抓取：公開資訊觀測站（月營收、季報 EPS）、Yahoo Finance（歷史股價）、
證交所 / 櫃買中心 OpenAPI（最新收盤）。"""
import csv
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import requests

from . import db

START_YEAR = 2019          # 歷史資料起始年（河流圖自隔年起有完整近12月EPS）
MOPS_GAP = 1.3             # 公開資訊觀測站每次請求間隔（秒）
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
_s = requests.Session()
_s.headers.update(UA)


def today_int():
    return int(date.today().strftime("%Y%m%d"))


def _request(method, url, tries=4, timeout=40, **kw):
    for i in range(tries):
        try:
            r = _s.request(method, url, timeout=timeout, **kw)
            if r.status_code in (200, 404):
                return r
        except requests.RequestException:
            pass
        time.sleep(3 * (i + 1))
    return None


# ---------- 月營收 ----------
def fetch_revenue(market, year, month):
    """回傳 [(code, name, industry, revenue千元)]；尚未公布或失敗回傳 None。"""
    url = ("https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=show_file2"
           f"&filePath=/t21/{market}/&fileName=t21sc03_{year - 1911}_{month}.csv")
    r = _request("GET", url)
    if r is None or r.status_code != 200:
        return None
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig", "replace"))))
    if not rows or "公司代號" not in rows[0]:
        return None
    h = rows[0]
    ic, iname, iind, irev = (h.index("公司代號"), h.index("公司名稱"),
                             h.index("產業別"), h.index("營業收入-當月營收"))
    out = []
    for row in rows[1:]:
        if len(row) <= irev or not re.fullmatch(r"\d{4}", row[ic].strip()):
            continue
        try:
            out.append((row[ic].strip(), row[iname].strip(), row[iind].strip(), float(row[irev])))
        except ValueError:
            continue
    return out


# ---------- 季報：綜合損益表 / 資產負債表彙總（累計） ----------
FIN_COLS = ("rev", "gp", "op", "nonop", "pretax", "ni")
BS_COLS = ("assets", "liab", "equity", "bps")


def _num(x):
    try:
        return float(x.replace(",", "").strip())
    except ValueError:
        return None


def _pick(hdr, *tests):
    for t in tests:
        for i, h in enumerate(hdr):
            if t(h):
                return i
    return None


def fetch_statement(kind, market, year, season):
    """kind: 'is'（損益表）或 'bs'（資產負債表）。回傳 {code: {欄位: 值}}（千元，累計）；
    尚未公布回傳 {}，失敗回傳 None。不同產業（一般、金融、保險…）表頭不同，依欄名對應。"""
    body = ("encodeURIComponent=1&step=1&firstin=1&off=1&isQuery=Y"
            f"&TYPEK={market}&year={year - 1911}&season={season:02d}")
    page = "ajax_t163sb04" if kind == "is" else "ajax_t163sb05"
    r = _request("POST", f"https://mopsov.twse.com.tw/mops/web/{page}", data=body,
                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    if r is None or r.status_code != 200:
        return None
    try:
        t = r.content.decode("utf-8")
    except UnicodeDecodeError:
        t = r.content.decode("cp950", "replace")
    out = {}
    clean = lambda x: re.sub(r"<[^>]+>|&nbsp;|\s", "", x)
    for tb in re.findall(r"<table[^>]*>(.*?)</table>", t, flags=re.S):
        hdr, idx = None, {}
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tb, flags=re.S):
            th = [clean(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", tr, flags=re.S)]
            if th and th[0].startswith("公司代號"):
                hdr = th
                if kind == "is":
                    idx = {
                        "rev": _pick(hdr, lambda h: h == "營業收入"),
                        "gp": _pick(hdr, lambda h: h == "營業毛利（毛損）淨額", lambda h: h.startswith("營業毛利")),
                        "op": _pick(hdr, lambda h: h.startswith("營業利益")),
                        "nonop": _pick(hdr, lambda h: h.startswith("營業外")),
                        "pretax": _pick(hdr, lambda h: "稅前" in h),
                        "ni": _pick(hdr, lambda h: h.startswith("淨利") and "母公司業主" in h),
                    }
                else:
                    idx = {
                        "assets": _pick(hdr, lambda h: h in ("資產總計", "資產總額")),
                        "liab": _pick(hdr, lambda h: h in ("負債總計", "負債總額")),
                        "equity": _pick(hdr, lambda h: h.startswith("歸屬於母公司業主")),
                    }
                continue
            td = [re.sub(r"<[^>]+>|&nbsp;", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S)]
            if hdr and len(td) > 5 and re.fullmatch(r"\d{4}", td[0]):
                d = {k: (_num(td[i]) if i is not None and i < len(td) else None) for k, i in idx.items()}
                d["eps" if kind == "is" else "bps"] = _num(td[-1])
                out[td[0]] = d
    if not out and "查無" not in t and "查詢無資料" not in t:
        return None if len(t) > 2000 or "頻繁" in t else {}
    return out


# ---------- 股價 ----------
def fetch_yahoo(code, market, start_int, interval="1d", tries=4):
    """回傳 {"d","c","v","splits":[(日期, 股數倍率)],"divs":[(除息日, 每股現金股利)]}；
    股票股利、分割、減資在 Yahoo 都記為 split。現金股利金額已依之後的 split 還原，與股價同一基礎。"""
    sym = code + (".TW" if market == "sii" else ".TWO")
    p1 = int(datetime.strptime(str(start_int), "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}"
           f"&interval={interval}&events=div%2Csplits")
    r = _request("GET", url, tries=tries)
    if r is None or r.status_code != 200:
        return None
    try:
        res = r.json()["chart"]["result"][0]
        off = res["meta"].get("gmtoffset", 28800)
        q = res["indicators"]["quote"][0]
        out = {"d": [], "c": [], "v": [], "o": [], "h": [], "l": [], "splits": [], "divs": []}
        evs = res.get("events") or {}
        for ev in evs.get("splits", {}).values():
            if ev.get("denominator"):
                sd = datetime.fromtimestamp(ev["date"] + off, timezone.utc)
                out["splits"].append((int(sd.strftime("%Y%m%d")), ev["numerator"] / ev["denominator"]))
        for ev in evs.get("dividends", {}).values():
            if ev.get("amount"):
                sd = datetime.fromtimestamp(ev["date"] + off, timezone.utc)
                out["divs"].append((int(sd.strftime("%Y%m%d")), float(ev["amount"])))
        ts_ = res.get("timestamp", [])
        n = len(ts_)
        opens, highs, lows = (q.get(k) or [None] * n for k in ("open", "high", "low"))
        for ts, c, v, o, h, lo in zip(ts_, q["close"], q["volume"], opens, highs, lows):
            if c is None:
                continue
            d = datetime.fromtimestamp(ts + off, timezone.utc)
            out["d"].append(int(d.strftime("%Y%m%d")))
            out["c"].append(round(c, 2))
            out["v"].append(int(v or 0))
            # 開高低與收盤同樣已還原分割／股票股利；缺值時以收盤代替
            o, h, lo = (round(x, 2) if x is not None else round(c, 2) for x in (o, h, lo))
            out["o"].append(o)
            out["h"].append(max(h, o, round(c, 2)))
            out["l"].append(min(lo, o, round(c, 2)))
        # 盤中 Yahoo 的當天 K 棒是即時價：收盤前不納入（之後由收盤後的更新補上）
        now = datetime.now()
        if interval == "1d" and out["d"] and out["d"][-1] == today_int() and now.hour * 100 + now.minute < MIS_READY:
            for k in ("d", "c", "v", "o", "h", "l"):
                out[k].pop()
        return out
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _roc_date(s):
    s = s.strip()
    return (int(s[:-4]) + 1911) * 10000 + int(s[-4:])


def fetch_latest_quotes():
    """證交所 + 櫃買 OpenAPI 的最新一日行情。回傳 {code: (date, close, volume, open, high, low)}。"""
    out = {}

    def ohlc(c, *xs):
        vals = []
        for x in xs:
            try:
                vals.append(float(str(x).replace(",", "")))
            except (TypeError, ValueError):
                vals.append(c)
        return vals

    r = _request("GET", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    if r is not None and r.status_code == 200:
        for x in r.json():
            try:
                c = float(x["ClosingPrice"])
                out[x["Code"]] = (_roc_date(x["Date"]), c, int(x["TradeVolume"]),
                                  *ohlc(c, x.get("OpeningPrice"), x.get("HighestPrice"), x.get("LowestPrice")))
            except (ValueError, KeyError):
                pass
    # 櫃買從國外（GitHub Actions）連很慢又不穩：5 MB 要 60–80 秒、偶爾 525／斷線（2026/12/16 實測），放寬逾時
    r = _request("GET", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", tries=3, timeout=150)
    if r is not None and r.status_code == 200:
        for x in r.json():
            try:
                c = float(x["Close"])
                out[x["SecuritiesCompanyCode"]] = (_roc_date(x["Date"]), c, int(x["TradingShares"]),
                                                   *ohlc(c, x.get("Open"), x.get("High"), x.get("Low")))
            except (ValueError, KeyError):
                pass
    return out


MIS_READY = 1335     # 收盤 13:30；證交所即時行情 13:30、加權指數 13:33 就有最後成交（2026/11/24 實測）


def fetch_official_today(d):
    """當天的官方收盤（比 OpenAPI 早）：證交所 MI_INDEX（2026/11/24 實測 13:55 已有）與
    櫃買中心上櫃每日收盤行情（較晚）。還沒公布的市場回傳空的。格式同 fetch_latest_quotes。"""
    out = {}

    def f(x):
        try:
            return float(str(x).replace(",", ""))
        except ValueError:
            return None

    r = _request("GET", f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=ALLBUT0999&response=json", tries=2)
    try:
        for t in r.json().get("tables", []):
            fl = t.get("fields") or []
            if "證券代號" not in fl or "收盤價" not in fl:
                continue
            ic, iv, io, ih, il, iz = (fl.index(k) for k in ("證券代號", "成交股數", "開盤價", "最高價", "最低價", "收盤價"))
            for x in t.get("data", []):
                c = f(x[iz])
                if c:
                    out[x[ic].strip()] = (d, c, int(f(x[iv]) or 0), f(x[io]) or c, f(x[ih]) or c, f(x[il]) or c)
    except (AttributeError, ValueError, IndexError, TypeError):
        pass
    s = str(d)
    r = _request("GET", f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={s[:4]}/{s[4:6]}/{s[6:]}&type=EW&response=json",
                 tries=4, timeout=90)
    try:
        for t in r.json().get("tables", []):
            fl = [k.strip() for k in t.get("fields") or []]
            if "代號" not in fl or "收盤" not in fl:
                continue
            ic, iz, io, ih, il, iv = (fl.index(k) for k in ("代號", "收盤", "開盤", "最高", "最低", "成交股數"))
            for x in t.get("data", []):
                c = f(x[iz])
                if c:
                    out[x[ic].strip()] = (d, c, int(f(x[iv]) or 0), f(x[io]) or c, f(x[ih]) or c, f(x[il]) or c)
    except (AttributeError, ValueError, IndexError, TypeError):
        pass
    return out


def fetch_mis_quotes(rows):
    """證交所即時行情（mis，上市上櫃都有）的當日收盤：收盤後幾分鐘就有，比 OpenAPI 早好幾個小時。
    rows = [(code, market)]。只回傳 13:30 收盤後、有最後成交價的個股（約 8 成；
    收盤那一刻沒有撮合的個股 z 是「-」，留給之後的 OpenAPI 補）。成交量由張換成股，與 OpenAPI 一致。"""
    keys = [f"{'otc' if m == 'otc' else 'tse'}_{c}.tw" for c, m in rows]
    out = {}
    for i in range(0, len(keys), 100):        # 一次超過 100 檔會回傳空的
        r = _request("GET", "https://mis.twse.com.tw/stock/api/getStockInfo.jsp", tries=2,
                     params={"ex_ch": "|".join(keys[i:i + 100]), "json": 1, "delay": 0})
        try:
            arr = r.json().get("msgArray", [])
        except (AttributeError, ValueError):
            arr = []
        for x in arr:                         # 逐檔處理：沒有收盤價（z 為「-」）的只跳過那一檔
            try:
                if x.get("t", "") < "13:30:00":
                    continue
                c = float(x["z"])
                o, h, lo = (float(x[k]) if x.get(k) not in (None, "-", "") else c for k in ("o", "h", "l"))
                out[x["c"]] = (int(x["d"]), c, int(float(x.get("v") or 0)) * 1000, o, h, lo)
            except (KeyError, TypeError, ValueError):
                pass
        time.sleep(0.5)
    return out


# ---------- 三大法人買賣超 ----------
def _chips_twse(d, tries=4):
    """上市：{code: (外資, 投信, 自營商)}；還沒公布或失敗回傳 None。"""
    r = _request("GET", f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json", tries=tries)
    try:
        j = r.json()
        out = {x[0].strip(): ((_num(x[4]) or 0) + (_num(x[7]) or 0), _num(x[10]) or 0, _num(x[11]) or 0) for x in j["data"]}
        return out if j.get("stat") == "OK" and len(out) >= MIN_ROWS else None
    except (AttributeError, ValueError, KeyError, IndexError, TypeError):
        return None


def _chips_tpex(d, tries=4):
    """上櫃：格式同上。"""
    s = str(d)
    r = _request("GET", "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade"
                        f"?date={s[:4]}/{s[4:6]}/{s[6:]}&type=Daily&sect=EW&response=json", tries=tries)
    try:
        out = {x[0].strip(): (_num(x[10]) or 0, _num(x[13]) or 0, _num(x[22]) or 0) for x in r.json()["tables"][0]["data"]}
        return out if len(out) >= MIN_ROWS else None
    except (AttributeError, ValueError, KeyError, IndexError, TypeError):
        return None


MIN_ROWS = 300      # 一個市場少於這個檔數就當作還沒公布完


def fetch_chips(d):
    """某一交易日全市場三大法人買賣超股數。回傳 {code: (外資, 投信, 自營商)}；失敗回傳 None。
    外資含外資自營商（與證交所「外資及陸資」合計一致）；自營商為自行買賣＋避險合計。
    上市、上櫃公布時間不同，缺一個就當失敗：只存一半的話那天會被當成已有資料，另一半永遠補不回來。"""
    a = _chips_twse(d)
    b = _chips_tpex(d) if a else None
    return {**a, **b} if b else None


CHIPS_START = 20210101      # 法人買賣超保留的起始日（回測用）


def tw_trading_days(con):
    """台股交易日：取資料最新、最長的個股，只算有成交量的日子。
    不能用最長的序列（AI 合理價的國際行情 m:^N225 更長，是日本的交易日）；
    Yahoo 在台股休市日偶爾有成交量 0 的假 K 棒（如 2026/10/23），也要排除。"""
    row = con.execute("SELECT code FROM price WHERE code NOT LIKE '^%' AND code NOT LIKE 'm:%' "
                      "ORDER BY last_date DESC, length(data) DESC LIMIT 1").fetchone()
    if not row:
        return []
    p = db.get_price(con, row[0])
    return [d for d, v in zip(p["d"], p["v"]) if v]


# 當天資料最早可能公布的時間（hhmm）。之前不抓當天，免得每次都記一筆失敗。實際幾點公布由 wait_ready 每分鐘去問。
CHIPS_READY, MARGIN_READY = 1445, 2030


def _not_yet(dates, ready):
    now = datetime.now()
    return [d for d in dates if not (d == today_int() and now.hour * 100 + now.minute < ready)]


def update_chips(con, log=print, days=22, since=None, refill_dealer=False):
    """補齊最近 days 個交易日（或 since 之後全部）的三大法人買賣超（證交所有頻率限制，每次間隔 3 秒）。
    refill_dealer：連同已有外資／投信、但還沒有自營商的日子一起重抓。"""
    alld = tw_trading_days(con)
    if not alld:
        return
    dates = _not_yet([d for d in alld if d >= since] if since else alld[-days:], CHIPS_READY)
    q = "SELECT DISTINCT date FROM chips" + (" WHERE dealer_net IS NOT NULL" if refill_dealer else "")
    have = {x[0] for x in con.execute(q)}
    n = 0
    for d in dates:
        if d in have:
            continue
        m = fetch_chips(d)
        time.sleep(3)
        if not m:
            log(f"  [警告] {d} 法人買賣超抓取失敗，下次更新會重試")
            continue
        con.executemany("INSERT OR REPLACE INTO chips(code,date,foreign_net,trust_net,dealer_net) VALUES(?,?,?,?,?)",
                        [(c, d, f, t, dl) for c, (f, t, dl) in m.items() if re.fullmatch(r"\d{4}", c)])
        con.commit()
        n += 1
        if n % 50 == 0:
            log(f"  法人買賣超：已補 {n} 天（{d}）")
    log(f"  法人買賣超：新增 {n} 個交易日")


def _mis_index_close():
    """證交所即時行情的加權指數當天收盤 (日期, 收, 量=0, 開, 高, 低)；13:33 才有最後一筆，還沒有就回傳 None。"""
    r = _request("GET", "https://mis.twse.com.tw/stock/api/getStockInfo.jsp", tries=3, params={"ex_ch": "tse_t00.tw", "json": 1, "delay": 0})
    try:
        x = r.json()["msgArray"][0]
        if int(x["d"]) != today_int() or x["t"] < "13:33:00":
            return None
        return (int(x["d"]), float(x["z"]), 0, float(x["o"]), float(x["h"]), float(x["l"]))
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return None


def update_index(con, log=print):
    """加權指數（Yahoo ^TWII），存在 price 表、代號 ^TWII，供大盤多空判斷。"""
    p1 = int(datetime(START_YEAR, 1, 1, tzinfo=timezone.utc).timestamp())
    r = _request("GET", f"https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?period1={p1}"
                        f"&period2={int(time.time()) + 86400}&interval=1d")
    try:
        res = r.json()["chart"]["result"][0]
        off = res["meta"].get("gmtoffset", 28800)
        q = res["indicators"]["quote"][0]
        p = {"d": [], "c": [], "v": [], "o": [], "h": [], "l": []}
        for ts, c, v, o, h, lo in zip(res["timestamp"], q["close"], q["volume"], q["open"], q["high"], q["low"]):
            if c is None:
                continue
            p["d"].append(int(datetime.fromtimestamp(ts + off, timezone.utc).strftime("%Y%m%d")))
            for k, x in (("c", c), ("o", o), ("h", h), ("l", lo)):
                p[k].append(round(x if x is not None else c, 2))
            p["v"].append(int(v or 0))
        # Yahoo 的台股延遲約 20 分鐘（2026/12/31 實測：13:41 給的「收盤」是 13:21 的值，網站到 14:47 前都是錯的）。
        # 它最後一筆早於 13:33 時，當天改用證交所即時行情的收盤；那邊也還沒有就先不納入
        if p["d"] and p["d"][-1] == today_int():
            last = datetime.fromtimestamp(res["meta"].get("regularMarketTime", 0) + off, timezone.utc)
            if last.hour * 100 + last.minute < 1333:
                for k in p:
                    p[k].pop()
                x = _mis_index_close()
                if x:
                    for k, v in zip(("d", "c", "v", "o", "h", "l"), x):
                        p[k].append(v)
        # Yahoo 偶爾某天收盤是空值（2026/11/24 實測）：整串覆蓋會把之前存的那天蓋掉，所以和舊資料合併
        old = db.get_price(con, "^TWII")
        if old["d"]:
            p = db.merge_price(old, p)
        # Yahoo 的指數成交量不可靠，改用證交所每月成交統計的「成交金額」（億元）
        # 成交金額以億元計（約數千到數萬）；超過 10 萬的是早期誤存的 Yahoo 成交量，要重抓
        amt = {d: v for d, v in zip(old["d"], old["v"]) if v and v < 1e5}
        need = sorted({d // 100 for d in p["d"] if d not in amt} | {p["d"][-1] // 100})
        fail = 0
        close = {}      # 證交所的加權收盤：補 Yahoo 和舊資料都沒有的日子（只有收盤，開高低以收盤代替）
        for ym in need:
            r = _request("GET", f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ym}01&response=json")
            try:
                for row in r.json().get("data", []):
                    dd = _roc_date(row[0].replace("/", ""))
                    amt[dd] = round(_num(row[2]) / 1e8, 1)
                    if _num(row[4]):
                        close[dd] = _num(row[4])
            except (AttributeError, KeyError, IndexError, TypeError, ValueError):
                fail += 1
            time.sleep(3)
        miss = {d: c for d, c in close.items() if d not in set(p["d"]) and d >= p["d"][0]}
        if miss:
            p = db.merge_price(p, {"d": list(miss), "c": list(miss.values()), "v": [0] * len(miss),
                                   "o": list(miss.values()), "h": list(miss.values()), "l": list(miss.values())})
        p["v"] = [amt.get(d, 0) for d in p["d"]]
        db.put_price(con, "^TWII", p)
        con.commit()
        log(f"  加權指數更新至 {p['d'][-1]}" + (f"（{fail} 個月成交金額抓取失敗）" if fail else ""))
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        log("  [警告] 加權指數抓取失敗，下次更新會重試")
    update_otc_index(con, log)


def update_otc_index(con, log=print):
    """櫃買指數（Yahoo 沒有），從櫃買中心逐月抓開高低收與成交金額（億元），存在 price 表、代號 ^TWOII。
    已有資料時只重抓最近兩個月。"""
    old = db.get_price(con, "^TWOII")
    today = date.today()
    if old["d"] and any(old["v"]):
        y, m = divmod(old["d"][-1] // 100, 100)
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    else:
        y, m = START_YEAR, 1
    new = {"d": [], "c": [], "v": [], "o": [], "h": [], "l": []}
    fail = 0
    while (y, m) <= (today.year, today.month):
        r = _request("GET", f"https://www.tpex.org.tw/www/zh-tw/indexInfo/inx?date={y}/{m:02d}/01&response=json")
        try:
            for row in r.json()["tables"][0]["data"]:
                dd = int(row[0].replace("/", ""))
                o, h, lo, c = (_num(x) for x in row[1:5])
                if c is None:
                    continue
                new["d"].append(dd); new["c"].append(c); new["v"].append(0)
                new["o"].append(o if o is not None else c); new["h"].append(h if h is not None else c)
                new["l"].append(lo if lo is not None else c)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            fail += 1
        time.sleep(2)
        # 同月的日成交量值（成交金額單位千元）
        r = _request("GET", f"https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex?date={y}/{m:02d}/01&response=json")
        try:
            amt = {_roc_date(row[0].replace("/", "")): round(_num(row[2]) / 1e5, 1) for row in r.json()["tables"][0]["data"]}
            for j, dd in enumerate(new["d"]):
                if dd in amt:
                    new["v"][j] = amt[dd]
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            fail += 1
        time.sleep(2)
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    if new["d"]:
        db.put_price(con, "^TWOII", db.merge_price(old, new) if old["d"] else new)
        con.commit()
        log(f"  櫃買指數更新至 {new['d'][-1]}")
    if fail:
        log(f"  [警告] 櫃買指數有 {fail} 個月抓取失敗，下次更新會重試")


# ---------- 融資融券 ----------
def _margin_twse(d, tries=4):
    """上市：{code: (資餘, 資限額, 券餘)}；還沒公布或失敗回傳 None。"""
    r = _request("GET", f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={d}&selectType=ALL&response=json", tries=tries)
    try:
        j = r.json()
        if j.get("stat") != "OK":
            return None
        t = next(t for t in j["tables"] if t.get("data") and len(t["data"]) > 100)
        out = {x[0].strip(): (_num(x[6]), _num(x[7]), _num(x[12])) for x in t["data"]}
        return out if len(out) >= MIN_ROWS else None
    except (AttributeError, ValueError, KeyError, IndexError, StopIteration, TypeError):
        return None


def _margin_tpex(d, tries=4):
    """上櫃：格式同上。"""
    s = str(d)
    r = _request("GET", f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={s[:4]}/{s[4:6]}/{s[6:]}&response=json", tries=tries)
    try:
        out = {x[0].strip(): (_num(x[6]), _num(x[9]), _num(x[14])) for x in r.json()["tables"][0]["data"]}
        return out if len(out) >= MIN_ROWS else None
    except (AttributeError, ValueError, KeyError, IndexError, TypeError):
        return None


def fetch_margin(d):
    """某一交易日全市場融資餘額、融資限額、融券餘額（張）。回傳 {code: (資餘, 資限額, 券餘)}；缺一個市場或失敗回傳 None。"""
    a = _margin_twse(d)
    if a:
        time.sleep(1.5)
    b = _margin_tpex(d) if a else None
    return {**a, **b} if b else None


# ---------- 等當天資料公布（GitHub 的 wait.yml 用）----------
def wait_ready(what, until, log=print, every=60):
    """每分鐘問一次證交所、櫃買，當天的資料兩邊都公布了就回傳 {市場: "HH:MM:SS"}；到 until（hhmm）還沒有、或今天休市回傳 None。
    what：chips（三大法人）、margin（融資融券）。不碰資料庫。"""
    d = today_int()
    src = {"chips": {"上市": _chips_twse, "上櫃": _chips_tpex}, "margin": {"上市": _margin_twse, "上櫃": _margin_tpex}}[what]
    seen, opened, n = {}, False, 0
    while True:
        t0 = time.time()
        for k, f in src.items():
            if k not in seen and f(d, tries=1):
                seen[k] = datetime.now().strftime("%H:%M:%S")
                log(f"  {k}已公布（{seen[k]}，第 {n + 1} 次查詢）")
        if len(seen) == len(src):
            return seen
        hm = int(datetime.now().strftime("%H%M"))
        if hm >= until:
            return None
        if not opened and hm >= 1530:           # 收盤行情 13:55 左右就有；這時還沒有就是休市
            r = _request("GET", f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=MS&response=json")
            try:
                opened = r.json().get("stat") == "OK"
            except (AttributeError, ValueError):
                opened = True                   # 連線問題不能當休市
            if not opened:
                log("  今天休市，不用等")
                return None
        n += 1
        time.sleep(max(5, every - (time.time() - t0)))


def update_margin(con, log=print, days=22, since=None):
    """補齊最近 days 個交易日（或 since 之後全部）的融資融券（每次間隔 3 秒）。"""
    alld = tw_trading_days(con)
    if not alld:
        return
    dates = _not_yet([d for d in alld if d >= since] if since else alld[-days:], MARGIN_READY)
    have = {x[0] for x in con.execute("SELECT DISTINCT date FROM margin")}
    n = 0
    for d in dates:
        if d in have:
            continue
        m = fetch_margin(d)
        time.sleep(3)
        if not m:
            log(f"  [警告] {d} 融資融券抓取失敗，下次更新會重試")
            continue
        con.executemany("INSERT OR REPLACE INTO margin(code,date,fin_bal,fin_limit,short_bal) VALUES(?,?,?,?,?)",
                        [(c, d, *v) for c, v in m.items() if re.fullmatch(r"\d{4}", c)])
        con.commit()
        n += 1
        if n % 50 == 0:
            log(f"  融資融券：已補 {n} 天（{d}）")
    log(f"  融資融券：新增 {n} 個交易日")


# ---------- 董監持股與質押 ----------
# ---------- 財報公布日（證交所電子書：每家公司一次就能查到歷年各季財報的上傳時間）----------
def fetch_report_dates(code):
    """回傳 {(西元年, 季): yyyymmdd}（同一季多個檔案取最早上傳的）；失敗回傳 None。上市、上櫃都查得到。"""
    r = _request("GET", f"https://doc.twse.com.tw/server-java/t57sb01?step=1&colorchoice=1&co_id={code}"
                        "&year=&seamon=&mtype=A&check2858=Y&", tries=2)   # check2858：金控直接列本身的報告，不停在子公司選單
    if r is None or r.status_code != 200:
        return None
    t = r.content.decode("big5", "replace")
    if "電子資料查詢作業" not in t:
        return None
    out = {}
    for row in t.split("<tr>"):
        m = re.search(r">(\d{2,3}) 年 第([一二三四])季<", row)
        d = re.search(r">(\d{2,3})/(\d{2})/(\d{2}) \d{2}:\d{2}:\d{2}<", row)
        if not (m and d and "財務報告書" in row):
            continue
        k = (int(m.group(1)) + 1911, "一二三四".index(m.group(2)) + 1)
        v = (int(d.group(1)) + 1911) * 10000 + int(d.group(2)) * 100 + int(d.group(3))
        if v < k[0] * 10000:               # 來源年度打錯（例：5285 有一筆標成 2108 年）
            continue
        out[k] = min(out.get(k, v), v)
    return out


def update_report_dates(con, log=print, since_year=2015, full=False, until=None, max_n=None, max_streak=8):
    """補財報公布日：已有季報 EPS、但還沒有公布日的公司才查（每家一次查全部年度）。
    full=True 時全部公司重查一次（第一次回補用，約 2,000 次請求、間隔 2 秒，約 1.5 小時）。
    max_n：這次最多查幾家（update 用，避免還沒回補完時每次更新都要跑 40 分鐘）。
    max_streak：連續幾家失敗就停（被擋時每家要等約 2 分鐘，收盤自動更新用小一點的值）。"""
    if full:
        codes = [c for (c,) in con.execute("SELECT DISTINCT code FROM eps_cum WHERE year >= ? ORDER BY code", (since_year,))]
    else:
        codes = [c for (c,) in con.execute(
            "SELECT DISTINCT e.code FROM eps_cum e LEFT JOIN report_dates r "
            "ON r.code = e.code AND r.year = e.year AND r.season = e.season "
            "WHERE e.year >= ? AND r.date IS NULL ORDER BY e.code", (since_year,))]
    # 3 天內查過就先不查（全部重查時只跳過今天查過的，中斷後重跑會接著查）；最久沒查的排前面，
    # 免得一直查不到的公司每次都佔掉名額，後面的永遠輪不到
    tried = {k[3:]: d for k, d in con.execute("SELECT key, fetched_at FROM fetch_log WHERE key LIKE 'rd:%'")}
    since = today_int() if full else int((datetime.now() - timedelta(days=2)).strftime("%Y%m%d"))
    codes = sorted((c for c in codes if tried.get(c, 0) < since), key=lambda c: (tried.get(c, 0), c))
    if max_n is not None and len(codes) > max_n:
        log(f"  財報公布日：還有 {len(codes)} 家沒有公布日，這次先查 {max_n} 家（全部回補用 reportdates --full）")
        codes = codes[:max_n]
    # 一次只查一家、間隔 2 秒：2026/12/07 用 3 個並行，約 400 家後就被暫時擋掉。被擋時等 20 秒再試，連續失敗太多就停。
    n = fail = streak = 0
    for c in codes:
        if until and int(datetime.now().strftime("%H%M")) >= until:
            log(f"  財報公布日：到 {until} 先停（已查 {n} 家），下次會接著查")
            break
        got = None
        for k in range(3):
            got = fetch_report_dates(c)
            time.sleep(2)
            if got is not None:
                break
            time.sleep(20 * (k + 1))
        if got is None:
            fail += 1
            streak += 1
            if streak >= max_streak:
                log(f"  [警告] 電子書查詢連續失敗，先停（已查 {n} 家），下次更新會接著查")
                break
            continue
        streak = 0
        con.executemany("INSERT OR REPLACE INTO report_dates(code, year, season, date) VALUES(?,?,?,?)",
                        [(c, y, q, d) for (y, q), d in got.items() if y >= since_year])
        con.execute("INSERT OR REPLACE INTO fetch_log(key, fetched_at, rows, final) VALUES(?,?,?,0)",
                    (f"rd:{c}", today_int(), len(got)))
        n += 1
        if n % 100 == 0:
            con.commit()
            log(f"  財報公布日：已查 {n}/{len(codes)} 家")
    con.commit()
    log(f"  財報公布日：查了 {n} 家" + (f"，{fail} 家失敗（下次重試）" if fail else ""))


def update_insiders(con, log=print):
    """董監事（含其關係人）持股與質押股數，上市＋上櫃最新一個月；每月存一份快照。"""
    rows = {}
    for url in ("https://openapi.twse.com.tw/v1/opendata/t187ap11_L",
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O"):
        r = _request("GET", url)
        try:
            for x in r.json():
                if not any(k in x.get("職稱", "") for k in ("董事", "監察人")):
                    continue
                code, ym = x["公司代號"].strip(), x["資料年月"].strip()
                ym = (int(ym[:-2]) + 1911) * 100 + int(ym[-2:])
                hold = (_num(x.get("目前持股") or "0") or 0) + (_num(x.get("內部人關係人目前持股合計") or "0") or 0)
                pled = (_num(x.get("設質股數") or "0") or 0) + (_num(x.get("內部人關係人設質股數") or "0") or 0)
                h, p_ = rows.get((code, ym), (0.0, 0.0))
                rows[(code, ym)] = (h + hold, p_ + pled)
        except (AttributeError, ValueError, KeyError, TypeError):
            log(f"  [警告] 董監持股抓取失敗：{url.split('/')[2]}")
        time.sleep(2)
    con.executemany("INSERT OR REPLACE INTO insiders(code,ym,hold,pledged) VALUES(?,?,?,?)",
                    [(c, ym, h, p_) for (c, ym), (h, p_) in rows.items() if re.fullmatch(r"\d{4}", c)])
    con.commit()
    log(f"  董監持股與質押：{len({c for c, _ in rows})} 家")


# ---------- 更新流程 ----------
def eps_deadline(year, season):
    return {1: date(year, 5, 15), 2: date(year, 8, 14), 3: date(year, 11, 14),
            4: date(year + 1, 3, 31)}[season]


def update_revenue(con, log=print, budget=None):
    """budget：最多花幾秒（收盤自動更新用，網站連不上時不要拖住整個流程；沒抓完的下次會接著抓）。"""
    t0 = time.time()
    today = date.today()
    tint = today_int()
    y, m = START_YEAR, 1
    last = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    total_new, newest = 0, None
    while (y, m) <= last:
        ym = y * 100 + m
        age = (today.year - y) * 12 + today.month - m
        for market in ("sii", "otc"):
            key = f"rev:{market}:{ym}"
            lg = db.log_get(con, key)
            if lg and lg[2]:
                continue
            if budget and time.time() - t0 > budget:
                log("  [警告] 月營收抓太久，先停，下次更新會接著抓")
                return total_new, newest
            rows = fetch_revenue(market, y, m)
            time.sleep(MOPS_GAP)
            if rows is None:
                if age > 1:
                    log(f"  [警告] {market} {ym} 月營收抓取失敗，下次更新會重試")
                continue
            n = db.upsert_revenue(con, [(c, nm, ind, market, rv) for c, nm, ind, rv in rows], ym, tint)
            db.log_put(con, key, tint, len(rows), final=(age >= 3 and len(rows) > 0))
            con.commit()
            total_new += n
            if rows:
                newest = ym
            if n:
                log(f"  月營收 {market} {ym}: 新增 {n} 家（共 {len(rows)} 家）")
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return total_new, newest


def update_eps(con, log=print, budget=None):
    """抓損益表（EPS、三率、業外）與資產負債表（每股淨值）。budget 同 update_revenue。"""
    t0 = time.time()
    today = date.today()
    tint = today_int()
    total_new = 0
    for y in range(START_YEAR, today.year + 1):
        for s in (1, 2, 3, 4):
            if date(y, s * 3, 28) > today:      # 該季尚未結束
                continue
            final_ok = today > eps_deadline(y, s) + timedelta(days=45)
            for kind in ("is", "bs"):
                for market in ("sii", "otc"):
                    key = f"{kind}:{market}:{y}:{s}"
                    lg = db.log_get(con, key)
                    if lg and lg[2]:
                        continue
                    if budget and time.time() - t0 > budget:
                        log("  [警告] 季報抓太久，先停，下次更新會接著抓")
                        return total_new
                    m = fetch_statement(kind, market, y, s)
                    time.sleep(MOPS_GAP)
                    if m is None:
                        log(f"  [警告] {market} {y}Q{s} {'損益表' if kind == 'is' else '資產負債表'}抓取失敗，下次更新會重試")
                        continue
                    if kind == "is":
                        n = db.upsert_eps(con, {c: d["eps"] for c, d in m.items() if d["eps"] is not None}, y, s, tint)
                        db.upsert_rows(con, "fin_cum", FIN_COLS, m, y, s, tint)
                    else:
                        n = db.upsert_rows(con, "bs", BS_COLS, m, y, s, tint)
                    db.log_put(con, key, tint, len(m), final=(final_ok and len(m) > 0))
                    con.commit()
                    total_new += n
                    if n:
                        log(f"  {'損益表' if kind == 'is' else '資產負債表'} {market} {y}Q{s}: 新增 {n} 家（共 {len(m)} 家）")
    return total_new


def active_stocks(con):
    """近 4 個月內有申報營收的公司。"""
    t = date.today()
    idx = t.year * 12 + t.month - 1 - 4
    cutoff = (idx // 12) * 100 + idx % 12 + 1
    return con.execute(
        "SELECT s.code, s.market FROM stocks s WHERE EXISTS("
        "SELECT 1 FROM revenue r WHERE r.code=s.code AND r.ym>=?) ORDER BY s.code", (cutoff,)).fetchall()


def update_prices_full(con, log=print, codes=None):
    """增量更新股價：新股票抓整段，其他只補缺的日子（已有的官方收盤不覆蓋）。
    分割與股利由 update_events 處理；有它還沒採用的新分割（Yahoo 沒還原完）就先不動那一檔。"""
    stocks = active_stocks(con)
    if codes:
        stocks = [s for s in stocks if s[0] in codes]
    last = dict(con.execute("SELECT code, last_date FROM price"))
    known = {(c, d) for c, d in con.execute("SELECT code, date FROM splits")}
    seeded = db.log_get(con, "splits:seeded")
    dseeded = db.log_get(con, "divs:seeded")
    ohlc = db.log_get(con, "ohlc:seeded")      # 第一次存開高低：全部整段重抓
    start0 = START_YEAR * 10000 + 101

    def job(s):
        code, market = s
        ld = last.get(code)
        if not ld or not ohlc:
            return code, fetch_yahoo(code, market, start0), True
        d = datetime.strptime(str(ld), "%Y%m%d") - timedelta(days=10)
        p = fetch_yahoo(code, market, int(d.strftime("%Y%m%d")))
        if not seeded or not dseeded:      # 第一次：補抓完整期間的 split／現金股利紀錄
            h = fetch_yahoo(code, market, start0, interval="3mo")
            if p and h:
                if not seeded:
                    p["splits"] = h["splits"]
                p["divs"] = h["divs"]
        elif p and any((code, sd) not in known for sd, _ in p["splits"]):
            return code, None, False
        return code, p, False

    done = fail = resplit = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for code, p, full in ex.map(job, stocks):
            done += 1
            if p is None or not p["d"]:
                fail += 1
            else:
                for sd, ratio in p.pop("splits"):
                    if (code, sd) not in known:
                        resplit += 1
                    con.execute("INSERT OR REPLACE INTO splits(code,date,ratio) VALUES(?,?,?)", (code, sd, ratio))
                divs = p.pop("divs", [])
                if full:     # 整段重抓時 Yahoo 會重新還原歷史股利金額，舊紀錄一併換掉
                    con.execute("DELETE FROM dividends WHERE code=?", (code,))
                con.executemany("INSERT OR REPLACE INTO dividends(code,date,amount) VALUES(?,?,?)",
                                [(code, sd, amt) for sd, amt in divs])
                db.put_price(con, code, p if full else db.merge_price(p, db.get_price(con, code)))
            if done % 200 == 0:
                con.commit()
                log(f"  股價 {done}/{len(stocks)}")
    if fail < len(stocks) * 0.2:
        db.log_put(con, "splits:seeded", today_int(), resplit, True)
        db.log_put(con, "divs:seeded", today_int(), 0, True)
        db.log_put(con, "ohlc:seeded", today_int(), 0, True)
    con.commit()
    log(f"  股價更新完成：{done - fail} 檔成功，{fail} 檔無資料，新增 {resplit} 筆股票股利／分割紀錄")


def _adjusted(old, new, ds, ys):
    """Yahoo 整段股價（new）是否真的照分割表 ys 還原完。old／ds 是資料庫現有的股價與分割表 {日期: 倍率}。
    Yahoo 常先改最近幾天、隔幾天才改完整段（2026/12/24 實測 6231、6924），沒改完就採用會讓 K 線斷掉。"""
    a, b = dict(zip(old["d"], old["c"])), dict(zip(new["d"], new["c"]))
    com = [d for d in a if b.get(d)]
    if not com:
        return True
    bad = []
    for d in com:
        want = 1.0
        for sd, r in ys.items():
            want *= r if sd > d else 1
        for sd, r in ds.items():
            want /= r if sd > d else 1
        bad.append(abs(a[d] / b[d] / want - 1) > 0.01 + 0.011 / b[d])     # 低價股的四捨五入誤差另外放寬
    return sum(bad) <= len(com) * 0.01 and sum(bad[-30:]) <= 1


def update_events(con, log=print, budget=300, max_full=120):
    """股票股利／分割／減資與現金股利：每檔都拿 Yahoo 2019 年起的完整紀錄核對（季線，回應很小；約 2,000 檔 1 分鐘），
    所以隔多久沒跑都不會漏。有新的分割才整段重抓股價（要通過 _adjusted）；一天做完一次就不再查。
    被 Yahoo 擋（連續失敗）或超過 budget 秒就停，已核對的照樣寫入，下次再整份核對。"""
    if (db.log_get(con, "events") or (0, 0, 0))[0] == today_int():
        return None
    start0, t0 = START_YEAR * 10000 + 101, time.time()
    stocks = active_stocks(con)
    S, V = {}, {}
    for c, d, r in con.execute("SELECT code, date, ratio FROM splits"):
        S.setdefault(c, {})[d] = r
    for c, d, m in con.execute("SELECT code, date, amount FROM dividends"):
        V.setdefault(c, {})[d] = m
    streak = [0]

    def job(s):
        if streak[0] >= 12 or time.time() - t0 > budget:
            return s, None, True
        p = fetch_yahoo(s[0], s[1], start0, interval="3mo", tries=2)
        streak[0] = 0 if p else streak[0] + 1
        return s, p, False

    todo, n_div, fail, skipped = [], 0, 0, 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, p, skip in ex.map(job, stocks):
            skipped += skip
            if p is None:
                fail += not skip
                continue
            code, ds, dv = s[0], S.get(s[0], {}), V.get(s[0], {})
            if any(d not in ds or abs(ds[d] / r - 1) > 0.001 for d, r in p["splits"]):
                todo.append(s)
                continue
            ydays = {d for d, _ in p["divs"]}
            for d, m in p["divs"]:
                if d in dv:
                    continue
                # 除息日更正：同一筆換了日期，舊的刪掉，免得殖利率算兩次
                for x in [x for x in dv if x not in ydays and abs(_days(x) - _days(d)) <= 20]:
                    con.execute("DELETE FROM dividends WHERE code=? AND date=?", (code, x))
                con.execute("INSERT OR REPLACE INTO dividends(code,date,amount) VALUES(?,?,?)", (code, d, m))
                n_div += 1
    con.commit()

    done, wait = [], []
    for code, market in todo[:max_full]:
        y = fetch_yahoo(code, market, start0, tries=2) if time.time() - t0 < budget + 120 else None
        old = db.get_price(con, code)
        if not y or not y["d"] or not _adjusted(old, y, S.get(code, {}), dict(y["splits"])):
            wait.append(code)
            continue
        con.execute("DELETE FROM splits WHERE code=?", (code,))
        con.executemany("INSERT OR REPLACE INTO splits(code,date,ratio) VALUES(?,?,?)", [(code, d, r) for d, r in y["splits"]])
        con.execute("DELETE FROM dividends WHERE code=?", (code,))
        con.executemany("INSERT OR REPLACE INTO dividends(code,date,amount) VALUES(?,?,?)", [(code, d, m) for d, m in y["divs"]])
        new = {k: y[k] for k in ("d",) + db.PRICE_KEYS}
        tail = [i for i, d in enumerate(old["d"]) if d > new["d"][-1]]      # Yahoo 還沒有的最近幾天：沿用官方收盤
        if tail:
            new = db.merge_price({k: [(old.get(k) or old["c"])[i] for i in tail] for k in new}, new)
        db.put_price(con, code, new)
        done.append(code)
    wait += [c for c, _ in todo[max_full:]]
    if not skipped and fail < len(stocks) * 0.05:
        db.log_put(con, "events", today_int(), len(done) + n_div, True)
    con.commit()
    return (f"核對 {len(stocks) - fail - skipped}／{len(stocks)} 檔，新增現金股利 {n_div} 筆"
            + (f"；分割／股票股利還原 {len(done)} 檔：{'、'.join(done)}" if done else "")
            + (f"；Yahoo 還沒還原完，下次再試：{'、'.join(wait)}" if wait else "")
            + ("；沒核對完，下次再試" if skipped else ""))


def _days(d):
    return date(d // 10000, d // 100 % 100, d % 100).toordinal()


def update_rights(con, log=print):
    """現金增資（除權預告＋已除權）：新股股數與認購價，存 rights 表，只當提醒用。一天查一次。
    四個來源各自獨立，某一個連不上就保留舊資料；全部成功才記為今天已查。"""
    last = (db.log_get(con, "rights") or (0, 0, 0))[0]
    if last == today_int():
        return None
    today = date.today()
    t0 = min(date(last // 10000, last // 100 % 100, last % 100) if last else today, today) - timedelta(days=5 if last else 120)
    num = lambda x: float(re.sub(r"[^0-9.]", "", str(x or "")) or 0)
    roc = lambda s: int("".join(p.zfill(2) for p in re.findall(r"\d+", s))) + 19110000
    get = lambda u: _request("GET", u, tries=3, timeout=60).json()

    def twse_next():
        return [(x["Code"], int(x["Date"]) + 19110000,
                 num(x["SharesOffered"]) + num(x["SharesEmpOwner"]) + num(x["SharesholderOwner"]), num(x["SubscriptionPricePerShare"]))
                for x in get("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL")]

    def tpex_next():
        return [(x["SecuritiesCompanyCode"], int(x["ExRrightsExDividendDate"]) + 19110000,
                 num(x["AllocatedForPublicUnderwriting"]) + num(x["SubscribedByEmployees"]) + num(x["SubscribedByExistingShareholders"]),
                 0 if "註" in x["SubscriptionPricePerShare"] else num(x["SubscriptionPricePerShare"]))
                for x in get("https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost")]

    def twse_past():
        j = get(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={t0:%Y%m%d}&endDate={today:%Y%m%d}&response=json")
        out = []
        for x in j.get("data") or []:
            if "權" not in x[6]:
                continue
            code, d = x[11].split(",")
            time.sleep(0.6)
            v = get(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49UDetail?STK_NO={code}&T1={d}&response=json")["data"][0]
            out.append((code, int(d), num(v[6]), num(v[7])))
        return out

    def tpex_past():
        q = f"startDate={t0:%Y}%2F{t0:%m}%2F{t0:%d}&endDate={today:%Y}%2F{today:%m}%2F{today:%d}"
        j = get(f"https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?{q}&response=json")
        return [(x[1].strip(), roc(x[0]), num(x[15]), num(x[16])) for x in j["tables"][0]["data"]]

    n, bad = 0, []
    for job in (twse_past, tpex_past, twse_next, tpex_next):
        try:
            got = [r for r in job() if r[2] > 0]
        except Exception as e:
            bad.append(f"{job.__name__} {type(e).__name__}")
            continue
        for code, d, shares, price in got:
            # 除權日更正或改期重辦（股數相同）：只留日期最晚的一筆，免得同一次增資算兩次
            same = [x for x, m in con.execute("SELECT date, shares FROM rights WHERE code=? AND date<>?", (code, d))
                    if abs(_days(x) - _days(d)) <= (180 if m == shares else 60)]
            if any(x > d for x in same):
                continue
            for x in same:
                if x < d:
                    con.execute("DELETE FROM rights WHERE code=? AND date=?", (code, x))
            con.execute("INSERT OR REPLACE INTO rights(code,date,shares,price) VALUES(?,?,?,?)", (code, d, shares, price or None))
            n += 1
    if not bad:
        db.log_put(con, "rights", today_int(), n, True)
    con.commit()
    return f"現金增資 {n} 筆" + (f"；沒連上：{'、'.join(bad)}" if bad else "")


def update_new_prices(con, log=print, max_n=40):
    """新掛牌（有營收、還沒有任何股價）的公司：抓整段股價歷史。快速更新只會在既有歷史後面加一天。"""
    have = {c for (c,) in con.execute("SELECT code FROM price")}
    new = [c for c, _ in active_stocks(con) if c not in have][:max_n]
    if new:
        log(f"  新掛牌 {len(new)} 檔，抓股價歷史")
        update_prices_full(con, log, codes=set(new))


def update_prices_quick(con, log=print):
    """最新收盤，依序：OpenAPI（傍晚才更新到當天）→ 當天官方收盤（證交所 MI_INDEX 約 13:55、櫃買較晚）
    → 還缺的用證交所即時行情（收盤後幾分鐘）。即時行情的值之後會被官方收盤覆蓋。"""
    quotes = fetch_latest_quotes()
    rows = active_stocks(con)
    t, now = today_int(), datetime.now()
    n_off = n_mis = 0
    if now.weekday() < 5 and now.hour * 100 + now.minute >= MIS_READY:
        for c, q in fetch_official_today(t).items():
            if c not in quotes or quotes[c][0] < q[0]:
                quotes[c] = q
                n_off += 1
        stale = [(c, m) for c, m in rows if c not in quotes or quotes[c][0] < t]
        if stale:
            for c, q in fetch_mis_quotes(stale).items():
                if c not in quotes or quotes[c][0] < q[0]:
                    quotes[c] = q
                    n_mis += 1
    n = 0
    for code, _ in rows:
        if code not in quotes:
            continue
        d, c, v, o, h, lo = quotes[code]
        p = db.get_price(con, code)
        if not p["d"] or p["d"][-1] > d:
            continue
        db.put_price(con, code, db.merge_price(p, {"d": [d], "c": [c], "v": [v], "o": [o],
                                                   "h": [max(h, o, c)], "l": [min(lo, o, c)]}))
        n += 1
    con.commit()
    src = "、".join(s for s in ((f"當天官方收盤 {n_off} 檔" if n_off else ""),
                                (f"即時行情 {n_mis} 檔（官方收盤公布後會覆蓋）" if n_mis else "")) if s)
    log(f"  最新收盤已更新 {n} 檔" + (f"；其中{src}" if src else ""))
