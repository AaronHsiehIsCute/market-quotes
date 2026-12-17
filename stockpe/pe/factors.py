"""逐日、point-in-time 的因子面板。

「成長估值篩選」頁面與回測共用同一份計算：頁面取最後一天，回測取歷史上每個換股日，
確保回測驗證的就是頁面實際顯示的東西。
"""
from collections import defaultdict

import numpy as np

from . import calc, db
from .fetch import eps_deadline

FIN_INDUSTRIES = ("金融保險業", "金融業")
UNSTABLE_INDUSTRIES = ("建材營造", "航運業")


def _step(ts, vals, d):
    """把 (公布日, 值) 階梯對應到每個交易日 d。"""
    if not len(ts):
        return np.full(len(d), np.nan)
    ts = np.asarray(ts, dtype=np.int64)
    vals = np.array([np.nan if v is None else v for v in vals], dtype=float)
    idx = np.searchsorted(ts, d, side="right") - 1
    return np.where(idx >= 0, vals[np.clip(idx, 0, None)], np.nan)


def load_extra(con, code=None):
    """損益表單季值、每股淨值、法人買賣超。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    splits = defaultdict(list)
    for c, sd, ratio in con.execute("SELECT code,date,ratio FROM splits" + where, args):
        splits[c].append((sd, ratio))
    cum = defaultdict(dict)
    for c, y, s, rev, gp, op, nonop, pretax, ni, fs in con.execute(
            "SELECT code,year,season,rev,gp,op,nonop,pretax,ni,first_seen FROM fin_cum" + where, args):
        cum[c][(y, s)] = ((rev, gp, op, nonop, pretax, ni), min(calc._int(eps_deadline(y, s)), fs))
    fin = {}
    for c, d in cum.items():
        q = {}
        for (y, s), (vals, av) in d.items():
            if s == 1:
                q[(y, s)] = (vals, av)
            elif (y, s - 1) in d:
                prev = d[(y, s - 1)][0]
                q[(y, s)] = (tuple(None if a is None or b is None else a - b for a, b in zip(vals, prev)), av)
        fin[c] = q
    bps = defaultdict(dict)
    for c, y, s, b, fs in con.execute("SELECT code,year,season,bps,first_seen FROM bs" + where, args):
        if b:
            av = min(calc._int(eps_deadline(y, s)), fs)
            bps[c][(y, s)] = (b / calc.split_factor(splits.get(c, ()), av), av)
    return fin, bps, load_chips(con, code)


def load_chips(con, code=None):
    """法人買賣超 {code: (日期陣列, 外資陣列, 投信陣列)}。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    chips, cur, buf = {}, None, ([], [], [])

    def flush():
        if cur is not None:
            chips[cur] = (np.array(buf[0], dtype=np.int64), np.array(buf[1], dtype=float), np.array(buf[2], dtype=float))

    for c, dt, f, t in con.execute(
            "SELECT code,date,foreign_net,trust_net FROM chips" + where + " ORDER BY code, date", args):
        if c != cur:
            flush()
            cur, buf = c, ([], [], [])
        buf[0].append(dt); buf[1].append(f or 0); buf[2].append(t or 0)
    flush()
    return chips


def load_margin(con, code=None):
    """融資融券 {code: (日期, 融資餘額, 融資限額, 融券餘額) 陣列}。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    out, cur, buf = {}, None, ([], [], [], [])

    def flush():
        if cur is not None:
            out[cur] = (np.array(buf[0], dtype=np.int64),) + tuple(np.array(b, dtype=float) for b in buf[1:])

    for c, dt, fb, fl, sb in con.execute(
            "SELECT code,date,fin_bal,fin_limit,short_bal FROM margin" + where + " ORDER BY code, date", args):
        if c != cur:
            flush()
            cur, buf = c, ([], [], [], [])
        buf[0].append(dt); buf[1].append(np.nan if fb is None else fb)
        buf[2].append(np.nan if fl is None else fl); buf[3].append(np.nan if sb is None else sb)
    flush()
    return out


def load_equity(con, code=None):
    """股東權益 {code: {(年,季): (權益千元, 可得日)}}，算 ROE 用。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    out = defaultdict(dict)
    for c, y, s, e, fs in con.execute("SELECT code,year,season,equity,first_seen FROM bs" + where, args):
        if e:
            out[c][(y, s)] = (e, min(calc._int(eps_deadline(y, s)), fs))
    return out


