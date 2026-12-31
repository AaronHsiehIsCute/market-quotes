"""法人動向預報：猜外資／投信「未來 5 個交易日」會買還是賣（法人動向頁的虛線箭頭與名單）。

- 名單（分類）：成交值前 600 檔裡，近 20 日買超的個股 → 續買機率、轉為賣超的機率（分開猜：投信常常是「停手」而不是賣）；
  三種模型平均（pe/flowmodel.py），特徵是各期間買賣超力道、連續天數、同產業資金、股價、融資的名次＋大盤狀態。
  模型存 data/flowcast_model.npz，滿 RETRAIN 個交易日才重訓（逐年考試是一年只訓一次，所以不會變差）。
- 箭頭（迴歸）：先猜未來 5 日買賣超占成交量，再推四象限上 5 日後的位置
  （20 日視窗裡最舊的 5 天會掉出去，這部分是已知的，所以位置比買賣超本身好猜）。
- 每週最後一個交易日的名單記下來，5 個交易日後對答案（data/flowcast_log.json）；第一次會用「當時已有的資料」回推前幾週。
- 猜的是法人動作，不是股價：2023–2026 測試，猜中的股票之後沒有穩定超額報酬，所以不進選股規則。
收盤更新（prices／update）算好存 data/flowcast.json，網頁與匯出只讀檔。只用 numpy。
"""
import json
import os
from datetime import date

from . import db, flowmodel

PATH = db.DATA_DIR / "flowcast.json"
LOG = db.DATA_DIR / "flowcast_log.json"
MODEL = db.DATA_DIR / "flowcast_model.npz"
VER = 2                  # 特徵或模型改了就 +1（舊模型檔作廢重訓）
RETRAIN = 20
NSTATE = 7
H = 5                    # 往前猜幾個交易日
TOPN = 10                # 名單長度（對答案也用這個數）
BACKFILL = 12            # 第一次回推幾週
MODES = ("total", "trust", "foreign")
# 箭頭：迴歸會把猜的力道往中間縮（只有實際波動的四成），買超中的產業 87% 被畫到橫軸以下，實際只有 64%（2023–2026）。
# 改用較多特徵，再把力道放大到「猜中象限的比例不比原本差」為止：產業 87%→75%、個股 82%→76%（實際 66%）。純投信本來就沒有偏，不改。
STRETCH = {"ind": 1.2, "stk": 1.4}
UNBIASED = ("total", "foreign")


