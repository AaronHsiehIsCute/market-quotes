"""個股籌碼：三大法人買賣超、融資融券（個股頁用）。單位一律換成「張」（1 張 = 1,000 股）。"""
import os
import threading

from . import db

# 全市場「哪些日子有法人／融資資料」要掃整張表（各約 240 萬筆，資料庫在雲端硬碟上要 30 秒），
# 個股頁、法人排行每次都要用 → 存在記憶體，資料庫檔案有更新才重算；伺服器啟動時先在背景算好（warm）
_DATES = {}
_DATES_LOCK = threading.Lock()


def market_dates(con, since=20210101):
    key = (os.path.getmtime(db.DB_PATH), since)
    with _DATES_LOCK:
        if _DATES.get("key") != key:
            have = {r[0] for r in con.execute("SELECT DISTINCT date FROM chips WHERE date >= ?", (since,))}
            have_dl = {r[0] for r in con.execute(
                "SELECT DISTINCT date FROM chips WHERE date >= ? AND dealer_net IS NOT NULL", (since,))}
            have_m = {r[0] for r in con.execute("SELECT DISTINCT date FROM margin WHERE date >= ?", (since,))}
            _DATES.clear()
            _DATES.update(key=key, v=(have, have_dl, have_m))
        return _DATES["v"]


def warm(interval=60):
    """背景執行緒：資料庫有更新就先把交易日清單算好，使用者開個股頁時不用等。"""
    def loop():
        import time
        while True:
            try:
                con = db.connect()
                market_dates(con)
                rotation(con)
                for n in (1, 5, 20):      # 法人排行頁的三個期間（有自己的快取，最新法人日變了才重算）
                    ranking(con, n)
                con.close()
            except Exception as e:  # noqa: BLE001
                print("warm chips dates failed", repr(e), flush=True)
            time.sleep(interval)
    threading.Thread(target=loop, daemon=True).start()


def _streak(vals):
    """從最新一天往回數，連續買超（正）或賣超（負）的天數；最新一天為 0 或沒資料時回傳 0。"""
    n, sign = 0, 0
    for v in reversed(vals):
        if v is None:
            break
        s = (v > 0) - (v < 0)
        if s == 0 or (sign and s != sign):
            break
        sign, n = s, n + 1
    return n * sign


