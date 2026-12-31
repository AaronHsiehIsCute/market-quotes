"""國際行情頁（/world）的資料：和台股關係最大的海外指數、台積電 ADR 與匯率、利率、油價。

- 收盤價來自資料庫 price 表的 m:<代號>（ailine.update 每次收盤更新時抓；只有收盤，沒有開高低）。
- 連動：近 250 個台股交易日，「台股當天已經知道的那一段變化」和加權當天漲跌的相關係數。
  美股、油價、匯率用前一晚收盤（台股隔天才反應），韓股、日股用同一天。頁面依它由大到小排。
- 盤中價不在這裡：/api/live 的 WORLD（pe/live.py、cloud/functions/api/live.js）。
"""
import numpy as np

from . import db
from .ailine import EXTRA, KEY, SERIES

# 代號 -> (分組, 小數位)。us＝昨晚收盤，asia＝今天盤中，macro＝匯率、利率、油價、恐慌指數
GROUP = {"^SOX": ("us", 0), "TSM": ("us", 2), "^IXIC": ("us", 0), "^GSPC": ("us", 0), "^N225": ("asia", 0), "^KS11": ("asia", 0),
         "^VIX": ("macro", 2), "TWD=X": ("macro", 3), "^TNX": ("macro", 2), "DX-Y.NYB": ("macro", 2), "BZ=F": ("macro", 2)}
CORR_N = 250
KEEP = 750                     # 圖用的天數（約 3 年）


def _link(tw, p, lag, rate):
    """(相關係數, 同方向的比例, 天數)。tw、p：{d, c}；rate：殖利率用差值，不用漲跌幅。"""
    D, Y = np.array(tw["d"]), np.array(tw["c"], float)
    d, c = np.array(p["d"]), np.array(p["c"], float)
    i = np.searchsorted(d, D, side="left" if lag else "right") - 1        # 台股那天收盤前已知的最後一根
    a, b = i[:-1], i[1:]
    ok = (a >= 0) & (b > a)                                               # 對方休市、沒有新價格的日子不算
    y = Y[1:] / Y[:-1] - 1
    x = np.where(ok, c[b] - c[a] if rate else c[b] / c[a] - 1, np.nan)
    x, y = x[ok][-CORR_N:], y[ok][-CORR_N:]
    if len(x) < 120 or not x.std():
        return None, None, len(x)
    m = (x != 0) & (y != 0)
    return float(np.corrcoef(x, y)[0, 1]), float((np.sign(x[m]) == np.sign(y[m])).mean()), len(x)


def compute(con):
    tw = db.get_price(con, "^TWII")
    if not tw["d"]:
        return None
    out = []
    for sym, name, lg, lag, _ in SERIES[1:] + EXTRA:
        p = db.get_price(con, KEY + sym)
        g = GROUP.get(sym)
        if not g or len(p["d"]) < 2:
            continue
        r, same, n = _link(tw, p, lag, not lg)
        out.append({"sym": sym, "name": name, "group": g[0], "dp": g[1], "rate": not lg,
                    "corr": None if r is None else round(r, 2), "same": None if same is None else round(same, 2), "n": n,
                    "d": p["d"][-KEEP:], "c": [round(float(x), g[1] or 2) for x in p["c"][-KEEP:]]})
    out.sort(key=lambda x: -abs(x["corr"] or 0))
    tsmc = db.get_price(con, "2330")
    return {"rows": out, "tw": {"d": tw["d"][-KEEP:], "c": tw["c"][-KEEP:]},
            "tsmc": {"d": tsmc["d"][-1], "c": tsmc["c"][-1]} if tsmc["d"] else None}