class Data:
    """法人、成交量、收盤的「日期 × 個股」矩陣與累計和。"""

    def __init__(self, con):
        import numpy as np
        self.dates = [r[0] for r in con.execute("SELECT DISTINCT date FROM chips WHERE date >= 20210101 ORDER BY date")]
        di = {d: i for i, d in enumerate(self.dates)}
        st = [(c, nm, ind) for c, nm, ind in con.execute("SELECT code, name, industry FROM stocks ORDER BY code")
              if len(c) == 4 and c.isdigit()]
        self.codes = [s[0] for s in st]
        self.names = [s[1] for s in st]
        self.inds = np.array([s[2] or "" for s in st])
        ci = {c: i for i, c in enumerate(self.codes)}
        n, m = len(self.dates), len(self.codes)
        F, T, V, C = (np.zeros((n, m)) for _ in range(4))
        M = np.full((n, m), np.nan)
        for c, d, f, t in con.execute("SELECT code, date, foreign_net, trust_net FROM chips WHERE date >= 20210101"):
            j = ci.get(c)
            if j is not None:
                F[di[d], j] = f or 0
                T[di[d], j] = t or 0
        for c, d, b in con.execute("SELECT code, date, fin_bal FROM margin WHERE date >= 20210101"):
            j, i = ci.get(c), di.get(d)
            if j is not None and i is not None and b is not None:
                M[i, j] = b
        for c, j in ci.items():
            p = db.get_price(con, c)
            for d, cc, v in zip(p["d"], p["c"], p["v"]):
                i = di.get(d)
                if i is not None and cc:
                    C[i, j] = cc
                    V[i, j] = v or 0
        for i in range(1, n):                        # 停牌、缺價：沿用前一天收盤（成交量是 0）
            C[i] = np.where(C[i] > 0, C[i], C[i - 1])
        for i in range(1, n):                        # 融資當天還沒公布（晚上才有）：沿用前一天
            M[i] = np.where(np.isfinite(M[i]), M[i], M[i - 1])
        with np.errstate(all="ignore"):
            R = np.log(C[1:] / C[:-1])
        R = np.vstack([np.zeros((1, m)), np.where(np.isfinite(R) & (np.abs(R) < .106), R, 0)])   # 超過漲跌幅＝分割、除權息
        self.n, self.C, self.M = n, C, M
        self.net = {"total": F + T, "trust": T, "foreign": F}
        cs = self._cs
        self.cN = {k: cs(x) for k, x in self.net.items()}
        self.cP = {k: cs((x > 0) * 1.0) for k, x in self.net.items()}
        self.cV, self.cR, self.cA = cs(V), cs(R), cs(V * C)
        # 產業：買賣超與成交值都換成金額再加總（和四象限同一個算法）
        self.groups = [g for g in sorted(set(self.inds)) if g and (self.inds == g).sum() >= 5]
        G = np.array([(self.inds == g) * 1.0 for g in self.groups]).T
        self.gN = {k: cs((x * C) @ G) for k, x in self.net.items()}
        self.gV = cs((V * C) @ G)
        self.gR = cs((R * V * C) @ G / np.maximum((V * C) @ G, 1))
        gi = {g: i for i, g in enumerate(self.groups)}
        self.gix = np.array([gi.get(x, -1) for x in self.inds])
        self.cAb = {k: cs(np.abs(x)) for k, x in self.net.items()}
        self.run = {}                                # 連續買超（正）／賣超（負）天數
        for k, x in self.net.items():
            r = np.zeros_like(x)
            for i in range(1, n):
                sg = np.sign(x[i])
                r[i] = np.where(sg == np.sign(r[i - 1]), r[i - 1] + sg, sg)
            self.run[k] = r
        self.hi = np.array([C[max(0, t - 119):t + 1].max(0) for t in range(n)])

    @staticmethod
    def _cs(x):
        import numpy as np
        return np.vstack([np.zeros((1, x.shape[1])), np.cumsum(x, 0)])


def _back(c, t, k):
    return c[t + 1] - c[t + 1 - k]


def _fwd(c, t, k=H):
    return c[t + 1 + k] - c[t + 1]


def _rank(x):
    import numpy as np
    x = np.where(np.isfinite(x), x, np.nanmedian(x) if np.isfinite(x).any() else 0)
    return (np.argsort(np.argsort(x, kind="stable"), kind="stable") + .5) / len(x) - .5


def _universe(D, t):
    import numpy as np
    return np.argsort(-_back(D.cA, t, 20), kind="stable")[:600]