def roe_steps(finq, eq):
    """每次季報公布：(日期, 近4季淨利 ÷ 期末權益, 與 4 季前相比的變化, 季別)。"""
    ks = sorted(finq)
    roe = {}
    for i, k in enumerate(ks):
        last4 = ks[max(0, i - 3):i + 1]
        if len(last4) < 4 or k not in eq or eq[k][0] <= 0:
            continue
        ni = [finq[x][0][5] for x in last4]
        if any(v is None for v in ni):
            continue
        roe[k] = (sum(ni) / eq[k][0], min(finq[k][1], eq[k][1]))
    out = []
    for k, (r, av) in roe.items():
        prev = roe.get((k[0] - 1, k[1]))
        out.append((av, r, None if prev is None else r - prev[0], k))
    out.sort(key=lambda x: x[0])
    return out


def load_divs(con, code=None):
    """現金股利 {code: [(除息日, 每股金額)]}，金額已與 Yahoo 還原股價同一基礎。"""
    where, args = (" WHERE code=?", (code,)) if code else ("", ())
    divs = defaultdict(list)
    for c, dt, amt in con.execute("SELECT code,date,amount FROM dividends" + where + " ORDER BY date", args):
        divs[c].append((dt, amt))
    return divs


def fin_steps(finq):
    """每個季報公布日的品質指標：
    (日期, 近4季營益率, 近4季毛利率, 單季營益率較去年同季變化, 近4季業外占稅前比, 季別)。"""
    out = []
    ks = sorted(finq)
    for i, k in enumerate(ks):
        vals, av = finq[k]
        last4 = [finq[x][0] for x in ks[max(0, i - 3):i + 1]]
        om = gm = chg = nonop = None
        if len(last4) == 4 and all(v[0] and v[0] > 0 for v in last4):
            rs = sum(v[0] for v in last4)
            if all(v[2] is not None for v in last4):
                om = sum(v[2] for v in last4) / rs
            if all(v[1] is not None for v in last4):
                gm = sum(v[1] for v in last4) / rs
        prev = finq.get((k[0] - 1, k[1]))
        if (prev and vals[0] and prev[0][0] and vals[2] is not None and prev[0][2] is not None
                and vals[0] > 0 and prev[0][0] > 0):
            chg = vals[2] / vals[0] - prev[0][2] / prev[0][0]
        if len(last4) == 4 and all(v[3] is not None and v[4] is not None for v in last4):
            pt = sum(v[4] for v in last4)
            if pt > 0:
                nonop = sum(v[3] for v in last4) / pt
        out.append((av, om, gm, chg, nonop, k))
    out.sort(key=lambda x: x[0])
    return out