def stock_chips(con, code, since=20210101):
    price = db.get_price(con, code)
    close = dict(zip(price["d"], price["c"]))
    # 依交易日排列；全市場都沒有法人資料的日子記為空（例如尚未回補），
    # 該股當天沒有法人進出記為 0
    have, have_dl, have_m = market_dates(con, since)
    # 成交量 0、全市場也沒有法人資料的日子是休市日（Yahoo 偶爾有假 K 棒，如 2026/10/23），不列入
    days = [d for d, v in zip(price["d"], price["v"]) if d >= since and (v or d in have)]
    if not days or not have:
        return None
    days = days[next(i for i, d in enumerate(days) if d in have):]
    rows = {d: (f, t, dl) for d, f, t, dl in con.execute(
        "SELECT date, foreign_net, trust_net, dealer_net FROM chips WHERE code=? AND date >= ?", (code, since))}
    mg = {d: (fb, fl, sb) for d, fb, fl, sb in con.execute(
        "SELECT date, fin_bal, fin_limit, short_bal FROM margin WHERE code=? AND date >= ?", (code, since))}

    def lots(x):
        return None if x is None else round(x / 1000)

    f, t, dl, tot = [], [], [], []
    for d in days:
        if d not in have:
            f.append(None); t.append(None); dl.append(None); tot.append(None)
            continue
        a, b, c = rows.get(d, (0, 0, 0 if d in have_dl else None))
        a, b = lots(a or 0), lots(b or 0)
        c = lots(c) if d in have_dl else None
        f.append(a); t.append(b); dl.append(c)
        tot.append(a + b + (c or 0))
    fin, short, util = [], [], []
    for d in days:
        if d not in have_m:
            fin.append(None); short.append(None); util.append(None)
            continue
        fb, fl, sb = mg.get(d, (0, 0, 0))
        fin.append(fb); short.append(sb)
        util.append(round(fb / fl, 4) if fb is not None and fl else None)

    def summary(arr):
        # 用「最近 n 個交易日」：缺一兩天（證交所當天沒資料）就略過照算；缺太多（尚未回補）不給數字
        def s(n):
            w = arr[-n:]
            miss = sum(v is None for v in w)
            return None if not w or miss > max(1, n // 20) else sum(v for v in w if v is not None)
        last = next((v for v in reversed(arr[-3:]) if v is not None), None)
        return {"today": last, "d5": s(5), "d20": s(20), "d60": s(60), "streak": _streak([v for v in arr[-60:] if v is not None])}

    return {
        "code": code, "dates": days, "close": [close[d] for d in days],
        "foreign": f, "trust": t, "dealer": dl, "total": tot,
        "fin_bal": fin, "short_bal": short, "fin_util": util,
        "summary": {"foreign": summary(f), "trust": summary(t), "dealer": summary(dl), "total": summary(tot)},
        # 自營商連續有資料的起始日（回補從舊往新進行，中途會有缺口）
        "dealer_from": next((days[i + 1] for i in range(len(days) - 1, -1, -1) if dl[i] is None), days[0])
                       if dl and dl[-1] is not None else None,
        "has_margin": bool(have_m),
    }


_RANK_CACHE = {}


def ranking(con, days=1):
    """全市場法人買賣超排行：最近 days 個法人資料日的外資／投信／自營商／合計（張）、占同期成交量、
    連續買賣超天數、期間漲跌，並附上成長估值篩選的狀態。"""
    from . import cheap
    ds = sorted(market_dates(con)[0], reverse=True)[:30]
    if not ds:
        return None
    key = (ds[0], days)
    if key in _RANK_CACHE:
        return _RANK_CACHE[key]
    win = ds[:days]
    hist = {}
    for code, d, f, t, dl in con.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net FROM chips WHERE date >= ? ORDER BY date",
            (ds[-1],)):
        hist.setdefault(code, {})[d] = (f or 0, t or 0, dl)
    info = {r["code"]: r for r in cheap.get(con)["rows"]}
    hotset = set((rotation(con) or {}).get("hot", []))       # 「續買機率高」（見 rotation 的說明）
    names = dict(con.execute("SELECT code, name || '|' || industry FROM stocks"))
    out = []
    for code, h in hist.items():
        if not any(d in h for d in win) or code not in names:
            continue
        f = sum(h.get(d, (0, 0, 0))[0] for d in win) / 1000
        t = sum(h.get(d, (0, 0, 0))[1] for d in win) / 1000
        dls = [h.get(d, (0, 0, 0))[2] for d in win]
        dl = None if any(x is None for x in dls) else sum(dls) / 1000

        def streak(i):
            vals = [h[d][i] if d in h else 0 for d in reversed(ds) if not (i == 2 and d in h and h[d][2] is None)]
            return _streak(vals)

        p = db.get_price(con, code) if code in info else None
        r = info.get(code, {})
        vol = chg = None
        if p and p["d"]:
            idx = {d: i for i, d in enumerate(p["d"])}
            vv = [p["v"][idx[d]] for d in win if d in idx]
            vol = sum(vv) / 1000 if vv else None
            last = idx.get(win[0])
            first = idx.get(win[-1])
            if last is not None and first is not None and first > 0:
                chg = p["c"][last] / p["c"][first - 1] - 1
        name, ind = names[code].split("|", 1)
        tot = f + t + (dl or 0)
        out.append({"code": code, "name": name, "industry": ind, "price": r.get("price"),
                    "chg": None if chg is None else round(chg, 4),
                    "foreign": round(f), "trust": round(t), "dealer": None if dl is None else round(dl), "total": round(tot),
                    "pct": None if not vol else round(tot / vol, 4),
                    "s_foreign": streak(0), "s_trust": streak(1), "s_dealer": streak(2),
                    "status": r.get("status"), "rank": r.get("rank"), "mrank": r.get("mrank"), "tier": r.get("tier"),
                    "value20": r.get("value20"), "hot": code in hotset})
    res = {"dates": win, "days": days, "rows": out}
    for k in [k for k in _RANK_CACHE if k[0] != key[0]]:     # 只清掉舊資料日的，1／5／20 日同時保留
        del _RANK_CACHE[k]
    _RANK_CACHE[key] = res
    return res


