"""AI 合理價線（大盤）：用國際股市、半導體、利率、油價、匯率、恐慌指數等「市場已經反映出來的價格」，
逐日以過去資料重新訓練，推出加權指數「照國際行情應該在哪裡」。大盤低於這條線＝相對國際與總經跌過頭。

- 地緣政治、戰爭、油價、AI 情緒等消息不直接讀新聞，而是透過油價、VIX、美債殖利率、美元、費半、那斯達克、
  韓股、日股反映出來；拆解各項對合理價的貢獻，就能看出近期哪些因素把合理價拉低多少。
- 美股、匯率、油價用「台股收盤前已收盤」的前一個交易日；韓股、日股與台股同時段，用同一天。
- 台灣景氣（燈號、出口等，國發會每月公布）用公布日隔天起才知道的值。
- 每天的合理價只用到前一天為止的資料估計係數（walk-forward），沒有偷看未來。
"""
import csv
import io
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone

import numpy as np

from . import db, fetch

START = 20050101
# (代號, 中文名, 是否取對數, 是否用前一個交易日, 係數方向：+1 只能正、-1 只能負、0 不限)
# 股市彼此高度相關，不限方向時係數會亂跳（例如 VIX 上升反而拉高合理價），拆解就失去意義，所以限制方向。
SERIES = [
    ("^TWII", "加權指數", True, False, 0),
    ("^SOX", "費城半導體", True, True, 1),
    ("^IXIC", "那斯達克", True, True, 1),
    ("^GSPC", "標普500", True, True, 1),
    ("^VIX", "VIX 恐慌指數", True, True, -1),
    ("^TNX", "美10年債殖利率", False, True, 0),
    ("BZ=F", "布蘭特油價", True, True, 0),
    ("DX-Y.NYB", "美元指數", True, True, -1),
    ("TWD=X", "美元兌台幣", True, True, -1),
    ("^KS11", "韓國綜合", True, False, 1),
    ("^N225", "日經225", True, False, 1),
]
# 國際行情頁（pe/world.py）另外要的，不進 AI 合理價的模型
EXTRA = [("TSM", "台積電 ADR", True, True, 1)]
# 台灣景氣（2027/01 加入）：國發會「景氣指標及燈號」每月 27 日前後公布上個月的。(代號, zip 內的檔名, 欄名, 是否換成年增率, 係數方向)
MACRO = [
    ("NDC_LIGHT", "景氣指標與燈號", "景氣對策信號綜合分數", False, 1),
    ("NDC_EXPORT", "景氣對策信號構成項目", "海關出口值", True, 1),
    ("NDC_ORDER", "領先指標構成項目", "外銷訂單動向指數", False, 1),
    ("NDC_M1B", "景氣對策信號構成項目", "貨幣總計數M1B", True, 1),
    ("NDC_IP", "景氣對策信號構成項目", "工業生產指數", True, 1),
    ("NDC_UNEMP", "落後指標構成項目", "失業率", False, -1),
]
MACRO_NAME = "台灣景氣"
MACRO_DAY = 28    # 保守當成次月 28 日收盤後才知道（29 日起用）
NDC_URL = ("https://ws.ndc.gov.tw/Download.ashx?u=LzAwMS9hZG1pbmlzdHJhdG9yLzEwL3JlbGZpbGUvNTc4MS82MzkyL2VhMjM1YmQ5LWQwNTIt"
           "NGE2OS1hYmZjLWQ1Yzc4NWQzZDBlMi56aXA%3d&n=5pmv5rCj5oyH5qiZ5Y%2bK54eI6JmfLnppcA%3d%3d&icon=.zip")
NDC_META = "https://data.gov.tw/api/v2/rest/dataset/6099"      # 上面的網址失效時，到這裡查新的
KEY = "m:"   # price 表中的代號前綴
# 期貨、匯率的日 K 以紐約／倫敦「當地午夜」標時間，夏令、冬令差一小時。一律用夏令時差換成日期，兩季都落在正確那天；
# 用 Yahoo 回傳的目前時差會在冬天把夏令期間整段算早一天（2026/12/14 修）。週末的是週日晚盤的盤中殘值，不用。
DAY_OFF = {"BZ=F": -4 * 3600, "DX-Y.NYB": -4 * 3600, "TWD=X": 3600}


def is_weekend(d):
    return datetime.strptime(str(d), "%Y%m%d").weekday() > 4


