"""即時本益比計算。

核心想法：季報公布前，用「已公布的月營收 × 近 N 季每元營收貢獻的 EPS」推估尚未公布季度的 EPS，
得到「近 12 個月推估 EPS」，月營收一公布本益比就跟著更新，不必等季報。

所有歷史值都是 point-in-time：某一天只使用當時已公布的月營收（次月 10 日）與季報
（5/15、8/14、11/14、次年 3/31），因此歷史本益比區間與今天的算法一致、可直接比較。
"""
import json
import os
from collections import defaultdict
from datetime import date

import numpy as np

from . import db
from .fetch import eps_deadline


NORM_QUARTERS = 20
MAX_EST_MONTHS = 7   # 推估月數超過此值（季報缺漏或遲交）就不給推估值，避免外插過頭


def _int(d):
    return d.year * 10000 + d.month * 100 + d.day


def month_add(ym, n):
    y, m = divmod(ym, 100)
    i = y * 12 + m - 1 + n
    return (i // 12) * 100 + i % 12 + 1


def q_of(ym):
    y, m = divmod(ym, 100)
    return (y, (m - 1) // 3 + 1)


def q_months(y, q):
    return [y * 100 + (q - 1) * 3 + i for i in (1, 2, 3)]


def rev_avail(ym, first_seen):
    nxt = month_add(ym, 1)
    return min(nxt * 100 + 10, first_seen)


def split_factor(splits, avail):
    """公布日之後才發生的股票股利／分割的累計股數倍率。"""
    f = 1.0
    for sd, ratio in splits:
        if sd > avail:
            f *= ratio
    return f


# 推估用的歷史 EPS 先調整再算（2026/12/27）：業外超出近 8 季常態的部分扣掉 CORE_WEIGHT，股數增加的換成最新股數。
# 2020–2026 全市場 4.7 萬個季度：推估誤差中位數 10.79% → 10.25%，每一年都變準；
# 選股前 10 名 3 個月超額兩段都略升。已公布的近四季 EPS 也照這樣調的話，前 30 名兩段都變差，所以只拿來提醒。
CORE_WEIGHT = 0.7
CORE_TAX = 0.85      # 業外波動換算成稅後的約略比例
_QEND = {1: 331, 2: 630, 3: 930, 4: 1231}


class EpsQ(dict):
    """{(年,季): (單季EPS, 可得日)}，另外附上推估用的調整資料：
    core[季]＝扣掉業外波動後的 EPS；shares[季]＝(當季平均股數, 期末股數)，已還原股票股利／分割。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.core, self.shares = {}, {}

    def adj(self, k, last):
        """k 季 EPS 扣掉業外波動，並換成 last（當時最新一季）期末的股數。
        只在股數增加時調整（增資、可轉債轉換）；股數減少的調整在驗證中反而變差。"""
        e = self.core.get(k, self[k][0])
        a, b = self.shares.get(k), self.shares.get(last)
        if a and b:
            g = a[0] / b[1]
            if 0.4 < g < 0.99:
                e *= g
        return e


def _attach_core(con, epsq, splits, where, args):
    fin = defaultdict(dict)
    for c, y, s, rv, no in con.execute("SELECT code,year,season,rev,nonop FROM fin_cum" + where, args):
        fin[c][(y, s)] = (rv, no)
    end = defaultdict(dict)
    for c, y, s, eq, bps in con.execute("SELECT code,year,season,equity,bps FROM bs" + where, args):
        if eq and bps and eq > 0 and bps > 0:
            end[c][(y, s)] = eq / bps * split_factor(splits.get(c, ()), y * 10000 + _QEND[s])
    for c, q in epsq.items():
        E, F = end[c], {}
        q.shares = {k: ((n + E.get(prev_q(k), n)) / 2, n) for k, n in E.items()}
        for (y, s), v in fin[c].items():
            p = (0, 0) if s == 1 else fin[c].get((y, s - 1))
            if p and None not in v and None not in p and v[0] - p[0] > 0:
                F[(y, s)] = (v[0] - p[0], v[1] - p[1])
        for k in q:
            if k not in F or k not in q.shares:
                continue
            ks, x = [], k
            for _ in range(8):
                if x in F:
                    ks.append(F[x][1] / F[x][0])
                x = prev_q(x)
            if len(ks) >= 4:
                over = F[k][1] - float(np.median(ks)) * F[k][0]
                q.core[k] = q[k][0] - CORE_WEIGHT * CORE_TAX * over / q.shares[k][0]


def pending_rights(con):
    """已公告、最新季報還沒反映的現金增資：{代號: 新股 ÷ 現有股數}。
    除權日在最新一季季底前 45 天之後才算；季報股數已經增加一半以上的視為已反映。"""
    splits, end = defaultdict(list), defaultdict(dict)
    for c, sd, ratio in con.execute("SELECT code,date,ratio FROM splits"):
        splits[c].append((sd, ratio))
    issues = con.execute("SELECT code,date,shares FROM rights WHERE shares>0").fetchall()
    codes = {c for c, _, _ in issues}
    for c, y, s, eq, bps in con.execute("SELECT code,year,season,equity,bps FROM bs"):
        if c in codes and eq and bps and eq > 0 and bps > 0:
            end[c][(y, s)] = eq * 1000 / bps * split_factor(splits.get(c, ()), y * 10000 + _QEND[s])
    out = defaultdict(float)
    for c, d, n in issues:
        if not end[c]:
            continue
        k = max(end[c])
        q = date(k[0], k[1] * 3, 28)
        if (date(d // 10000, d // 100 % 100, d % 100) - q).days < -42:
            continue
        now, before = end[c][k], end[c].get(prev_q(k), end[c][k])
        if now - before < n / 2:
            out[c] += n / now
    return dict(out)


def load(con, code=None):
    """回傳 (rev, epsq)：
    rev[code][ym] = (營收千元, 可得日)；epsq[code][(年,季)] = (單季EPS, 可得日)。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    rev = defaultdict(dict)
    for c, ym, r, fs in con.execute("SELECT code,ym,revenue,first_seen FROM revenue" + where, args):
        rev[c][ym] = (r, rev_avail(ym, fs))
    cum = defaultdict(dict)
    for c, y, s, e, fs in con.execute("SELECT code,year,season,eps,first_seen FROM eps_cum" + where, args):
        cum[c][(y, s)] = (e, min(_int(eps_deadline(y, s)), fs))
    # 股票股利／分割還原：季報 EPS 以「公布當時」的股數為基礎，之後才發生的 split
    # 要除以股數倍率，才能和 Yahoo 還原後的股價、以及後續季報的累計 EPS 放在同一基礎。
    splits = defaultdict(list)
    for c, sd, ratio in con.execute("SELECT code,date,ratio FROM splits" + where, args):
        splits[c].append((sd, ratio))
    for c, d in cum.items():
        if c in splits:
            for k, (e, av) in d.items():
                d[k] = (e / split_factor(splits[c], av), av)
    epsq = {}
    for c, d in cum.items():
        q = EpsQ()
        for (y, s), (e, av) in d.items():
            if s == 1:
                q[(y, s)] = (e, av)
            elif (y, s - 1) in d:
                q[(y, s)] = (round(e - d[(y, s - 1)][0], 4), av)
        epsq[c] = q
    _attach_core(con, epsq, splits, where, args)
    return rev, epsq


LEV_QUARTERS = 12   # 營業槓桿迴歸用的季數（至少 LEV_MIN 季）
LEV_MIN = 8
LEV_SPAN = 0.2      # 營收偏離近 4 季平均達 20% 時完全改用迴歸


class QModel:
    """單季 EPS 推估：營收平穩時用「每元營收 EPS」比例法，營收大幅偏離近期水準時改用
    「EPS = a + b × 營收」迴歸（反映固定成本的營業槓桿）。

    2021–2026 全市場約 3 萬個季度的驗證：比例法在營收比近 4 季平均高 30% 以上時，
    推估中位數低估約 15%（占近 4 季 EPS），大跌時高估約 13%；混合後偏誤約減半，
    每一年的誤差都較低。"""

    def __init__(self, hist_e, hist_rv, ratio):
        self.ratio = ratio
        self.avg4 = sum(hist_rv[-4:]) / len(hist_rv[-4:]) if hist_rv else None
        self.fit = None
        if len(hist_e) >= LEV_MIN:
            x = np.array(hist_rv[-LEV_QUARTERS:], dtype=float)
            y = np.array(hist_e[-LEV_QUARTERS:], dtype=float)
            if x.std() > 0:
                self.fit = np.polyfit(x, y, 1)

    def predict(self, qrev):
        """qrev：一整季的營收（不足一季的請先換算成整季）。"""
        if self.ratio is None:
            return None
        base = self.ratio * qrev
        if self.fit is None or not self.avg4:
            return base
        w = min(abs(qrev / self.avg4 - 1) / LEV_SPAN, 1.0)
        if w == 0:
            return base
        lo, hi = sorted((base * 0.5, base * 2))
        reg = min(max(float(self.fit[1] + self.fit[0] * qrev), lo), hi)
        return (1 - w) * base + w * reg


def _history(rev, epsq, R):
    """已公布季度中、三個月營收齊全的 (EPS 序列, 季營收序列)，依時間排序。"""
    e, rv = [], []
    for k in R:
        ms = q_months(*k)
        if all(m in rev for m in ms):
            s = sum(rev[m][0] for m in ms)
            if s > 0:
                e.append(epsq.adj(k, R[-1]))
                rv.append(s)
    return e, rv


def est_errors(rev, epsq):
    """每一季季報公布前，系統對該季 EPS 的推估與實際值。
    回傳 [(季, 推估, 實際, 誤差占近4季EPS比例, 可得日)]；只用當時已公布的資料。"""
    ks = sorted(epsq)
    out = []
    for i, k in enumerate(ks):
        ms = q_months(*k)
        if i < 4 or not all(m in rev for m in ms):
            continue
        R = ks[:i]
        if prev_q(k) not in epsq:
            continue
        e, rv = _history(rev, epsq, R)
        if len(e) < 4 or sum(rv[-4:]) <= 0:
            continue
        model = QModel(e, rv, sum(e[-4:]) / sum(rv[-4:]))
        pred = model.predict(sum(rev[m][0] for m in ms))
        act = epsq[k][0]
        ttm = sum(epsq[x][0] for x in ks[max(0, i - 3):i + 1])
        out.append((k, pred, act, (pred - act) / max(abs(ttm), 0.2), epsq[k][1]))
    return out


def prev_q(k):
    y, q = k
    return (y - 1, 4) if q == 1 else (y, q - 1)


def accuracy(errs, n=8):
    """近 n 季推估誤差：(中位絕對誤差, 中位偏誤, 季數)。"""
    a = [x[3] for x in errs[-n:]]
    if len(a) < 4:
        return None, None, len(a)
    return float(np.median(np.abs(a))), float(np.median(a)), len(a)


def compute_events(rev, epsq, mq=4):
    """在每個「新資訊公布日」重算一次狀態。
    回傳 [(日期, 推估近12月EPS, 已公布近4季EPS, 推估月數, 最新營收月, 最新季報, 每元EPS, 常態EPS,
    業外回到常態時的推估EPS（只供提醒）)]。"""
    rev_items = sorted(rev.items())
    q_items = sorted(epsq.items())
    dates = sorted({a for _, (_, a) in rev_items} | {a for _, (_, a) in q_items})
    events = []
    models = {}
    for t in dates:
        known = [ym for ym, (_, a) in rev_items if a <= t]
        if not known:
            continue
        M = known[-1]
        R = [k for k, (_, a) in q_items if a <= t]
        Rset = set(R)
        # 每元營收貢獻 EPS（= 淨利率 / 股數），取近 mq 季
        num = den = 0.0
        n = 0
        for k in reversed(R):
            ms = q_months(*k)
            if all(m in rev for m in ms):
                num += epsq.adj(k, R[-1])
                den += sum(rev[m][0] for m in ms)
                n += 1
                if n == mq:
                    break
        ratio = num / den if n and den > 0 else None
        mkey = (R[-1] if R else None, mq)
        if mkey not in models:
            e, rv = _history(rev, epsq, R)
            models[mkey] = QModel(e, rv, ratio)
        model = models[mkey]
        rep = sum(epsq[k][0] for k in R[-4:]) if len(R) >= 4 else None
        window = [month_add(M, -i) for i in range(11, -1, -1)]
        # 正常化 EPS：近 5 年（至少 3 年）平均的每元營收 EPS × 近 12 月營收，
        # 用來看「獲利率回到常態時」的本益比，避免景氣循環高點的假便宜
        norm = None
        nq = [k for k in R[-NORM_QUARTERS:] if all(m in rev for m in q_months(*k))]
        if len(nq) >= 12 and all(m in rev for m in window):
            nden = sum(rev[m][0] for k in nq for m in q_months(*k))
            if nden > 0:
                norm = sum(epsq[k][0] for k in nq) / nden * sum(rev[m][0] for m in window)
        est = core = None
        est_m = 0
        if all(m in rev for m in window):
            groups = defaultdict(list)
            for m in window:
                groups[q_of(m)].append(m)
            total, over, ok = 0.0, 0.0, True
            for k, ms in groups.items():
                rsum = sum(rev[m][0] for m in ms)
                if k in Rset:
                    part = 1.0
                    if len(ms) < 3:   # 視窗只涵蓋該季部分月份：依營收占比分攤已公布 EPS
                        full = q_months(*k)
                        fsum = sum(rev[m][0] for m in full) if all(m in rev for m in full) else 0
                        part = rsum / fsum if fsum > 0 else len(ms) / 3
                    total += epsq[k][0] * part
                    over += (epsq[k][0] - epsq.core.get(k, epsq[k][0])) * part
                elif ratio is None:
                    ok = False
                    break
                else:   # 未公布季度：換算成整季營收後推估，再按涵蓋月數比例計入
                    total += model.predict(rsum * 3 / len(ms)) * len(ms) / 3
                    est_m += len(ms)
            if ok and est_m <= MAX_EST_MONTHS:
                est, core = total, total - over / CORE_WEIGHT
        events.append((t, est, rep, est_m, M, R[-1] if R else None, ratio, norm, core))
    return events


def daily(price, events):
    """把事件階梯對應到每個交易日。回傳 (dates, close, eps_est, eps_rep) numpy 陣列。"""
    d = np.array(price["d"], dtype=np.int64)
    c = np.array(price["c"], dtype=float)
    if not events or not len(d):
        nan = np.full(len(d), np.nan)
        return d, c, nan, nan.copy()
    ts = np.array([e[0] for e in events], dtype=np.int64)
    est = np.array([np.nan if e[1] is None else e[1] for e in events])
    rep = np.array([np.nan if e[2] is None else e[2] for e in events])
    idx = np.searchsorted(ts, d, side="right") - 1
    ok = idx >= 0
    idx = np.clip(idx, 0, None)
    return d, c, np.where(ok, est[idx], np.nan), np.where(ok, rep[idx], np.nan)


def _yoy(rev, M, n):
    cur = [month_add(M, -i) for i in range(n)]
    prev = [month_add(m, -12) for m in cur]
    if not all(m in rev for m in cur + prev):
        return None
    b = sum(rev[m][0] for m in prev)
    return sum(rev[m][0] for m in cur) / b - 1 if b > 0 else None


def _r(x, n=2):
    return None if x is None or not np.isfinite(x) else round(float(x), n)


def screen_row(info, price, rev, epsq, mq, years, newest_date):
    code, name, industry, market = info
    if len(price["d"]) < 250 or price["d"][-1] < newest_date - 10:
        return None
    ev = compute_events(rev, epsq, mq)
    if not ev:
        return None
    d, c, est, rep = daily(price, ev)
    last = ev[-1]
    eps_est, eps_rep = last[1], last[2]
    if eps_est is None:
        return None
    px = float(c[-1])
    cut = d[-1] - years * 10000
    with np.errstate(divide="ignore", invalid="ignore"):
        pe = np.where(est > 0, c / est, np.nan)
    win = pe[d >= cut]
    valid = win[np.isfinite(win)]
    row = {
        "code": code, "name": name, "industry": industry, "market": market,
        "price": px, "date": int(d[-1]),
        "eps_est": _r(eps_est), "eps_rep": _r(eps_rep),
        "pe_est": _r(px / eps_est) if eps_est > 0 else None,
        "pe_rep": _r(px / eps_rep) if eps_rep and eps_rep > 0 else None,
        "revision": _r(eps_est / eps_rep - 1, 4) if eps_rep and eps_rep > 0 else None,
        "est_m": last[3], "rev_month": last[4],
        "last_q": f"{last[5][0]}Q{last[5][1]}" if last[5] else None,
        "yoy": _r(_yoy(rev, last[4], 1), 4), "yoy3": _r(_yoy(rev, last[4], 3), 4),
        "value20": _r(float(np.mean(c[-20:] * np.array(price["v"][-20:], dtype=float))) / 1e6, 1),
        "pct": None, "pe_med": None, "pe_lo": None, "pe_hi": None, "discount": None, "score": None,
        "days": int(len(valid)),
    }
    if row["pe_est"] is not None and len(valid) >= 400 and len(valid) >= 0.6 * len(win):
        cur = px / eps_est
        med = float(np.median(valid))
        row.update(
            pct=_r(float((valid < cur).mean()) * 100, 1), pe_med=_r(med),
            pe_lo=_r(np.percentile(valid, 5)), pe_hi=_r(np.percentile(valid, 95)),
            discount=_r(cur / med - 1, 4))
        y3 = row["yoy3"] or 0
        row["score"] = _r(60 * (1 - row["pct"] / 100)
                          + 20 * min(max(-row["discount"], 0), 0.5) / 0.5
                          + 20 * min(max(y3, 0), 0.5) / 0.5, 1)
    return row


def screen(con, mq=4, years=5, use_cache=True):
    cache = db.DATA_DIR / f"screen_mq{mq}_y{years}.json"
    if use_cache and cache.exists():      # 快取由 update 指令重建
        return json.loads(cache.read_text(encoding="utf-8"))
    rev, epsq = load(con)
    infos = con.execute("SELECT code,name,industry,market FROM stocks ORDER BY code").fetchall()
    newest = con.execute("SELECT MAX(last_date) FROM price").fetchone()[0] or 0
    rows = []
    for info in infos:
        code = info[0]
        if code not in rev or code not in epsq:
            continue
        price = db.get_price(con, code)
        row = screen_row(info, price, rev[code], epsq[code], mq, years, newest)
        if row:
            rows.append(row)
    cache.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def default_filter(rows, min_value=20, max_pct=30, require_growth=True, require_revision=True):
    out = []
    for r in rows:
        if r["score"] is None or r["pct"] > max_pct or (r["value20"] or 0) < min_value:
            continue
        if require_growth and not (r["yoy3"] and r["yoy3"] > 0):
            continue
        if require_revision and not (r["revision"] is not None and r["revision"] >= 0):
            continue
        out.append(r)
    return sorted(out, key=lambda r: -r["score"])


def _pc(x):
    return "-" if x is None else f"{x * 100:+.1f}%"


def format_table(rows):
    head = ("| 代號 | 名稱 | 產業 | 收盤 | 推估EPS | 推估PE | 官方PE | 歷史百分位 | 中位PE | 相對中位 "
            "| EPS上修 | 月YoY | 3月YoY | 營收月 | 均值(百萬) | 分數 |\n" + "|---" * 16 + "|\n")
    body = ""
    for r in rows:
        body += (f"| {r['code']} | {r['name']} | {r['industry']} | {r['price']} | {r['eps_est']} "
                 f"| {r['pe_est']} | {r['pe_rep'] or '-'} | {r['pct']}% | {r['pe_med']} "
                 f"| {_pc(r['discount'])} | {_pc(r['revision'])} | {_pc(r['yoy'])} | {_pc(r['yoy3'])} "
                 f"| {r['rev_month']} | {r['value20']} | {r['score']} |\n")
    return head + body if rows else "沒有符合條件的標的。"


def stock_detail(con, code, mq=4):
    info = con.execute("SELECT code,name,industry,market FROM stocks WHERE code=?", (code,)).fetchone()
    if not info:
        return None
    rev, epsq = load(con, code)
    rev, epsq = rev.get(code, {}), epsq.get(code, {})
    price = db.get_price(con, code)
    ev = compute_events(rev, epsq, mq)
    d, c, est, rep = daily(price, ev)
    lst = lambda a, n: [None if not np.isfinite(x) else round(float(x), n) for x in a]
    months = []
    ratio = ev[-1][6] if ev else None
    model = QModel(*_history(rev, epsq, sorted(epsq)), ratio)
    win_start = month_add(ev[-1][4], -11) if ev else 0
    for ym in sorted(rev)[-37:]:
        k = q_of(ym)
        full = q_months(*k)
        if k in epsq and all(m in rev for m in full) and sum(rev[m][0] for m in full) > 0:
            eps_m, is_est = epsq[k][0] * rev[ym][0] / sum(rev[m][0] for m in full), False
        elif k not in epsq and ratio is not None:
            known = [m for m in full if m in rev]
            ks = sum(rev[m][0] for m in known)
            q_est = model.predict(ks * 3 / len(known)) * len(known) / 3 if ks > 0 else 0
            eps_m, is_est = (q_est * rev[ym][0] / ks if ks > 0 else 0), True
        else:
            eps_m, is_est = None, False
        months.append({"ym": ym, "rev": rev[ym][0], "avail": rev[ym][1],
                       "eps": _r(eps_m, 3), "est": is_est, "in_win": ym >= win_start,
                       "yoy": _r(_yoy(rev, ym, 1), 4), "mom": _r(
                           rev[ym][0] / rev[month_add(ym, -1)][0] - 1, 4)
                       if month_add(ym, -1) in rev and rev[month_add(ym, -1)][0] > 0 else None})
    from . import factors          # 延後匯入避免循環
    finq = factors.load_extra(con, code)[0].get(code, {})
    # 季別 → 近 4 季淨利 ÷ 期末股東權益
    roe_by_q = {k: r for _av, r, _chg, k in factors.roe_steps(finq, factors.load_equity(con, code).get(code, {}))}
    quarters = []
    for (y, q) in sorted(epsq):
        ms = q_months(y, q)
        rs = sum(rev[m][0] for m in ms) if all(m in rev for m in ms) else None
        fv = finq.get((y, q), ((None,) * 6, None))[0]
        ok = fv[0] and fv[0] > 0
        quarters.append({"q": f"{y}Q{q}", "eps": epsq[(y, q)][0], "avail": epsq[(y, q)][1], "rev": rs,
                         "per1e6": _r(epsq[(y, q)][0] / rs * 1e6, 4) if rs else None,
                         "gm": _r(fv[1] / fv[0], 4) if ok and fv[1] is not None else None,
                         "om": _r(fv[2] / fv[0], 4) if ok and fv[2] is not None else None,
                         "nm": _r(fv[5] / fv[0], 4) if ok and fv[5] is not None else None,
                         "roe": _r(roe_by_q.get((y, q)), 4),
                         "nonop": _r(fv[3] / fv[4], 4) if fv[3] is not None and fv[4] and fv[4] > 0 else None})
    # 全部月營收（月營收圖用）：營收（千元）、單月年增、近 3 月年增
    rev_hist = [{"ym": ym, "rev": rev[ym][0], "yoy": _r(_yoy(rev, ym, 1), 4), "yoy3": _r(_yoy(rev, ym, 3), 4)}
                for ym in sorted(rev)]
    last = ev[-1] if ev else None
    errs = est_errors(rev, epsq)
    acc = accuracy(errs)
    divs = factors.load_divs(con, code).get(code, [])
    dlast = d[-1] if len(d) else 0
    div12 = sum(a for dt, a in divs if dt > dlast - 10000)
    return {
        "code": info[0], "name": info[1], "industry": info[2], "market": info[3], "mq": mq,
        "est_hist": [{"q": f"{k[0]}Q{k[1]}", "pred": _r(p, 3), "act": _r(a, 3), "err": _r(e, 4)}
                     for k, p, a, e, _ in errs[-12:]],
        "accuracy": {"err": _r(acc[0], 4), "bias": _r(acc[1], 4), "n": acc[2]},
        "dividends": [{"date": dt, "amount": _r(a, 3)} for dt, a in divs[-8:]],
        # 財報公布日（證交所電子書上傳日）：K 線、河流圖底下的 E 標記
        "reports": [[dt, f"{y}Q{q}"] for y, q, dt in con.execute(
            "SELECT year, season, date FROM report_dates WHERE code=? ORDER BY date", (code,))],
        "dy": _r(div12 / float(c[-1]), 4) if len(c) and c[-1] > 0 else None,
        "dates": [int(x) for x in d], "close": lst(c, 2), "eps_est": lst(est, 3), "eps_rep": lst(rep, 3),
        # K 線：開高低（舊資料沒有時以收盤代替）與成交量（張）
        "open": price.get("o") or price["c"], "high": price.get("h") or price["c"],
        "low": price.get("l") or price["c"], "vol": [round(v / 1000) for v in price["v"]],
        "months": months, "quarters": quarters, "rev_hist": rev_hist,
        "pledge": (lambda x: _r(x[1] / x[0], 4) if x and x[0] else None)(con.execute(
            "SELECT hold, pledged, ym FROM insiders WHERE code=? ORDER BY ym DESC LIMIT 1", (code,)).fetchone()),
        "state": None if not last else {
            "as_of": last[0], "eps_est": _r(last[1], 3), "eps_rep": _r(last[2], 3), "est_m": last[3],
            "rev_month": last[4], "last_q": f"{last[5][0]}Q{last[5][1]}" if last[5] else None},
    }


def stock_summary(con, code, mq=4, years=5):
    info = con.execute("SELECT code,name,industry,market FROM stocks WHERE code=?", (code,)).fetchone()
    if not info:
        return f"找不到 {code}"
    rev, epsq = load(con, code)
    newest = con.execute("SELECT MAX(last_date) FROM price").fetchone()[0] or 0
    r = screen_row(info, db.get_price(con, code), rev[code], epsq.get(code, {}), mq, years, newest)
    if not r:
        return f"{code} 資料不足，無法計算"
    errs = est_errors(rev[code], epsq.get(code, {}))
    e, b, n = accuracy(errs)
    hist = "  ".join(f"{k[0]}Q{k[1]} {p:.2f}/{a:.2f}({x * 100:+.0f}%)" for k, p, a, x, _ in errs[-8:])
    acc = ("  推估驗證：季報不足" if e is None else
           f"  推估驗證（近{n}季，推估/實際，誤差占近4季EPS）：中位誤差 {e * 100:.0f}%、偏誤 {b * 100:+.0f}%\n    {hist}")
    return "\n".join([
        f"{r['code']} {r['name']}（{r['industry']}）  收盤 {r['price']}（{r['date']}）",
        acc,
        f"  最新營收月 {r['rev_month']}，最新季報 {r['last_q']}，其中 {r['est_m']} 個月的 EPS 為營收推估",
        f"  推估近12月 EPS {r['eps_est']} → 即時本益比 {r['pe_est']}",
        f"  已公布近4季 EPS {r['eps_rep']} → 官方本益比 {r['pe_rep']}（EPS 上修 {_pc(r['revision'])}）",
        f"  近{years}年本益比：P5 {r['pe_lo']} / 中位 {r['pe_med']} / P95 {r['pe_hi']}，"
        f"目前位於第 {r['pct']} 百分位（相對中位 {_pc(r['discount'])}）",
        f"  營收 YoY：單月 {_pc(r['yoy'])}、近3月 {_pc(r['yoy3'])}；20日均成交值 {r['value20']} 百萬",
    ])
