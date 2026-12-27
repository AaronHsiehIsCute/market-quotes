"""「成長估值篩選」清單：把因子面板最後一天的值套上三層規則。"""
import json
from statistics import median

import numpy as np

from . import calc, db, factors, rules

HIST = db.DATA_DIR / "history"

PCT_KEYS = ("discount", "norm_disc", "revision", "yoy", "yoy3", "accel", "om", "gm", "om_chg", "nonop",
            "ret20", "ret60", "off_high", "gap3", "chip", "chip_f", "chip_t", "rel_ind",
            "dy", "est_err", "est_bias", "roe", "roe_chg", "surprise", "rev_surp", "mom12",
            "m_util", "m_chg20", "short_ratio", "pledge", "rights")


def _cache(mq):
    return db.DATA_DIR / f"cheap_mq{mq}.json"


def _prev_status(panels, rows):
    """上月底（上一個營收月份公布前）當時的入選狀態與名次，用來比較本月新進、掉出。"""
    asof = max(r["date"] for r in rows)
    cut = asof // 100 * 100          # 本月 1 日之前 = 上月最後一個交易日
    prev = {}
    for p in panels:
        i = int(np.searchsorted(p.d, cut, side="left")) - 1
        if i < 250:
            continue
        r = p.factors(i)
        r["industry"] = p.industry
        prev[p.code] = r
    passed = sorted((r for r in prev.values() if rules.status(r) == "pass"), key=rules.rank_key)
    rank = {id(r): i + 1 for i, r in enumerate(passed)}
    date = max((r["date"] for r in prev.values()), default=None)
    return date, {c: (rules.status(r), rank.get(id(r))) for c, r in prev.items()}


def _streak(p, cap=500):
    """已經連續入選幾個交易日（含最後一天），以及從哪一天開始。最後一天必須已是入選。
    回測（2021–2026，每月 11 日）：入選 20 個交易日內的後續 3 個月超額報酬高於入選逾 60 日的，前後兩段一致；
    只當參考資訊，不改排序。"""
    i, n = len(p.d) - 2, 1
    while i >= 250 and n < cap:
        r = p.factors(i)
        r["industry"] = p.industry
        if rules.status(r) != "pass":
            break
        n, i = n + 1, i - 1
    return n, int(p.d[i + 1])


def snapshot(out):
    """每次重算都存一份精簡快照（同一天覆蓋），日後計算樣本外的實際表現。"""
    HIST.mkdir(exist_ok=True)
    keep = ("code", "name", "rank", "price", "pe_est", "pct", "discount", "accel", "yoy3", "streak")
    snap = {"asof": out["asof"], "rule": out["rule"],
            "pass": [{k: r[k] for k in keep} for r in sorted(
                (r for r in out["rows"] if r["status"] == "pass"), key=lambda r: r["rank"])],
            "universe": [r["code"] for r in out["rows"] if r["value20"] >= rules.MIN_VALUE]}
    (HIST / f"{out['asof']}.json").write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")


def compute(con, mq=4):
    rows = []
    panels = factors.load_panels(con, mq)
    for p in panels:
        r = p.factors()
        r.update(code=p.code, name=p.name, industry=p.industry, market=p.market)
        f, t = p.chip20()
        r["chip_f"], r["chip_t"] = f, t
        r["chip"] = None if f is None else f + t
        r["eps_core"] = p.ev[-1][8]
        r["prev"] = float(p.c[-2]) if len(p.c) > 1 and p.c[-2] > 0 else None     # 前一日收盤（算當日漲跌）
        rows.append(r)
    # 董監質押比（最新一個月）：沒有歷史資料、無法回測，只當提醒
    pledge = {}
    for c, h, p_ in con.execute("SELECT i.code, i.hold, i.pledged FROM insiders i JOIN "
                                "(SELECT code, MAX(ym) ym FROM insiders GROUP BY code) m ON i.code=m.code AND i.ym=m.ym"):
        if h and h > 0:
            pledge[c] = p_ / h
    rights = calc.pending_rights(con)
    for r in rows:
        r["pledge"] = pledge.get(r["code"])
        r["rights"] = rights.get(r["code"])
    prev_date, prev = _prev_status(panels, rows)
    for r in rows:
        r["prev_status"], r["prev_rank"] = prev.get(r["code"], (None, None))
    # 同產業相對本益比
    by = {}
    for r in rows:
        if r["pe_est"]:
            by.setdefault(r["industry"], []).append(r["pe_est"])
    med = {k: median(v) for k, v in by.items() if len(v) >= 5}
    for r in rows:
        r["rel_ind"] = r["pe_est"] / med[r["industry"]] - 1 if r["pe_est"] and r["industry"] in med else None
        r["status"] = rules.status(r)
        r["gates"] = rules.gates(r)
        r["miss"] = rules.confirm_fail(r) if r["status"] == "unconfirmed" else []
        r["signals"] = rules.signals(r)
        r["warnings"] = rules.warnings(r)
    passed = sorted((r for r in rows if r["status"] == "pass"), key=rules.rank_key)
    pm = {p.code: p for p in panels}
    for i, r in enumerate(passed):
        r["rank"] = i + 1
        r["tier"] = rules.tier(i + 1)
        r["streak"], r["since"] = _streak(pm[r["code"]])
    # 成長動能：排除層、確認層都通過，但不要求便宜
    mom = sorted((r for r in rows if not r["gates"] and not rules.confirm_fail(r)), key=rules.rank_key)
    for i, r in enumerate(mom):
        r["mrank"] = i + 1
    for r in rows:
        r.setdefault("rank", None)
        r.setdefault("tier", None)
        r.setdefault("mrank", None)
        r.setdefault("streak", None)
        r.setdefault("since", None)
        for k, v in list(r.items()):
            if isinstance(v, float):
                r[k] = round(v, 4 if k in PCT_KEYS else 2)
    out = {"asof": max(r["date"] for r in rows), "prev_asof": prev_date, "mq": mq, "rows": rows,
           "market": rules.market_state(db.get_price(con, "^TWII")),
           "rule": {"max_pct": rules.MAX_PCT, "max_peak": rules.MAX_PEAK, "max_nonop": rules.MAX_NONOP,
                    "max_off_high": rules.MAX_OFF_HIGH, "min_value": rules.MIN_VALUE}}
    _cache(mq).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    if mq == 4:
        snapshot(out)
    return out


