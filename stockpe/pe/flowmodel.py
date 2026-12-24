"""法人動向預報用的三種分類模型（只用 numpy），平均起來當機率：羅吉斯迴歸、小型神經網路、梯度提升決策樹。

一次猜兩件事（Y 的兩欄）：未來 5 日會不會買超、會不會賣超。
2026/12/24 比較（2023–2026 逐年考）：三種平均的 logloss 在外資、投信、合計都最低，前 10 名命中率比單用羅吉斯高 2–6 個百分點。
模型存成一個 {名稱: 陣列} 的字典（np.savez 可直接存，不用 pickle）。亂數種子固定，同樣的資料會得到同樣的結果。
"""
import numpy as np

NB = 32                  # 決策樹：每個特徵切幾格


def sig(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def _sq(X, nr):
    return np.c_[np.ones(len(X)), X, X[:, :nr] ** 2 - 1 / 12]


def _logit(X, y, lam):
    w = np.zeros(X.shape[1])
    for _ in range(6):
        p = sig(X @ w)
        s = p * (1 - p) + 1e-6
        w += np.linalg.solve((X * s[:, None]).T @ X + lam * np.eye(len(w)), X.T @ (y - p) - lam * w)
    return w


def _mlp(X, Y, seed, epochs=12, h=48, batch=512):
    rng = np.random.default_rng(seed)
    n, k = X.shape
    P = [rng.normal(0, 1.5 / np.sqrt(k), (k, h)), np.zeros(h), rng.normal(0, 1.4 / np.sqrt(h), (h, h)), np.zeros(h),
         np.zeros((h, 2)), np.zeros(2)]
    P = [p.astype("f4") for p in P]
    M, V = ([np.zeros_like(p) for p in P] for _ in range(2))
    it, total = 0, epochs * (n // batch)
    for _ in range(epochs):
        o = rng.permutation(n)
        for b in range(0, n - batch + 1, batch):
            i = o[b:b + batch]
            x = X[i]
            a1 = np.maximum(x @ P[0] + P[1], 0)
            drop = ((rng.random(a1.shape) > .2) / .8).astype("f4")
            a1 = a1 * drop
            a2 = np.maximum(a1 @ P[2] + P[3], 0)
            d = (sig(a2 @ P[4] + P[5]) - Y[i]) / batch
            d2 = (d @ P[4].T) * (a2 > 0)
            d1 = (d2 @ P[2].T) * (a1 > 0) * drop
            G = [x.T @ d1, d1.sum(0), a1.T @ d2, d2.sum(0), a2.T @ d, d.sum(0)]
            it += 1
            lr = 2e-3 * (.5 + .5 * np.cos(np.pi * it / total))
            for j in range(6):
                M[j] = .9 * M[j] + .1 * G[j]
                V[j] = .999 * V[j] + .001 * G[j] ** 2
                step = M[j] / (1 - .9 ** it) / (np.sqrt(V[j] / (1 - .999 ** it)) + 1e-8)
                P[j] = (P[j] * (1 - (lr * 3e-2 if j % 2 == 0 else 0)) - lr * step).astype("f4")
    return P


def _bins(X, edges):
    return np.array([np.searchsorted(edges[j], X[:, j], side="right") for j in range(X.shape[1])]).astype("i4")


def _gbdt(X, y, trees=120, depth=4, lr=.08, lam=20, seed=0):
    rng = np.random.default_rng(seed)
    n, m = X.shape
    edges = np.full((m, NB - 1), np.inf)             # 不足的格子用 inf 補（永遠落在左邊）
    for j in range(m):
        e = np.unique(np.quantile(X[:, j], np.linspace(0, 1, NB + 1)[1:-1]))
        edges[j, :len(e)] = e
    B = _bins(X, edges)
    base = np.log(y.mean() / (1 - y.mean()))
    s = np.full(n, base)
    F, T = (np.full((trees, 2 ** depth - 1), -1, "i4") for _ in range(2))
    W = np.zeros((trees, 2 ** depth))
    for r in range(trees):
        p = sig(s)
        g, h = y - p, p * (1 - p)
        sub = np.where(rng.random(n) < .5)[0]
        node = np.zeros(n, "i4")
        gs, hs = g[sub], h[sub]
        cols = rng.choice(m, m // 2, replace=False)
        for d in range(depth):
            K = 2 ** d
            best, fe, th = np.full(K, 1e-6), np.full(K, -1), np.zeros(K, "i4")
            ns = node[sub] * NB
            for j in cols:
                k = ns + B[j][sub]
                Gc = np.cumsum(np.bincount(k, gs, K * NB).reshape(K, NB), 1)
                Hc = np.cumsum(np.bincount(k, hs, K * NB).reshape(K, NB), 1)
                Gt, Ht = Gc[:, -1:], Hc[:, -1:]
                gain = Gc ** 2 / (Hc + lam) + (Gt - Gc) ** 2 / (Ht - Hc + lam) - Gt ** 2 / (Ht + lam)
                gain[(Hc < 15) | (Ht - Hc < 15)] = 0
                q = gain.argmax(1)
                v = gain[np.arange(K), q]
                w = v > best
                best[w], fe[w], th[w] = v[w], j, q[w]
            F[r, K - 1:2 * K - 1], T[r, K - 1:2 * K - 1] = fe, th
            node = _down(node, fe, th, B)
        L = 2 ** depth
        W[r] = lr * np.bincount(node[sub], gs, L) / (np.bincount(node[sub], hs, L) + lam)
        s += W[r][node]
    return edges, F, T, W, np.array([base])


def _down(node, fe, th, B):
    f = fe[node]
    return node * 2 + np.where(f >= 0, B[np.maximum(f, 0), np.arange(len(node))] > th[node], 0)


def _gbdt_predict(edges, F, T, W, base, X):
    B = _bins(X, edges)
    s = np.full(len(X), base[0])
    depth = int(np.log2(W.shape[1]))
    for f, t, w in zip(F, T, W):
        node = np.zeros(len(X), "i4")
        for d in range(depth):
            K = 2 ** d
            node = _down(node, f[K - 1:2 * K - 1], t[K - 1:2 * K - 1], B)
        s += w[node]
    return sig(s)


def train(X, Y, nstate, dense, thin):
    """X：特徵（最後 nstate 欄是大盤狀態，其餘是名次、會加平方項）；Y：[買超, 賣超]；
    dense：羅吉斯與神經網路用的列；thin：決策樹用的列（少一點，省時間）。"""
    nr = X.shape[1] - nstate
    Xt, Yt = X[thin], Y[thin]
    X, Y = X[dense], Y[dense]
    out = {"nr": np.array([nr])}
    Q = _sq(X.astype(float), nr)
    for j in (0, 1):
        out[f"lr{j}"] = _logit(Q, Y[:, j] * 1.0, 20)
        for name, a in zip("eftwb", _gbdt(Xt, Yt[:, j] * 1.0)):
            out[f"gb{j}{name}"] = a
    mu, sd = X.mean(0), X.std(0) + 1e-6
    out["mu"], out["sd"] = mu, sd
    Z = ((X - mu) / sd).astype("f4")
    for s in range(3):
        for i, p in enumerate(_mlp(Z, Y.astype("f4"), s)):
            out[f"nn{s}{i}"] = p
    return out


def predict(M, X):
    """回傳兩欄機率：[買超, 賣超]"""
    Q = _sq(X.astype(float), int(M["nr"][0]))
    a = np.array([sig(Q @ M[f"lr{j}"]) for j in (0, 1)]).T
    b = np.array([_gbdt_predict(*(M[f"gb{j}{k}"] for k in "eftwb"), X) for j in (0, 1)]).T
    Z = (X - M["mu"]) / M["sd"]
    c = np.zeros_like(a)
    for s in range(3):
        P = [M[f"nn{s}{i}"] for i in range(6)]
        c += sig(np.maximum(np.maximum(Z @ P[0] + P[1], 0) @ P[2] + P[3], 0) @ P[4] + P[5]) / 3
    return (a + b + c) / 3