def _xcls(D, t, u):
    """名單用的特徵：最後 NSTATE 欄是大盤狀態（當天每檔都一樣），其餘是當天 600 檔裡的名次。"""
    import numpy as np
    v = {k: np.maximum(_back(D.cV, t, k)[u], 1) for k in (5, 10, 20, 40, 60)}
    f = []
    for m in ("foreign", "trust"):
        c = D.cN[m]
        f += [_back(c, t, 1)[u] / v[20], _back(c, t, 5)[u] / v[5], _back(c, t, 20)[u] / v[20], _back(c, t, 60)[u] / v[60],
              _back(D.cP[m], t, 5)[u], _back(D.cP[m], t, 20)[u]]
    f += [_back(D.cR, t, 5)[u], _back(D.cR, t, 20)[u], _back(D.cR, t, 60)[u], v[5] / v[20], _back(D.cA, t, 20)[u],
          (D.M[t] - D.M[t - 20])[u] / v[20]]
    q = D.gix[u]
    for m in ("foreign", "trust"):
        c, ab = D.cN[m], D.cAb[m]
        f += [_back(c, t, 2)[u] / v[20], _back(c, t, 10)[u] / v[10], _back(c, t, 40)[u] / v[40], D.run[m][t][u],
              _back(c, t, 20)[u] / np.maximum(_back(ab, t, 20)[u], 1), _back(c, t, 60)[u] / np.maximum(_back(ab, t, 60)[u], 1),
              _back(ab, t, 20)[u] / v[20], _back(c, t - 5, 5)[u] / v[20],
              D.net[m][t][u] / v[20] - _back(c, t, 5)[u] / 5 / v[20]]
        for k in (5, 20):                            # 同產業的資金方向
            g = _back(D.gN[m], t, k) / np.maximum(_back(D.gV, t, k), 1)
            f.append(np.where(q >= 0, g[q], 0))
    f += [_back(D.cR, t, 1)[u], _back(D.cR, t, 10)[u], (D.C[t] / np.maximum(D.hi[t], 1e-9))[u],
          (D.M[t] - D.M[t - 5])[u] / v[20], D.M[t][u] / v[20]]
    X = np.array([_rank(x) for x in f]).T
    gv = _back(D.gV, t, 5)
    flow = [_back(D.gN[m], t, k).sum() / max(_back(D.gV, t, k).sum(), 1) * 10 for m in ("foreign", "trust") for k in (5, 20)]
    mm, dd = D.dates[t] // 100 % 100, D.dates[t] % 100
    Z = flow + [float(np.clip((_back(D.gR, t, 5) * gv).sum() / max(gv.sum(), 1) * 5, -.5, .5)),
                float(mm % 3 == 0 and dd >= 15), float(mm % 3 == 1 and dd <= 10)]           # 季底作帳、季初
    return np.c_[X, np.tile(Z, (len(u), 1))].astype("f4")


def _xreg(cN, cV, cR, t, mode):
    """箭頭用的特徵（原始比率，產業、個股共用）。"""
    import numpy as np
    r = lambda c, k: np.clip(_back(c, t, k) / np.maximum(_back(cV, t, k), 1), -.6, .6)
    other = "trust" if mode != "trust" else "foreign"
    X = [r(cN[mode], k) for k in (1, 5, 10, 20, 60)] + [r(cN[other], k) for k in (5, 20)] + \
        [np.clip(_back(cR, t, k), -.5, .5) for k in (5, 20)]
    return np.array([np.ones(len(X[0]))] + X).T


def _ridge(X, y):
    import numpy as np
    s = np.maximum(X.std(0), 1e-9)
    s[0] = 1
    Z = X / s
    P = len(X) * 1e-3 * np.eye(X.shape[1])
    P[0, 0] = 0
    return np.linalg.solve(Z.T @ Z + P, Z.T @ y) / s


def _xind(D, t, mode):
    """產業箭頭的特徵：_xreg＋全市場資金方向＋買超中、賣超中分開的斜率。"""
    import numpy as np
    X = _xreg(D.gN, D.gV, D.gR, t, mode)[:, 1:]
    mk = [_back(D.gN[mode], t, k).sum() / max(_back(D.gV, t, k).sum(), 1) for k in (5, 20)]
    r = (_back(D.gN[mode], t, 20) > 0)[:, None] * 1.0
    return np.c_[X, np.tile(mk, (len(X), 1)), r, X[:, :4] * r]


def _ridge_z(X, y):
    """特徵尺度差很多時用：全部標準化，第一個數是截距。"""
    import numpy as np
    s, mu = np.maximum(X.std(0), 1e-9), X.mean(0)
    Z = (X - mu) / s
    w = np.linalg.solve(Z.T @ Z + len(X) * 1e-3 * np.eye(X.shape[1]), Z.T @ (y - y.mean())) / s
    return np.r_[y.mean() - mu @ w, w]