def fetch_series(sym, start=START):
    from urllib.parse import quote
    p1 = int(datetime.strptime(str(start), "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?period1={p1}"
           f"&period2={int(time.time()) + 86400}&interval=1d")
    r = fetch._request("GET", url)
    if r is None or r.status_code != 200:
        return None
    try:
        res = r.json()["chart"]["result"][0]
        off = DAY_OFF.get(sym, res["meta"].get("gmtoffset", 0))
        out = {"d": [], "c": [], "v": []}
        for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c is None or c <= 0:
                continue
            d = int(datetime.fromtimestamp(ts + off, timezone.utc).strftime("%Y%m%d"))
            if sym in DAY_OFF and is_weekend(d):
                continue
            if out["d"] and out["d"][-1] == d:
                out["c"][-1] = round(c, 4)
                continue
            out["d"].append(d)
            out["c"].append(round(c, 4))
            out["v"].append(0)
        return out
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def macro_due(t=None):
    """現在應該已經公布到哪個月（yyyymm）：29 日起是上個月，之前是上上個月。"""
    t = t or fetch.today_int()
    m = t // 10000 * 12 + t // 100 % 100 - 1 - (1 if t % 100 > MACRO_DAY else 2)
    return m // 12 * 100 + m % 12 + 1


def fetch_macro():
    """國發會景氣資料 {代號: {yyyymm: 值}}；抓不到回傳 None。"""
    def num(x):
        try:
            return float(x.replace(",", ""))
        except ValueError:
            return None

    def read(url):
        r = fetch._request("GET", url, tries=2)
        if r is None or r.status_code != 200 or r.content[:2] != b"PK":
            return None
        z = zipfile.ZipFile(io.BytesIO(r.content))
        out = {}
        for code, name, col, yoy, _ in MACRO:
            rows = list(csv.reader(io.StringIO(z.read(name + ".csv").decode("utf-8-sig"))))
            i = next(k for k, h in enumerate(rows[0]) if h.startswith(col))
            v = {int(re.sub(r"\D", "", x[0])[:6]): num(x[i]) for x in rows[1:] if x and x[0].strip()}
            v = {k: c for k, c in v.items() if c is not None}
            out[code] = {k: round((c / v[k - 100] - 1) * 100, 3) for k, c in v.items() if v.get(k - 100)} if yoy else v
        return out

    try:
        got = read(NDC_URL)
        if got is None:
            r = fetch._request("GET", NDC_META, tries=2)
            m = re.search(r'https://ws\.ndc\.gov\.tw/Download\.ashx[^"\s]+', r.text.replace("\\/", "/").replace("&amp;", "&")) if r is not None else None
            got = read(m.group()) if m else None
        return got
    except (KeyError, IndexError, StopIteration, ValueError, zipfile.BadZipFile):
        return None


def update_macro(con, log=print):
    """補國發會景氣資料。日期記資料月份的 1 日；已經存過的月份不改，保留當初看到的數字（國發會會回頭修正）。"""
    last = [(db.get_price(con, KEY + c)["d"] or [0])[-1] // 100 for c, *_ in MACRO]
    t = fetch.today_int()
    # 27 日下午起可能已經公布上個月的，先試；沒有公布不算失敗
    want = macro_due(t + MACRO_DAY + 1 - t % 100 if t % 100 in (MACRO_DAY - 1, MACRO_DAY) else t)
    if min(last) >= want:
        return
    got = fetch_macro()
    for code, *_ in MACRO:
        v = {k: c for k, c in ((got or {}).get(code) or {}).items() if k >= START // 100 - 200}
        old = db.get_price(con, KEY + code)
        v.update({d // 100: c for d, c in zip(old["d"], old["c"])})
        ks = sorted(v)
        if len(ks) > len(old["d"]):
            db.put_price(con, KEY + code, {"d": [k * 100 + 1 for k in ks], "c": [v[k] for k in ks], "v": [0] * len(ks)})
    last = min((db.get_price(con, KEY + c)["d"] or [0])[-1] // 100 for c, *_ in MACRO)
    if last < macro_due(t):
        log(f"  [警告] 國發會景氣資料只到 {last}，AI 合理價先沿用舊的，下次更新會重試")
    else:
        log(f"  國發會景氣資料到 {last}")


def update(con, log=print):
    fail = []
    update_macro(con, log)
    now = datetime.now()
    for sym, name, _, lag, _ in SERIES + EXTRA:
        p = fetch_series(sym)
        # 美股、油價、匯率：台灣時間隔天 05:30 以後才收完。晚上更新時 Yahoo 最後一根是盤中價，不納入
        while lag and p and p["d"] and now < datetime.strptime(str(p["d"][-1]), "%Y%m%d") + timedelta(days=1, hours=5, minutes=30):
            for k in p:
                p[k].pop()
        if not p or len(p["d"]) < 500:
            fail.append(name)
            continue
        # 台股、韓股、日股收盤前，Yahoo 當天的數字是盤中價：不納入。
        # 台股 13:33 有收盤；韓股、日股台灣時間 14:30 收盤（含收盤競價），14:40 後才算數。
        # 14:40 前算出的當天合理價，韓日用的是前一天的值（暫定），14:40 後重跑就會更新。
        ready = fetch.MIS_READY if sym == "^TWII" else 1440
        if sym in ("^TWII", "^KS11", "^N225") and p["d"][-1] == fetch.today_int() and now.hour * 100 + now.minute < ready:
            for k in p:
                p[k].pop()
        # Yahoo 偶爾某天收盤是空值（2026/11/24 加權實測）：和舊資料合併，不整串覆蓋
        old = db.get_price(con, KEY + sym)
        if old["d"]:
            p = db.merge_price(old, p)
        if sym == "^TWII":       # 還缺的日子用 K 線的加權（已用證交所收盤補齊）
            k = db.get_price(con, "^TWII")
            have = set(p["d"])
            miss = [(d, c) for d, c in zip(k["d"], k["c"]) if d not in have and d >= p["d"][0]]
            if miss:
                p = db.merge_price(p, {"d": [d for d, _ in miss], "c": [c for _, c in miss], "v": [0] * len(miss)})
        db.put_price(con, KEY + sym, p)
        time.sleep(1)
    con.commit()
    log("  國際行情（AI 合理價用）更新完成" + (f"；[警告] 抓取失敗：{'、'.join(fail)}" if fail else ""))


# ---- 模型 ----
# 回測（2009–2026，逐日只用過去資料）：偏離與之後 20／60 日報酬的相關，2018–2026 為 +0.13／+0.17，
# 低於合理價 1 個標準差以上時之後 20 日平均多漲約 2.4%；但 2009–2017 幾乎為 0（那段台股相對國際偏弱且持續）。
# 改用每日報酬版（近 N 日相對國際的累積落差）結論相同。所以只當參考線，不進選股規則、不當買賣訊號。
# 2026/11 試過視窗 2000、ridge 0.2：相關較高（2018–2026 +0.24／+0.33），但「低於合理價」的天數少很多
# （2018 後約 200 天 vs 現行約 510 天），使用者要的是較寬裕的參考線，所以不採用，維持現行參數。
# 回測也顯示這條線只有單向有用：低於合理價時之後報酬明顯較好；高於合理價（尤其年線上）和整體差不多，不是看空訊號。
# 加台積電 ADR、新興市場、恆生、日圓都沒幫助。
# 2027/01 加入台灣景氣 6 項（MACRO，懲罰較重 RIDGE_MACRO）：2018–2026 偏離與之後 20／60 日報酬的相關 +0.20／+0.16 → +0.25／+0.24，
# 低於合理價時 60 日上漲機率 81% → 84%，天數幾乎不變（546 → 537）；2009–2017 仍接近 0。換視窗、少任一項、晚公布都成立，
# 把景氣資料的時間錯開（假資料）20 次都沒有這個效果。美國總經（信用利差、殖利率曲線、CPI、失業率、M2 等）沒幫助；
# 台幣本來就在模型裡，拿掉會變差、加重也沒有更好。
WINDOW = 1000     # 約 4 年
MIN_OBS = 800
STEP = 5          # 每 5 個交易日重估一次係數
RIDGE = 0.01
RIDGE_MACRO = 0.1
_CACHE = {}


def _load(con):
    S = {s: db.get_price(con, KEY + s) for s, *_ in SERIES}
    if not S["^TWII"]["d"]:
        return None
    # 輸出日期：長期 ^TWII 的交易日，加上 K 線用的 ^TWII（含當天收盤），平日再加今天：
    # 美股等用前一晚收盤（台股開盤前就定了），韓日 14:40 收盤前先用前一天的值（暫定，compute 標 provisional）。
    # 今天這一點不存資料庫、每次即時算，休市日多出的這一點隔天就不見了。
    days = set(S["^TWII"]["d"]) | set(db.get_price(con, "^TWII")["d"])
    t = fetch.today_int()
    if datetime.now().weekday() < 5 and t > max(days):
        days.add(t)
    D = np.array(sorted(d for d in days if d >= S["^TWII"]["d"][0]))
    tw = dict(zip(S["^TWII"]["d"], S["^TWII"]["c"]))
    tw.update(zip(*(lambda p: (p["d"], p["c"]))(db.get_price(con, "^TWII"))))
    Y = np.array([np.log(tw[d]) if d in tw else np.nan for d in D])
    X = []
    # 用實際天數判斷資料是否太舊（直接相減 yyyymmdd 會在跨月時誤判，例如 20261201 − 20261130 = 71）
    days = lambda a: np.array([datetime.strptime(str(int(x)), "%Y%m%d").toordinal() for x in a])
    Dn = days(D)
    for sym, _, lg, lag, _ in SERIES[1:]:
        p = S[sym]
        d, c = np.array(p["d"]), np.array(p["c"], float)
        dn = days(d)
        i = np.searchsorted(d, D, side="left" if lag else "right") - 1
        v = np.where(i >= 0, c[np.clip(i, 0, None)], np.nan)
        v[np.where(i >= 0, Dn - dn[np.clip(i, 0, None)], 99999) > 10] = np.nan
        X.append(np.log(v) if lg else v)
    M = [db.get_price(con, KEY + c) for c, *_ in MACRO]
    if all(p["d"] for p in M):       # 還沒抓過就先不用，只用國際行情
        for p in M:
            # 資料月份 → 公布日（次月 MACRO_DAY 日），嚴格晚於公布日才用；晚公布就沿用上一個月的
            rel = np.array([(k // 12 * 100 + k % 12 + 1) * 100 + MACRO_DAY for k in (d // 10000 * 12 + d // 100 % 100 for d in p["d"])])
            i = np.searchsorted(rel, D, side="left") - 1
            X.append(np.where(i >= 0, np.array(p["c"], float)[np.clip(i, 0, None)], np.nan))
    return D, Y, np.column_stack(X)


SIGNS = np.array([x[4] for x in SERIES[1:] + MACRO])


def _fit(Z, y, n):
    """脊迴歸；方向不對的係數設為 0 後重估，直到全部符合（簡單的 active set）。"""
    free = np.ones(Z.shape[1], bool)
    b = np.zeros(Z.shape[1])
    signs = SIGNS[:Z.shape[1]]
    pen = np.where(np.arange(Z.shape[1]) < len(SERIES) - 1, RIDGE, RIDGE_MACRO) * n
    for _ in range(Z.shape[1]):
        Zf = Z[:, free]
        bf = np.linalg.solve(Zf.T @ Zf + np.diag(pen[free]), Zf.T @ y)
        b = np.zeros(Z.shape[1]); b[free] = bf
        bad = free & (signs * b < 0)
        if not bad.any():
            break
        free &= ~bad
    return b


def compute(con):
    """回傳 {d, fair, sd, beta(最新), names, latest, contrib}；fair、sd 為指數點位。"""
    S = _load(con)
    if S is None:
        return None
    D, Y, X = S
    key = (int(D[-1]), float(np.nansum(X[-1])), float(np.nan_to_num(Y[-1])))
    if key in _CACHE:
        return _CACHE[key]
    ok = ~np.isnan(X).any(1)
    fair = np.full(len(D), np.nan); sd = np.full(len(D), np.nan)
    beta = None
    for t in range(len(D)):
        if not ok[t]:
            continue
        if beta is None or t % STEP == 0:
            idx = np.arange(max(0, t - WINDOW), t)
            idx = idx[ok[idx] & ~np.isnan(Y[idx])]
            if len(idx) >= MIN_OBS:
                Xi, Yi = X[idx], Y[idx]
                mu, s = Xi.mean(0), Xi.std(0) + 1e-9
                Z = (Xi - mu) / s
                ym = Yi.mean()
                b = _fit(Z, Yi - ym, len(idx))
                beta = (mu, s, ym, b, float((Yi - ym - Z @ b).std()))
        if beta is None:
            continue
        mu, s, ym, b, rs = beta
        fair[t] = ym + ((X[t] - mu) / s) @ b
        sd[t] = rs
    names = [x[1] for x in SERIES[1:]]
    nm = len(names)          # 第 nm 欄起是台灣景氣，合成一項
    S_kr = db.get_price(con, KEY + "^KS11")["d"]
    last = int(np.where(~np.isnan(fair))[0][-1])
    mu, s, ym, b, rs = beta

    def contrib(n):
        """近 n 個交易日合理價的變化，拆成各項的貢獻（用最新係數，指數點位）。"""
        j = max(0, last - n)
        while j < last and np.isnan(fair[j]):
            j += 1
        parts = (X[last] - X[j]) / s * b          # 對數點
        base = np.exp(fair[j])
        ps = list(zip(names, parts[:nm])) + ([(MACRO_NAME, parts[nm:].sum())] if len(parts) > nm else [])
        items = sorted(((k, round(float(base * (np.exp(v) - 1)))) for k, v in ps), key=lambda x: x[1])
        act = None if np.isnan(Y[last]) or np.isnan(Y[j]) else round(float(np.exp(Y[last]) - np.exp(Y[j])))
        return {"from": int(D[j]), "fair_chg": round(float(np.exp(fair[last]) - np.exp(fair[j]))), "actual_chg": act,
                "items": items}

    yl = next((k for k in range(last, -1, -1) if not np.isnan(Y[k])), None)
    gap = None if yl is None or np.isnan(fair[yl]) else float(Y[yl] - fair[yl])
    out = {
        "d": [int(x) for x in D[~np.isnan(fair)]],
        "fair": [round(float(np.exp(x)), 1) for x in fair[~np.isnan(fair)]],
        "lo": [round(float(np.exp(f - v)), 1) for f, v in zip(fair[~np.isnan(fair)], sd[~np.isnan(fair)])],
        "hi": [round(float(np.exp(f + v)), 1) for f, v in zip(fair[~np.isnan(fair)], sd[~np.isnan(fair)])],
        "latest": {"d": int(D[last]), "fair": round(float(np.exp(fair[last])), 1),
                   # 韓日當天還沒收盤（用前一天的值）→ 暫定
                   "provisional": bool(S_kr and S_kr[-1] < D[last]),
                   "close_d": None if yl is None else int(D[yl]),
                   "close": None if yl is None else round(float(np.exp(Y[yl])), 2),
                   "gap": None if gap is None else round(float(np.exp(gap) - 1), 4),   # 實際相對合理價（%）
                   "z": None if gap is None else round(gap / rs, 2)},
        "contrib": {"d5": contrib(5), "d20": contrib(20), "d60": contrib(60)},
        # 最新係數：頁面用盤中即時的國際行情（/api/live 的 AI）自己算今天的合理價，
        # fair = exp(ym + Σ ((取對數?ln x:x) − mu) / s × b)，±1 標準差 = exp(fair ± rs)。台灣景氣盤中不會變，直接併進 ym
        "model": {"syms": [x[0] for x in SERIES[1:]], "lg": [bool(x[2]) for x in SERIES[1:]],
                  "lag": [bool(x[3]) for x in SERIES[1:]], "mu": [float(v) for v in mu[:nm]], "s": [float(v) for v in s[:nm]],
                  "b": [float(v) for v in b[:nm]], "ym": float(ym + ((X[last, nm:] - mu[nm:]) / s[nm:]) @ b[nm:]), "rs": float(rs)},
    }
    _CACHE.clear()
    _CACHE[key] = out
    return out


def summary(con):
    r = compute(con)
    if not r:
        return "尚無國際行情資料，先執行 update"
    L = r["latest"]
    lines = [f"AI 合理價（{L['d']}{'，暫定：韓日用前一天收盤' if L.get('provisional') else ''}）：{L['fair']:,.0f}"]
    if L["close"] is not None:
        side = "低於" if L["gap"] < 0 else "高於"
        lines.append(f"加權指數（{L['close_d']}）{L['close']:,.0f}，{side}合理價 {abs(L['gap']) * 100:.1f}%（{L['z']:+.1f} 個標準差）")
    for k, lab in (("d5", "近 5 日"), ("d20", "近 20 日"), ("d60", "近 60 日")):
        c = r["contrib"][k]
        act = "" if c["actual_chg"] is None else f"，實際 {c['actual_chg']:+,}"
        top = "、".join(f"{n} {v:+,}" for n, v in c["items"] if abs(v) >= 50) or "各項變化都不大"
        lines.append(f"{lab}合理價 {c['fair_chg']:+,} 點{act}：{top}")
    lines.append("（2018 年後有預測力，更早期無效）")
    return "\n".join(lines)
