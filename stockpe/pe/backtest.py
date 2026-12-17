"""回測：每月 11 日（月營收公布截止日隔天）用當時已公布的資料算因子，看之後 1/3/6 個月的報酬。

限制（結果偏樂觀的來源）：
- 只含目前仍在申報營收的公司，已下市的不在樣本內（存活者偏誤）。
- 報酬含現金股利（除息日入帳、不再投入）；策略年化已扣換股成本（見 COST），母體不扣。
  未考慮漲跌停買不到的情況。
- 季報公布日以法定期限近似。
"""
import json
import pickle
from collections import defaultdict

import numpy as np

from . import db, factors, rules

HORIZONS = {"r1": 21, "r3": 63, "r6": 126}
FACTORS = [
    ("pct", "即時本益比歷史百分位", "低"), ("norm_disc", "正常化本益比相對自身中位數", "低"),
    ("pb_pct", "股價淨值比歷史百分位", "低"), ("peak", "目前獲利率 ÷ 5年常態", "低"),
    ("revision", "EPS 上修幅度", "高"), ("gap3", "近3月 EPS 變化 − 股價變化", "高"),
    ("yoy3", "近3月營收年增", "高"), ("accel", "營收年增加速", "高"),
    ("om_chg", "單季營益率年變化", "高"), ("nonop", "業外占稅前比", "低"),
    ("ret60", "近60日漲幅", "高"), ("off_high", "距52週高點", "高"),
    ("est_err", "推估誤差（近8季）", "低"), ("dy", "現金殖利率（近12月）", "高"),
    ("surprise", "季報驚喜（實際 vs 推估）", "高"), ("rev_surp", "營收驚喜（單月年增 − 前3月年增）", "高"),
    ("roe", "ROE（近4季）", "高"), ("roe_chg", "ROE 年變化", "高"),
    ("mom12", "近12月漲幅（扣最近1月）", "高"),
    ("chip", "法人20日買賣超（外資＋投信）", "高"), ("chip_f", "外資20日買賣超", "高"), ("chip_t", "投信20日買賣超", "高"),
    ("m_util", "融資使用率", "低"), ("m_chg20", "融資20日增減", "低"), ("short_ratio", "券資比", "高"),
]
COST = 0.0045   # 一次完整換股（買＋賣）的成本：手續費約 0.0855%×2（6 折）＋證交稅 0.3%，再加一點滑價
ROWS_CACHE = db.DATA_DIR / "bt_rows.pkl"