def _pos(cN, cV, t, g):
    """由「未來 5 日買賣超占成交量」g 推 5 日後在四象限的位置（未來成交量用近 20 日平均）。"""
    import numpy as np
    keep = _back(cN, t, 20 - H)
    v = _back(cV, t, 20 - H)
    v5 = _back(cV, t, 20) * H / 20
    x = (keep + g * v5) / np.maximum(v + v5, 1)
    return x, g - x


def fit(D, t, since=64):
    """只用 t 當天（含）以前就知道答案的樣本訓練：樣本日 s 的 s+5 不超過 t。"""
    import numpy as np
    dense = set(range(t - H, since, -2))
    weekly = set(range(t - H, since, -H))            # 決策樹、箭頭用每 5 日一次的樣本
    ts = sorted(dense | weekly)
    us = {s: _universe(D, s) for s in ts}
    xs = {s: _xcls(D, s, us[s]) for s in ts}
    out = {}
    for m in MODES:
        X, Y, wk, dn = [], [], [], []
        for s in ts:
            u = us[s]
            k = _back(D.cN[m], s, 20)[u] > 0            # 只學「近 20 日買超」的，之後續買還是收手
            f = _fwd(D.cN[m], s)[u][k]
            X.append(xs[s][k])
            Y.append(np.c_[f > 0, f < 0])
            wk.append(np.full(k.sum(), s in weekly))
            dn.append(np.full(k.sum(), s in dense))
        M = flowmodel.train(np.vstack(X), np.vstack(Y), NSTATE, np.concatenate(dn), np.concatenate(wk))
        out.update({f"{m}/{k}": v for k, v in M.items()})
        for tag, cN, cV, cR in (("stk", D.cN, D.cV, D.cR), ("ind", D.gN, D.gV, D.gR)):
            X, y = [], []
            for s in sorted(weekly):
                q = us[s] if tag == "stk" else slice(None)
                X.append(_xreg(cN, cV, cR, s, m)[q])
                y.append(np.clip(_fwd(cN[m], s) / np.maximum(_fwd(cV, s), 1), -.6, .6)[q])
            y = np.concatenate(y)
            out[f"{m}/{tag}"] = _ridge(np.vstack(X), y)
            if m in UNBIASED:
                X2 = [np.c_[x[:, 1:], xs[s]] for x, s in zip(X, sorted(weekly))] if tag == "stk" else [_xind(D, s, m) for s in sorted(weekly)]
                out[f"{m}/{tag}+"] = _ridge_z(np.vstack(X2), y)
    return out


def predict(D, W, t):
    """{mode: {u, held（近 20 日買超）, p（續買機率）, s（轉賣機率）, stk:(x,y), ind:(x,y)}}"""
    import numpy as np
    u = _universe(D, t)
    X = _xcls(D, t, u)
    out = {}
    for m in MODES:
        w = {k[len(m) + 1:]: v for k, v in W.items() if k.startswith(m + "/")}
        q = flowmodel.predict(w, X)
        R = _xreg(D.cN, D.cV, D.cR, t, m)
        gs, gi = R @ w["stk"], _xreg(D.gN, D.gV, D.gR, t, m) @ w["ind"]
        if m in UNBIASED:                            # 成交值前 600 檔以外的個股沒有名次特徵，沿用原本的
            gs[u] = STRETCH["stk"] * (w["stk+"][0] + np.c_[R[u, 1:], X] @ w["stk+"][1:])
            gi = STRETCH["ind"] * (w["ind+"][0] + _xind(D, t, m) @ w["ind+"][1:])
        out[m] = {"u": u, "held": _back(D.cN[m], t, 20)[u] > 0, "p": q[:, 0], "s": q[:, 1],
                  "stk": _pos(D.cN[m], D.cV, t, gs), "ind": _pos(D.gN[m], D.gV, t, gi)}
    return out