# ---- 法人輪動（四象限）----
# x＝近 20 日買賣超 ÷ 同期成交量，y＝近 5 日 − 近 20 日（加速）。產業用成交值加權（買賣超×收盤 ÷ 成交值）。
# 回測（2021–23／2024–26，成交值前 600 檔、每 5 日取樣）：買賣超有持續性（投信 > 外資，產業層級最強）；
# 「續買機率高」＝外資＋投信的 x 在前 600 檔中高於中位數 1 個標準差、y 高於中位數、且投信 20 日買超：
# 之後 20 日仍買超的比例約 7 成（全體約 5 成），兩段一致；但之後股價沒有穩定超額（不代表會漲）。
# 「賣超轉買」（左上象限）兩段結果相反，不當訊號。
_ROT_CACHE = {}
TRAIL = 20


def rotation(con):
    from . import cheap, watch
    import numpy as np
    ds = sorted(market_dates(con)[0])
    if len(ds) < 20 + TRAIL:
        return None
    key = ds[-1]
    if _ROT_CACHE.get("key") == key:
        return _ROT_CACHE["v"]
    win = ds[-(20 + TRAIL + 4):]                  # 軌跡每一天都要往回 20 日
    di = {d: i for i, d in enumerate(win)}
    n = len(win)
    names = {c: (nm, ind) for c, nm, ind in con.execute("SELECT code, name, industry FROM stocks")}
    codes = list(names)
    ci = {c: k for k, c in enumerate(codes)}
    Fo = np.zeros((len(codes), n)); Tr = np.zeros((len(codes), n))
    for c, d, f, t in con.execute("SELECT code, date, foreign_net, trust_net FROM chips WHERE date >= ?", (win[0],)):
        k = ci.get(c); j = di.get(d)
        if k is not None and j is not None:
            Fo[k, j] = f or 0; Tr[k, j] = t or 0
    V = np.zeros((len(codes), n)); C = np.full((len(codes), n), np.nan)
    for c in codes:
        p = db.get_price(con, c)
        k = ci[c]
        for d, cc, vv in zip(p["d"][-80:], p["c"][-80:], p["v"][-80:]):
            j = di.get(d)
            if j is not None:
                C[k, j] = cc; V[k, j] = vv
    # 同期 20 日股價漲跌（提示卡用；用原始收盤，缺值就留空）
    with np.errstate(all="ignore"):
        C0 = np.where(C > 0, C, np.nan)
        P20 = C0[:, -TRAIL:] / C0[:, -TRAIL - 20:-20] - 1
    C = np.where(np.isnan(C), np.nanmean(np.where(C > 0, C, np.nan), 1, keepdims=True), C)
    C = np.nan_to_num(C)
    pct = lambda a: [None if a is None or np.isnan(v) else round(float(v) * 100, 1) for v in a]

    def rs(X, w):
        cs = np.cumsum(X, 1)
        out = np.full_like(X, np.nan); out[:, w - 1:] = cs[:, w - 1:] - np.c_[np.zeros(len(X)), cs[:, :-w]]
        return out

    def xy(X, VV):
        with np.errstate(all="ignore"):
            x = rs(X, 20) / rs(VV, 20); y = rs(X, 5) / rs(VV, 5) - x
        return x[:, -TRAIL:], y[:, -TRAIL:]

    modes = {"total": Fo + Tr, "trust": Tr, "foreign": Fo}
    val20 = (V[:, -20:] * C[:, -20:]).sum(1) / 20 / 1e8          # 近 20 日日均成交值（億元）
    # 個股
    XY = {m: xy(X, V) for m, X in modes.items()}
    x, y = XY["total"]; xt = XY["trust"][0]
    liq = np.argsort(-val20)[:600]
    lx, ly = x[liq, -1], y[liq, -1]
    ok = ~np.isnan(lx) & ~np.isnan(ly)
    zx = (x[:, -1] - np.median(lx[ok])) / np.std(lx[ok]); zy = (y[:, -1] - np.median(ly[ok])) / np.std(ly[ok])
    inliq = np.zeros(len(codes), bool); inliq[liq] = True
    hot = inliq & (zx > 1) & (zy > 0) & (xt[:, -1] > 0)
    info = {r["code"]: r for r in cheap.get(con)["rows"]}
    wl = {w["code"] for w in watch.load()}
    keep = set(np.argsort(-val20)[:150]) | set(np.where(hot)[0]) | \
        {ci[c] for c in info if c in ci and (info[c].get("status") == "pass" or info[c].get("mrank"))} | {ci[c] for c in wl if c in ci}

    def tr(k, m):
        a, b = XY[m]
        return [[None if np.isnan(a[k, j]) else round(float(a[k, j]) * 100, 2),
                 None if np.isnan(b[k, j]) else round(float(b[k, j]) * 100, 2)] for j in range(TRAIL)]

    stocks = []
    for k in sorted(keep, key=lambda k: -val20[k]):
        if np.isnan(x[k, -1]) or val20[k] <= 0:
            continue
        c = codes[k]; r = info.get(c, {})
        stocks.append({"code": c, "name": names[c][0], "industry": names[c][1], "val": round(float(val20[k]), 1),
                       "status": r.get("status"), "rank": r.get("rank"), "mrank": r.get("mrank"),
                       "watch": c in wl, "hot": bool(hot[k]), "t": {m: tr(k, m) for m in modes}, "p": pct(P20[k])})
    # 產業（成交值加權）
    groups = {}
    for k, c in enumerate(codes):
        if names[c][1]:
            groups.setdefault(names[c][1], []).append(k)
    inds = []
    for g, ix in groups.items():
        gv = val20[ix].sum()
        if gv < 20 or len(ix) < 5:
            continue
        VV = (V[ix] * C[ix]).sum(0, keepdims=True)
        IX = {m: xy((X[ix] * C[ix]).sum(0, keepdims=True), VV) for m, X in modes.items()}
        w = np.where(np.isnan(P20[ix]), 0, val20[ix][:, None])
        with np.errstate(all="ignore"):
            gp = (np.nan_to_num(P20[ix]) * w).sum(0) / w.sum(0)
        inds.append({"name": g, "val": round(float(gv), 1), "n": len(ix), "p": pct(gp),
                     "t": {m: [[None if np.isnan(a) else round(float(a) * 100, 2), None if np.isnan(b) else round(float(b) * 100, 2)]
                               for a, b in zip(IX[m][0][0], IX[m][1][0])] for m in modes}})
    inds.sort(key=lambda r: -r["val"])
    mk = db.get_price(con, "^TWII") or {"d": [], "c": []}
    mc = dict(zip(mk["d"], mk["c"]))
    mkt = [(mc.get(d), mc.get(win[i - 20])) for i, d in enumerate(win) if i >= len(win) - TRAIL]
    res = {"dates": win[-TRAIL:], "stocks": stocks, "industries": inds,
           "mkt": [round((a / b - 1) * 100, 1) if a and b else None for a, b in mkt],
           "hot": [codes[k] for k in np.where(hot)[0]]}
    _ROT_CACHE.clear()
    _ROT_CACHE.update(key=key, v=res)
    return res