def build_rows(con, mq=4, start=202101, log=print):
    panels = factors.load_panels(con, mq)
    last = max(int(p.d[-1]) for p in panels)
    ym, dates = start, []
    while ym * 100 + 11 < last:
        dates.append(ym * 100 + 11)
        ym = ym + 1 if ym % 100 < 12 else (ym // 100 + 1) * 100 + 1
    rows = defaultdict(list)
    for n, p in enumerate(panels):
        for D in dates:
            i = int(np.searchsorted(p.d, D, side="left"))
            if i >= len(p.d) or p.d[i] > D + 7 or i < 250:
                continue
            f = p.factors(i)
            if f["eps_est"] is None:
                continue
            f["code"], f["name"], f["industry"] = p.code, p.name, p.industry
            for k, h in HORIZONS.items():
                f[k] = p.total_return(i, h)
            rows[D].append(f)
        if n % 400 == 0:
            log(f"  回測資料 {n}/{len(panels)}")
    rows = dict(rows)
    pickle.dump(rows, open(ROWS_CACHE, "wb"))
    return rows


def _universe(rs):
    return [r for r in rs if r["value20"] >= rules.MIN_VALUE]


def quintiles(rows):
    """各因子五分位的平均超額報酬（相對當月可交易母體等權平均）。"""
    out = []
    for key, label, good in FACTORS:
        acc = {h: [[] for _ in range(5)] for h in HORIZONS}
        ics = []
        for D, rs in rows.items():
            u = _universe(rs)
            for h in HORIZONS:
                base = [r[h] for r in u if r[h] is not None]
                if len(base) < 100:
                    continue
                bm = float(np.mean(base))
                xs = [(r[key], r[h]) for r in u if r.get(key) is not None and r[h] is not None]
                if len(xs) < 100:
                    continue
                xs.sort(key=lambda t: t[0])
                n = len(xs)
                for q in range(5):
                    seg = xs[q * n // 5:(q + 1) * n // 5]
                    acc[h][q].append(float(np.mean([t[1] for t in seg])) - bm)
                if h == "r3":
                    a = np.argsort(np.argsort([t[0] for t in xs]))
                    b = np.argsort(np.argsort([t[1] for t in xs]))
                    ics.append(float(np.corrcoef(a, b)[0, 1]))
        item = {"key": key, "label": label, "good": good, "months": len(acc["r3"][0]),
                "ic": round(float(np.mean(ics)), 4) if ics else None}
        for h in HORIZONS:
            item[h] = [round(float(np.mean(x)) * 100, 2) if x else None for x in acc[h]]
        if acc["r3"][0]:
            best, worst = (0, 4) if good == "低" else (4, 0)
            diff = np.array(acc["r3"][best]) - np.array(acc["r3"][worst])
            item["spread3"] = round(float(diff.mean()) * 100, 2)
            item["win3"] = round(float((diff > 0).mean()) * 100, 0)
        out.append(item)
    return out


# ---- 綜合分數：把各指標標準化後加權相加 ----
# 固定權重（使用者提出的方向）：強者恆強 50%、營收成長 40%、本益比低 10%
FIXED_WEIGHTS = {"off_high": 0.25, "ret60": 0.25, "accel": 0.20, "yoy3": 0.10, "revision": 0.10, "pct": -0.10}
WF_LOOKBACK = 36    # 逐月權重：只看過去 36 個月（至少 12 個月）各指標的有效程度
WF_MIN = 12
COMPOSITE = ("綜合分數（固定權重：動能 50%／營收 40%／低本益比 10%）", "綜合分數（權重逐月由過去資料決定）")


def _z(rs, key):
    v = np.array([np.nan if r.get(key) is None else r[key] for r in rs], dtype=float)
    ok = np.isfinite(v)
    if ok.sum() < 5:
        return np.zeros(len(rs))
    sd = v[ok].std()
    z = (v - v[ok].mean()) / (sd if sd > 0 else 1)
    return np.where(ok, np.clip(z, -3, 3), 0.0)


def _rank_ic(xs, ys):
    a = np.argsort(np.argsort(xs))
    b = np.argsort(np.argsort(ys))
    return float(np.corrcoef(a, b)[0, 1])


def factor_ics(rows):
    """每個換股日，各指標與「之後 1 個月報酬」的等級相關（IC）。"""
    out = {}
    for D, rs in rows.items():
        u = _universe(rs)
        ic = {}
        for key, _, _ in FACTORS:
            xs = [(r[key], r["r1"]) for r in u if r.get(key) is not None and r["r1"] is not None]
            if len(xs) >= 100:
                ic[key] = _rank_ic([x for x, _ in xs], [y for _, y in xs])
        out[D] = ic
    return out


def wf_weights(ics, D):
    """D 當時可用的權重：只用 D 之前、且 1 個月報酬已實現的換股日（排除最近一期）。"""
    past = [d for d in sorted(ics) if d < D][:-1][-WF_LOOKBACK:]
    if len(past) < WF_MIN:
        return None
    w = {}
    for key, _, _ in FACTORS:
        v = [ics[d][key] for d in past if key in ics[d]]
        if len(v) >= WF_MIN:
            w[key] = float(np.mean(v))
    s = sum(abs(x) for x in w.values())
    return {k: x / s for k, x in w.items()} if s > 0 else None


def composite(u, weights):
    """排除層之後，依加權 z 分數排序。"""
    cand = [r for r in u if not rules.gates(r)]
    if not cand or not weights:
        return []
    sc = sum(w * _z(cand, k) for k, w in weights.items())
    return [cand[i] for i in np.argsort(-sc, kind="stable")]


REGIME = "成長估值篩選＋大盤濾網（跌破年線半倉）"


def strategies(rows, top=30, ix=None):
    """每月等權持有各策略前 top 檔（仍符合條件的舊持股續抱），另列持有 3、6 個月的平均超額。
    續抱在 2021–2023、2024–2026 兩段都讓扣成本後報酬較高（換手 54% → 45%）。
    推估誤差、單月暴衝若拿來排除，兩段都讓報酬變差，所以只當提醒。"""
    ics = factor_ics(rows)
    market = {}
    if ix is not None:
        for D in rows:
            ms = rules.market_state(ix, D)
            market[D] = None if ms is None else ms["above"]
    pickers = dict(rules.STRATEGIES)
    pickers[COMPOSITE[0]] = lambda u, D: composite(u, FIXED_WEIGHTS)
    pickers[COMPOSITE[1]] = lambda u, D: composite(u, wf_weights(ics, D))
    pickers[REGIME] = rules._current
    names = list(pickers)
    res = {n: {"dates": [], "r1": [], "x1": [], "x3": [], "x6": [], "n": [], "net": [], "turn": [], "prev": set()}
           for n in names}
    bench = {"dates": [], "r1": []}
    for D in sorted(rows):
        u = _universe(rows[D])
        bm = {h: float(np.mean([r[h] for r in u if r[h] is not None])) if any(r[h] is not None for r in u) else None
              for h in HORIZONS}
        if bm["r1"] is None:
            continue
        bench["dates"].append(D)
        bench["r1"].append(bm["r1"])
        for n in names:
            s = res[n]
            # 續抱：上月持股若仍符合條件就保留，只用空出的名額依名次補進新的（降低換手與成本）
            ranked = pickers[n](u, D) if n in COMPOSITE else pickers[n](u)
            # 大盤濾網：跌破年線時只持有 (1 − REGIME_CASH) 的部位，其餘現金（不計利息）
            w = 1.0
            if n == REGIME and ix is not None:
                ms = market.get(D)
                if ms is not None and not ms:
                    w = 1 - rules.REGIME_CASH
            if not ranked and n == COMPOSITE[1]:     # 逐月權重的前 12 個月還沒有足夠歷史：視同持有母體
                s["dates"].append(D); s["n"].append(0); s["r1"].append(bm["r1"]); s["net"].append(bm["r1"])
                s["turn"].append(0.0); s["prev"] = set()
                continue
            pick = ([r for r in ranked if r["code"] in s["prev"]] + [r for r in ranked if r["code"] not in s["prev"]])[:top]
            s["dates"].append(D)
            s["n"].append(len(pick))
            codes = {r["code"] for r in pick}
            # 換手率：本月持股中，上月沒有持有的比例（第一個月視為全部買進）
            turn = len(codes - s["prev"]) / len(codes) if codes else 0.0
            s["prev"] = codes
            s["turn"].append(turn)
            for h, x in (("r1", "x1"), ("r3", "x3"), ("r6", "x6")):
                v = [r[h] for r in pick if r[h] is not None]
                if h == "r1":
                    g = float(np.mean(v)) if v else bm["r1"]
                    s["r1"].append(w * g)
                    s["net"].append(w * g - turn * COST * w)
                if v and bm[h] is not None:
                    s[x].append(float(np.mean(v)) - bm[h])
    out = []
    for n in names:
        s = res[n]
        gross = np.cumprod(1 + np.array(s["r1"]))
        cum = np.cumprod(1 + np.array(s["net"]))
        bc = np.cumprod(1 + np.array(bench["r1"]))
        yrs = len(cum) / 12
        dd = float(np.min(cum / np.maximum.accumulate(cum) - 1))
        out.append({
            "name": n, "months": len(cum), "avg_n": round(float(np.mean(s["n"])), 1),
            "cagr": round((float(cum[-1]) ** (1 / yrs) - 1) * 100, 1),
            "cagr_gross": round((float(gross[-1]) ** (1 / yrs) - 1) * 100, 1),
            "turnover": round(float(np.mean(s["turn"][1:] or [0])) * 100, 0),
            "bench_cagr": round((float(bc[-1]) ** (1 / yrs) - 1) * 100, 1),
            "mdd": round(dd * 100, 1),
            "x1": round(float(np.mean(s["x1"])) * 100, 2), "win1": round(float((np.array(s["x1"]) > 0).mean()) * 100, 0),
            "x3": round(float(np.mean(s["x3"])) * 100, 2), "win3": round(float((np.array(s["x3"]) > 0).mean()) * 100, 0),
            "x6": round(float(np.mean(s["x6"])) * 100, 2), "win6": round(float((np.array(s["x6"]) > 0).mean()) * 100, 0),
            "dates": s["dates"], "curve": [round(float(x), 4) for x in cum],
            "bench": [round(float(x), 4) for x in bc],
        })
    return out


def run(con, mq=4, rebuild=True, log=print):
    rows = build_rows(con, mq, log=log) if rebuild or not ROWS_CACHE.exists() else pickle.load(open(ROWS_CACHE, "rb"))
    dates = sorted(rows)
    res = {"from": dates[0], "to": dates[-1], "months": len(dates),
           "universe": round(float(np.mean([len(_universe(rows[d])) for d in dates]))),
           "factors": quintiles(rows), "strategies": strategies(rows, ix=db.get_price(con, "^TWII") or None),
           # 逐月權重版「現在」會用的權重（給個股頁或日後使用）
           "wf_weights": {k: round(v, 4) for k, v in (wf_weights(factor_ics(rows), dates[-1] + 1) or {}).items()},
           "fixed_weights": FIXED_WEIGHTS}
    (db.DATA_DIR / "backtest.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res


def format_report(res):
    s = [f"回測期間 {res['from']} – {res['to']}（{res['months']} 個月），每月可交易母體平均 {res['universe']} 檔\n",
         "各因子五分位：未來 3 個月平均超額報酬 %（Q1 = 數值最低的 20%）",
         "| 因子 | 好的方向 | Q1 | Q2 | Q3 | Q4 | Q5 | 好−壞 | 勝率 | IC |", "|---|---|---|---|---|---|---|---|---|---|"]
    for f in res["factors"]:
        if f.get("spread3") is None:
            s.append(f"| {f['label']} | {f['good']} | 資料不足 |||||||| ")
            continue
        s.append(f"| {f['label']} | {f['good']} | " + " | ".join(str(x) for x in f["r3"]) +
                 f" | {f['spread3']} | {f['win3']:.0f}% | {f['ic']} |")
    s += ["", "策略（每月等權前 30 檔，含息；年化已扣換股成本）",
          "| 策略 | 平均檔數 | 月換手 | 年化(扣成本) | 未扣成本 | 母體年化 | 最大回檔 | 1月超額(勝率) | 3月超額(勝率) | 6月超額(勝率) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for t in res["strategies"]:
        s.append(f"| {t['name']} | {t['avg_n']} | {t.get('turnover', '-')}% | {t['cagr']}% | {t.get('cagr_gross', '-')}% "
                 f"| {t['bench_cagr']}% | {t['mdd']}% | "
                 f"{t['x1']}% ({t['win1']:.0f}%) | {t['x3']}% ({t['win3']:.0f}%) | {t['x6']}% ({t['win6']:.0f}%) |")
    return "\n".join(s)