def lists(P):
    """續買名單、收手名單（在 600 檔裡的位置）：近 20 日買超的個股中，續買機率、轉賣機率最高的各 TOPN 檔。"""
    import numpy as np
    k = np.where(P["held"])[0]
    n = min(TOPN, len(k) // 2)
    return tuple(k[np.argsort(-P[q][k], kind="stable")][:n] for q in ("p", "s"))


def _score(D, t, rec):
    """5 個交易日後對答案；hit 逐檔記 1／0，base＝近 20 日買超的個股裡 [續買, 轉賣] 的比例（隨便挑的命中率）。"""
    ci = {c: i for i, c in enumerate(D.codes)}
    gi = {g: i for i, g in enumerate(D.groups)}
    u = _universe(D, t)
    for m in MODES:
        r = rec["m"][m]
        f = _fwd(D.cN[m], t)
        held = u[_back(D.cN[m], t, 20)[u] > 0]
        r["base"] = [round(float((f[held] > 0).mean()), 3), round(float((f[held] < 0).mean()), 3)]
        r["buy_hit"] = [int(c in ci and f[ci[c]] > 0) for c in r["buy"]]
        r["stop_hit"] = [int(c in ci and f[ci[c]] < 0) for c in r["stop"]]
        a = _back(D.gN[m], t, 20) / abs(_back(D.gV, t, 20)).clip(1)
        b = _back(D.gN[m], t + H, 20) / abs(_back(D.gV, t + H, 20)).clip(1)
        r["ind_hit"] = [int(sum((b[gi[g]] > a[gi[g]]) == bool(s) for g, s in r["ind"] if g in gi)), len(r["ind"])]
        # 對照：不用模型，只假設接下來 5 日和近 20 日平均一樣（最舊的 5 天掉出視窗，方向就已經猜得到七成）
        r["ind_base"] = round(float(((_pos(D.gN[m], D.gV, t, a)[0] > a) == (b > a)).mean()), 3)
    rec["scored"] = D.dates[t + H]


def _record(D, P, t, live):
    m = {}
    for k in MODES:
        a, b = lists(P[k])
        u = P[k]["u"]
        now = _back(D.gN[k], t, 20) / abs(_back(D.gV, t, 20)).clip(1)
        m[k] = {"buy": [D.codes[u[i]] for i in a], "stop": [D.codes[u[i]] for i in b],
                "ind": [[g, int(P[k]["ind"][0][i] > now[i])] for i, g in enumerate(D.groups)]}
    return {"d": D.dates[t], "live": live, "m": m}


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _week(d):
    return date(d // 10000, d // 100 % 100, d % 100).isocalendar()[:2]


def _model(D, t, log):
    """目前的模型；沒有、版本不對、或已滿 RETRAIN 個交易日就重訓（約 1–2 分鐘）。"""
    import numpy as np
    try:
        with np.load(MODEL, allow_pickle=False) as z:
            W = {k: z[k] for k in z.files}
        ver, d = (int(x) for x in W.pop("meta"))
        if ver == VER and d in D.dates and D.dates.index(d) <= t < D.dates.index(d) + RETRAIN:
            return W
    except (OSError, ValueError, KeyError):
        pass
    log("  法人動向預報：重新訓練模型")
    W = fit(D, t)
    tmp = MODEL.with_name("flowcast_model.tmp")
    with open(tmp, "wb") as f:
        np.savez_compressed(f, meta=np.array([VER, D.dates[t]]), **W)
    os.replace(tmp, MODEL)
    return W


def update(con, log=print):
    """收盤更新時呼叫：法人資料有新的一天才重算。"""
    import numpy as np
    last = con.execute("SELECT MAX(date) FROM chips").fetchone()[0]
    rows = con.execute("SELECT COUNT(*) FROM chips WHERE date = ?", (last,)).fetchone()[0] if last else 0
    old = _load(PATH)
    if not last or (old and old["d"] == last and old.get("rows") == rows and old.get("ver") == VER):     # 筆數變了＝上市、上櫃分次進來
        return old
    D = Data(con)
    t = D.n - 1
    P = predict(D, _model(D, t, log), t)
    # ---- 每週對答案 ----
    recs = [r for r in _load(LOG) or [] if r["d"] != D.dates[t]]        # 當天重算就換成新的
    have = {r["d"] for r in recs}
    # 一週最後一個交易日：下一個交易日已經是別週；最新一天只有週五才算得準（遇連假等下週補記）
    ends = [i for i in range(D.n - 1) if _week(D.dates[i]) != _week(D.dates[i + 1])]
    d = D.dates[t]
    if date(d // 10000, d // 100 % 100, d % 100).weekday() == 4:
        ends.append(t)
    first = not recs
    old_w = None
    for i in (ends[-BACKFILL - 1:] if first else [i for i in ends if D.dates[i] > max(have) or i == t]):
        if i == t:
            q = P
        else:                      # 補記的只能用當時已有的資料訓練：全部用最早那一週訓的同一個模型
            old_w = old_w or fit(D, i)
            q = predict(D, old_w, i)
        recs.append(_record(D, q, i, not first or i + H > t))
    di = {x: i for i, x in enumerate(D.dates)}
    for r in recs:
        if "scored" not in r and r["d"] in di and di[r["d"]] + H <= t:
            _score(D, di[r["d"]], r)
    _save(LOG, recs)
    # ---- 給網頁的檔 ----
    r2 = lambda v: round(float(v) * 100, 2)
    val = _back(D.cA, t, 20)
    show = np.where(val > 0)[0]
    res = {"d": d, "rows": rows, "ver": VER, "h": H, "ind": {}, "stk": {}, "lists": {}, "weeks": []}
    for i, g in enumerate(D.groups):
        res["ind"][g] = {m: [r2(P[m]["ind"][0][i]), r2(P[m]["ind"][1][i])] for m in MODES}
    for j in show:
        res["stk"][D.codes[j]] = {m: [r2(P[m]["stk"][0][j]), r2(P[m]["stk"][1][j])] for m in MODES}
    for m in MODES:
        p, u = P[m], P[m]["u"]
        for i in np.where(p["held"])[0]:
            res["stk"][D.codes[u[i]]][m].append(round(float(p["p"][i]), 2))
        row = lambda i, q: {"code": D.codes[u[i]], "name": D.names[u[i]], "p": round(float(q), 2)}
        a, b = lists(p)
        res["lists"][m] = {"buy": [row(i, p["p"][i]) for i in a], "stop": [row(i, p["s"][i]) for i in b]}
    for r in [r for r in recs if "scored" in r][-BACKFILL:]:
        res["weeks"].append({"d": r["d"], "to": r["scored"], "live": r["live"],
                             **{m: {"buy": [sum(r["m"][m]["buy_hit"]), len(r["m"][m]["buy"])],
                                    "stop": [sum(r["m"][m]["stop_hit"]), len(r["m"][m]["stop"])],
                                    "ind": r["m"][m]["ind_hit"], "base": r["m"][m]["base"] + [r["m"][m]["ind_base"]]} for m in MODES}})
    _save(PATH, res)
    log(f"  法人動向預報：{d}，已對答案 {len(res['weeks'])} 週")
    return res


def get():
    return _load(PATH)


def evaluate(con, log=print, years=(2023, 2024, 2025, 2026)):
    """逐年考試：只用該年以前訓練、每 5 個交易日猜一次。python -m pe.flowcast [年…]（可分年同時跑）"""
    import numpy as np
    D = Data(con)
    for Y in years:
        ts = [t for t in range(60, D.n - H) if D.dates[t] // 10000 == Y][::H]
        W = fit(D, ts[0])
        S = {m: {k: [] for k in ("buy", "stop", "base", "base2", "p", "y", "ix", "ix0", "iq", "iq0", "sx", "sx0", "sq", "sq0", "ie", "ie0", "se", "se0", "ib", "ib0", "sb", "sb0")} for m in MODES}
        for t in ts:
            P = predict(D, W, t)
            for m in MODES:
                s, p = S[m], P[m]
                u, f = p["u"], _fwd(D.cN[m], t)
                a, b = lists(p)
                y = f[u] > 0
                s["buy"].append(y[a].mean()); s["stop"].append((f[u][b] < 0).mean()); s["base"].append(y[p["held"]].mean()); s["base2"].append((f[u][p["held"]] < 0).mean())
                s["p"].append(p["p"][p["held"]]); s["y"].append(y[p["held"]])
                for tag, cN, cV, q in (("i", D.gN[m], D.gV, slice(None)), ("s", D.cN[m], D.cV, u[:150])):
                    r = lambda s_, k: _back(cN, s_, k)[q] / np.maximum(_back(cV, s_, k)[q], 1)
                    x0, x1 = r(t, 20), r(t + H, 20)
                    y0, y1 = r(t, 5) - x0, r(t + H, 5) - x1
                    xp, yp = (v[q] for v in p["ind" if tag == "i" else "stk"])
                    # 對照：假設接下來 5 日和近 20 日平均一樣（只剩「舊的 5 天掉出去」這個已知部分）
                    xn, yn = (v[q] for v in _pos(cN, cV, t, _back(cN, t, 20) / np.maximum(_back(cV, t, 20), 1)))
                    s[tag + "x"].append(((xp > x0) == (x1 > x0)).mean()); s[tag + "x0"].append(((xn > x0) == (x1 > x0)).mean())
                    s[tag + "q"].append((((xp > 0) == (x1 > 0)) & ((yp > 0) == (y1 > 0))).mean())
                    s[tag + "q0"].append((((x0 > 0) == (x1 > 0)) & ((y0 > 0) == (y1 > 0))).mean())
                    e = lambda a_, b_: np.median(np.hypot((a_ - x1), (b_ - y1)))
                    s[tag + "e"].append(e(xp, yp)); s[tag + "e0"].append(e(x0, y0))
                    if (x0 > 0).any():               # 買超中的，5 日後落到橫軸以下的比例：預測、實際（檢查有沒有偏）
                        s[tag + "b"].append((yp < 0)[x0 > 0].mean()); s[tag + "b0"].append((y1 < 0)[x0 > 0].mean())
        for m in MODES:
            s = {k: (np.concatenate(v) if k in "py" else float(np.mean(v))) for k, v in S[m].items()}
            cal = " ".join(f"{s['p'][k].mean():.2f}>{s['y'][k].mean():.2f}" for k in
                           ((s["p"] >= lo) & (s["p"] < lo + .2) for lo in (.2, .4, .6, .8)) if k.sum() > 30)
            log(f"{Y} {m:7s} 續買前{TOPN} {s['buy']:.0%}（全體 {s['base']:.0%}）｜轉賣前{TOPN} {s['stop']:.0%}（全體 {s['base2']:.0%}）｜機率校準 {cal}\n"
                f"     產業箭頭：左右方向 {s['ix']:.0%}（對照 {s['ix0']:.0%}）象限 {s['iq']:.0%}（不動 {s['iq0']:.0%}）誤差 {s['ie']:.3f}（不動 {s['ie0']:.3f}）"
                f"｜個股：方向 {s['sx']:.0%}（{s['sx0']:.0%}）象限 {s['sq']:.0%}（{s['sq0']:.0%}）誤差 {s['se']:.3f}（{s['se0']:.3f}）\n"
                f"     買超中落到橫軸以下，預測／實際：產業 {s['ib']:.0%}／{s['ib0']:.0%}、個股 {s['sb']:.0%}／{s['sb0']:.0%}")


if __name__ == "__main__":
    import sys
    evaluate(db.connect(), years=[int(y) for y in sys.argv[1:]] or (2023, 2024, 2025, 2026))