class Panel:
    """單一個股的逐日陣列。"""

    def __init__(self, info, price, rev, epsq, finq=None, bps=None, chips=None, mq=4, divs=None,
                 equity=None, chip_days=None, margin=None):
        self.code, self.name, self.industry, self.market = info
        ev = calc.compute_events(rev, epsq, mq)
        self.ev = ev
        d, c, est, rep = calc.daily(price, ev)
        self.d, self.c, self.est, self.rep = d, c, est, rep
        ts = [e[0] for e in ev]
        self.norm = _step(ts, [e[7] for e in ev], d)
        self.est_m = _step(ts, [e[3] for e in ev], d)
        self.M = _step(ts, [e[4] for e in ev], d)

        # 營收動能（依當時最新已公布月份）
        def s3(m):
            ms = [calc.month_add(m, -i) for i in range(3)]
            return sum(rev[x][0] for x in ms) if all(x in rev for x in ms) else None

        cache = {}

        def rv(M):
            if M not in cache:
                y1, y3, y12 = calc._yoy(rev, M, 1), calc._yoy(rev, M, 3), calc._yoy(rev, M, 12)
                high = None
                cur = s3(M)
                hist = [x for x in (s3(m) for m in rev if m < M) if x is not None]
                if cur is not None and len(hist) >= 24:
                    high = 1.0 if cur >= max(hist) else 0.0
                # 單月暴衝：近 3 個月中，單月營收相對前 6 個月平均的最大倍數
                spike = None
                for m in (calc.month_add(M, -i) for i in range(3)):
                    prior = [calc.month_add(m, -j) for j in range(1, 7)]
                    if m in rev and all(x in rev for x in prior):
                        avg = sum(rev[x][0] for x in prior) / 6
                        if avg > 0:
                            spike = max(spike or 0, rev[m][0] / avg)
                y3p = calc._yoy(rev, calc.month_add(M, -1), 3)
                surp = None if y1 is None or y3p is None else y1 - y3p
                cache[M] = (y1, y3, None if y3 is None or y12 is None else y3 - y12, high, spike, surp)
            return cache[M]

        rvs = [rv(e[4]) for e in ev]
        self.yoy1 = _step(ts, [x[0] for x in rvs], d)
        self.yoy3 = _step(ts, [x[1] for x in rvs], d)
        self.accel = _step(ts, [x[2] for x in rvs], d)
        self.high3 = _step(ts, [x[3] for x in rvs], d)
        self.spike = _step(ts, [x[4] for x in rvs], d)
        self.rev_surp = _step(ts, [x[5] for x in rvs], d)

        v = np.array(price["v"], dtype=float)
        self.v = v
        cs = np.concatenate([[0.0], np.cumsum(c * v)])
        k = np.arange(1, len(c) + 1)
        n = np.minimum(k, 20)
        self.value20 = (cs[k] - cs[k - n]) / n / 1e6
        with np.errstate(divide="ignore", invalid="ignore"):
            self.pe = np.where(est > 0, c / est, np.nan)
            self.npe = np.where(self.norm > 0, c / self.norm, np.nan)

        fs = fin_steps(finq) if finq else []
        fts = [x[0] for x in fs]
        self.om = _step(fts, [x[1] for x in fs], d)
        self.gm = _step(fts, [x[2] for x in fs], d)
        self.om_chg = _step(fts, [x[3] for x in fs], d)
        self.nonop = _step(fts, [x[4] for x in fs], d)
        bl = sorted((av, b) for b, av in (bps or {}).values())
        b = _step([x[0] for x in bl], [x[1] for x in bl], d)
        with np.errstate(divide="ignore", invalid="ignore"):
            self.pb = np.where(b > 0, c / b, np.nan)
        # 法人買賣超：逐日對齊，近 20 個交易日合計 ÷ 同期成交量；當天全市場沒有資料的日子不算
        self.chips = chips
        n_ = len(d)
        fa, ta, have = np.zeros(n_), np.zeros(n_), np.zeros(n_)
        if chip_days is not None and len(chip_days):
            have = np.isin(d, chip_days).astype(float)
        if chips is not None and len(chips[0]):
            j = np.searchsorted(d, chips[0])
            ok = (j < n_) & (d[np.clip(j, 0, n_ - 1)] == chips[0])
            fa[j[ok]] = chips[1][ok]; ta[j[ok]] = chips[2][ok]
        roll = lambda a: np.concatenate([[0.0], np.cumsum(a)])
        cf, ct, ch, cv = roll(fa), roll(ta), roll(have), roll(np.where(have > 0, v, 0.0))
        k20 = np.arange(1, n_ + 1); s20 = np.maximum(k20 - 20, 0)
        days20, vol20 = ch[k20] - ch[s20], cv[k20] - cv[s20]
        with np.errstate(divide="ignore", invalid="ignore"):
            ok20 = (days20 >= 15) & (vol20 > 0)
            self.chip_f = np.where(ok20, (cf[k20] - cf[s20]) / vol20, np.nan)
            self.chip_t = np.where(ok20, (ct[k20] - ct[s20]) / vol20, np.nan)

        # 融資融券：對齊到交易日（沒有資料的日子為 NaN）
        mf, ml, ms = (np.full(n_, np.nan) for _ in range(3))
        if margin is not None and len(margin[0]):
            j = np.searchsorted(d, margin[0])
            ok = (j < n_) & (d[np.clip(j, 0, n_ - 1)] == margin[0])
            mf[j[ok]], ml[j[ok]], ms[j[ok]] = margin[1][ok], margin[2][ok], margin[3][ok]
        with np.errstate(divide="ignore", invalid="ignore"):
            self.m_util = np.where(ml > 0, mf / ml, np.nan)                       # 融資使用率
            prev = np.concatenate([np.full(20, np.nan), mf[:-20]]) if n_ > 20 else np.full(n_, np.nan)
            self.m_chg20 = np.where(prev > 0, mf / prev - 1, np.nan)               # 融資 20 日增減
            self.short_ratio = np.where(mf > 0, ms / mf, np.nan)                   # 券資比

        # ROE（近 4 季淨利 ÷ 期末股東權益）與年變化
        rs = roe_steps(finq or {}, equity or {})
        self.roe = _step([x[0] for x in rs], [x[1] for x in rs], d)
        self.roe_chg = _step([x[0] for x in rs], [x[2] for x in rs], d)

        # 現金股利：累計到每個交易日（算含息報酬），以及近 12 個月合計（算殖利率）
        dv = divs or []
        dd = np.array([x[0] for x in dv], dtype=np.int64)
        da = np.concatenate([[0.0], np.cumsum([x[1] for x in dv])]) if dv else np.zeros(1)
        self.cumdiv = da[np.searchsorted(dd, d, side="right")] if dv else np.zeros(len(d))
        self.div12 = (self.cumdiv - da[np.searchsorted(dd, d - 10000, side="right")]) if dv else np.zeros(len(d))

        # 推估可信度：每次季報公布時，回頭看近 8 季「公布前推估 vs 實際」的誤差
        errs = calc.est_errors(rev, epsq)
        self.errs = errs
        acc = [(e[4],) + calc.accuracy(errs[:j + 1])[:2] for j, e in enumerate(errs)]
        acc.sort(key=lambda x: x[0])
        self.est_err = _step([x[0] for x in acc], [x[1] for x in acc], d)
        self.est_bias = _step([x[0] for x in acc], [x[2] for x in acc], d)
        # 季報驚喜：最近一次季報，實際 EPS 比公布前的推估高多少（占近 4 季 EPS）
        se = sorted((e[4], -e[3]) for e in errs)
        self.surprise = _step([x[0] for x in se], [x[1] for x in se], d)

    def pct_of(self, arr, i, years=5, min_n=250):
        lo = np.searchsorted(self.d, self.d[i] - years * 10000, side="left")
        w = arr[lo:i + 1]
        w = w[np.isfinite(w)]
        if not np.isfinite(arr[i]) or len(w) < min_n:
            return None, None
        return float((w < arr[i]).mean()) * 100, float(np.median(w))

    def factors(self, i=None):
        """第 i 個交易日（預設最後一天）當時可得的全部因子。"""
        i = len(self.d) - 1 if i is None else i
        f = lambda a: None if not np.isfinite(a[i]) else float(a[i])
        c, est, rep, norm = float(self.c[i]), f(self.est), f(self.rep), f(self.norm)
        pct, med = self.pct_of(self.pe, i)
        pb_pct, _ = self.pct_of(self.pb, i)
        npe = f(self.npe)
        out = {
            "price": c, "date": int(self.d[i]), "eps_est": est, "eps_rep": rep, "eps_norm": norm,
            "pe_est": c / est if est and est > 0 else None,
            "pe_rep": c / rep if rep and rep > 0 else None,
            "pe_norm": npe, "pct": pct, "pe_med": med,
            "discount": None if pct is None else (c / est) / med - 1,
            "norm_disc": None if npe is None or med is None else npe / med - 1,
            "peak": est / norm if est and norm and norm > 0 else None,
            "revision": est / rep - 1 if est is not None and rep and rep > 0 else None,
            "est_m": f(self.est_m), "rev_month": None if f(self.M) is None else int(f(self.M)),
            "yoy": f(self.yoy1), "yoy3": f(self.yoy3), "accel": f(self.accel), "high3": f(self.high3),
            "value20": float(self.value20[i]),
            "pb": f(self.pb), "pb_pct": pb_pct,
            "om": f(self.om), "gm": f(self.gm), "om_chg": f(self.om_chg), "nonop": f(self.nonop),
            "est_err": f(self.est_err), "est_bias": f(self.est_bias), "spike": f(self.spike),
            "dy": float(self.div12[i] / c) if c > 0 else None,
            "surprise": f(self.surprise), "rev_surp": f(self.rev_surp),
            "roe": f(self.roe), "roe_chg": f(self.roe_chg),
            "mom12": float(self.c[i - 21] / self.c[i - 252] - 1) if i >= 252 else None,
            "chip_f": f(self.chip_f), "chip_t": f(self.chip_t),
            "chip": None if f(self.chip_f) is None else f(self.chip_f) + f(self.chip_t),
            "m_util": f(self.m_util), "m_chg20": f(self.m_chg20), "short_ratio": f(self.short_ratio),
            "ret20": float(c / self.c[i - 20] - 1) if i >= 20 else None,
            "ret60": float(c / self.c[i - 60] - 1) if i >= 60 else None,
            "off_high": float(c / np.max(self.c[max(0, i - 250):i + 1]) - 1),
            "gap3": None,
        }
        if i >= 60 and est and est > 0 and np.isfinite(self.est[i - 60]) and self.est[i - 60] > 0:
            # 近 3 個月「推估 EPS 變化」減「股價變化」：> 0 代表獲利上修比股價快，本益比被動壓低
            out["gap3"] = float(est / self.est[i - 60] - c / self.c[i - 60])
        return out

    def total_return(self, i, h):
        """第 i 日買進、持有 h 個交易日的含息報酬（股利不再投入）。"""
        j = i + h
        if j >= len(self.c):
            return None
        return float((self.c[j] + self.cumdiv[j] - self.cumdiv[i]) / self.c[i] - 1)

    def chip20(self):
        """最新一天：近 20 個交易日（外資, 投信）買賣超占同期成交量的比例。"""
        f, t = self.chip_f[-1], self.chip_t[-1]
        return (None, None) if not np.isfinite(f) else (float(f), float(t))


def load_panels(con, mq=4, min_days=250):
    rev, epsq = calc.load(con)
    fin, bps, chips = load_extra(con)
    divs = load_divs(con)
    equity = load_equity(con)
    margin = load_margin(con)
    chip_days = np.array([r[0] for r in con.execute("SELECT DISTINCT date FROM chips ORDER BY date")], dtype=np.int64)
    newest = con.execute("SELECT MAX(last_date) FROM price").fetchone()[0] or 0
    out = []
    for info in con.execute("SELECT code,name,industry,market FROM stocks ORDER BY code").fetchall():
        code = info[0]
        if code not in rev or code not in epsq:
            continue
        price = db.get_price(con, code)
        if len(price["d"]) < min_days or price["d"][-1] < newest - 10:
            continue
        out.append(Panel(info, price, rev[code], epsq[code], fin.get(code), bps.get(code), chips.get(code), mq,
                         divs.get(code), equity.get(code), chip_days, margin.get(code)))
    return out