def track(con):
    """樣本外追蹤：每個月取最後一份快照，計算入選股（等權）到今天的報酬，對照可交易母體。"""
    if not HIST.exists():
        return []
    snaps = {}
    for f in sorted(HIST.glob("*.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        snaps[s["asof"] // 100] = s           # 同月份留最後一份
    cache, out = {}, []

    def ret(code, d0):
        if code not in cache:
            p = db.get_price(con, code)
            cache[code] = (np.array(p["d"], dtype=np.int64), np.array(p["c"], dtype=float))
        d, c = cache[code]
        i = int(np.searchsorted(d, d0, side="right")) - 1
        return None if i < 0 or not len(c) else float(c[-1] / c[i] - 1)

    newest = con.execute("SELECT MAX(last_date) FROM price").fetchone()[0] or 0
    for ym, s in sorted(snaps.items()):
        if s["asof"] >= newest:       # 當天的快照還沒有可算的報酬
            out.append({"asof": s["asof"], "n": len(s["pass"]), "ret_all": None, "ret_top30": None,
                        "ret_univ": None, "win": None, "pending": True})
            continue
        rs =[x for x in (ret(r["code"], s["asof"]) for r in s["pass"]) if x is not None]
        top = [x for x in (ret(r["code"], s["asof"]) for r in s["pass"][:30]) if x is not None]
        us = [x for x in (ret(c, s["asof"]) for c in s["universe"]) if x is not None]
        avg = lambda a: sum(a) / len(a) if a else None
        out.append({"asof": s["asof"], "n": len(s["pass"]), "ret_all": avg(rs), "ret_top30": avg(top),
                    "ret_univ": avg(us), "win": avg([1.0 if x > avg(us) else 0.0 for x in rs]) if rs and us else None})
    return out


def get(con, mq=4):
    c = _cache(mq)
    return json.loads(c.read_text(encoding="utf-8")) if c.exists() else compute(con, mq)


def _pc(x):
    return "-" if x is None else f"{x * 100:+.1f}%"


STATUS_TEXT = {"pass": "入選", "unconfirmed": "未入選（便宜但未確認）", "not_cheap": "未入選（不便宜）",
               "excluded": "未入選（被排除）"}


def format_watch(data, items):
    """自選股：不論是否入選都列出，並標示卡在哪一層。"""
    if not items:
        return "自選清單是空的。用 python stockpe.py watch add 2330 加入。"
    by = {r["code"]: r for r in data["rows"]}
    s = ("| 代號 | 名稱 | 狀態 | 收盤 | 即時PE / 5年中位 | 位階 | 3月YoY | 加速 | EPS上修 | 距高點 | 營益率變化 "
         "| 未通過原因 | 提醒 |\n" + "|---" * 13 + "|\n")
    for x in items:
        r = by.get(x["code"])
        if not r:
            s += f"| {x['code']} | {x.get('name', '')} | 資料不足，無法計算 |" + " |" * 10 + "\n"
            continue
        st = STATUS_TEXT.get(r["status"], r["status"]) + (f" #{r['rank']}" if r["rank"] else "")
        if r.get("prev_status") and (r["prev_status"] == "pass") != (r["status"] == "pass"):
            st += "（本月新進）" if r["status"] == "pass" else "（本月掉出）"
        why = r["gates"] + r["miss"] + (["本益比高於自身 5 年中位數"] if r["status"] == "not_cheap" else [])
        pe = f"{r['pe_est']} / {r['pe_med']:.1f}" if r["pe_est"] and r["pe_med"] else (r["pe_est"] or "-")
        s += (f"| {r['code']} | {r['name']} | {st} | {r['price']} | {pe} "
              f"| {'-' if r['pct'] is None else format(r['pct'], '.0f') + '%'} | {_pc(r['yoy3'])} | {_pc(r['accel'])} "
              f"| {_pc(r['revision'])} | {_pc(r['off_high'])} | {_pc(r['om_chg'])} "
              f"| {'；'.join(why) or '-'} | {'；'.join(r['warnings']) or '-'} |\n")
    n = sum(1 for x in items if by.get(x["code"], {}).get("status") == "pass")
    return f"資料日 {data['asof']}，自選 {len(items)} 檔，其中入選 {n} 檔\n\n" + s


def format_table(data, n=30, status="pass"):
    if status == "momentum":     # 成長動能：不要求便宜
        rows = sorted((r for r in data["rows"] if r.get("mrank")), key=lambda r: r["mrank"])
    else:
        rows = [r for r in data["rows"] if r["status"] == status]
        rows.sort(key=lambda r: r["rank"] or 1e9)
    if not rows:
        return "沒有符合條件的標的。"
    s = ("| # | 連續入選 | 代號 | 名稱 | 產業 | 收盤 | 即時PE | 百分位 | 正常化PE | 3月YoY | 加速 | EPS上修 | 距高點 "
         "| 法人20日 | 推估誤差 | 殖利率 | 訊號 | 提醒 |\n" + "|---" * 18 + "|\n")
    for r in rows[:n]:
        stk = f"{r['streak']} 天" if r.get("streak") else "-"
        new = "（新）" if r["status"] == "pass" and r.get("prev_status") not in (None, "pass") else ""
        err = "-" if r.get("est_err") is None else f"{r['est_err'] * 100:.0f}%"
        dy = "-" if r.get("dy") is None else f"{r['dy'] * 100:.1f}%"
        no = r["mrank"] if status == "momentum" else r["rank"]
        if status == "pass" and r.get("tier"):
            no = f"{no} {rules.TIERS[r['tier'] - 1][1]}"
        s += (f"| {no or ''} | {stk} | {r['code']} | {r['name']}{new} | {r['industry']} | {r['price']} | {r['pe_est']} "
              f"| {'-' if r.get('pct') is None else format(r['pct'], '.0f') + '%'} | {r['pe_norm'] or '-'} | {_pc(r['yoy3'])} | {_pc(r['accel'])} | {_pc(r['revision'])} "
              f"| {_pc(r['off_high'])} | {_pc(r['chip'])} | {err} | {dy} | {'、'.join(r['signals']) or '-'} "
              f"| {'；'.join(r['warnings'] + r['gates'] + r['miss']) or '-'} |\n")
    head = f"資料日 {data['asof']}，共 {len(rows)} 檔\n"
    m = data.get("market")
    if m:
        head += (f"大盤：加權指數 {m['close']:.0f}，{'在年線之上' if m['above'] else '跌破年線，回測建議只持有半倉'}"
                 f"（距年線 {m['dist'] * 100:+.1f}%）\n")
    if status == "pass" and data.get("prev_asof"):
        allr = data["rows"]
        ins = [r for r in allr if r["status"] == "pass" and r.get("prev_status") not in (None, "pass")]
        outs = [r for r in allr if r.get("prev_status") == "pass" and r["status"] != "pass"]
        why = lambda r: "、".join(r["gates"] + r["miss"] + (["本益比高於中位數"] if r["status"] == "not_cheap" else []))
        gone = "；".join(f"{r['code']} {r['name']}（{why(r)}）" for r in outs) or "無"
        head += f"和 {data['prev_asof']} 相比：新進 {len(ins)} 檔、掉出 {len(outs)} 檔\n  掉出：{gone}\n"
    return head + "\n" + s


PEER_KEYS = ("code", "name", "price", "pe_est", "pe_med", "pct", "discount", "pe_norm", "yoy3", "accel", "roe", "om",
             "gm", "dy", "off_high", "value20", "status", "rank", "mrank", "tier")
# 個股頁上方的提醒、加分訊號與數字格（只給本股）
SELF_KEYS = PEER_KEYS + ("streak", "since", "gates", "miss", "warnings", "signals", "om_chg", "chip", "revision")


def peers(con, code, n=15, data=None):
    """同產業比較：依 20 日均成交值取前 n 檔（一定包含自己），附產業中位數。"""
    data = data or get(con)
    me = next((r for r in data["rows"] if r["code"] == code), None)
    if not me:
        return None
    same = [r for r in data["rows"] if r["industry"] == me["industry"]]
    same.sort(key=lambda r: -(r["value20"] or 0))
    pick = same[:n]
    if me not in pick:
        pick.append(me)
    med = {}
    for k in ("pe_est", "pct", "yoy3", "roe", "om", "gm", "dy"):
        v = sorted(r[k] for r in same if r.get(k) is not None and (k != "pe_est" or r[k] > 0))
        med[k] = v[len(v) // 2] if v else None
    return {"industry": me["industry"], "count": len(same), "median": med,
            "self": {k: me.get(k) for k in SELF_KEYS},
            "rows": [{k: r.get(k) for k in PEER_KEYS} for r in pick]}
