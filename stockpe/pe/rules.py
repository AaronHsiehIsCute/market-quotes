"""「成長估值篩選」的三層規則。頁面與回測共用，改這裡兩邊一起變。

輸入的 r 是 factors.Panel.factors() 的結果（另含 industry）。

門檻的依據是 2021–2026 的回測（見回測頁）：
- 即時本益比落在自身歷史最低的 20–30% 時，後續報酬反而最差（多半是市場預期獲利將下滑）；
  所以「便宜」只要求不高於自身 5 年中位數，不追求極端低檔。
- 「營收年增加速」是同期間最穩定有效的指標；便宜而營收沒有加速的股票，各估值區間都輸母體。
- 距 52 週高點太遠（跌深）的股票後續偏弱，用來避開還在下跌途中的便宜股。
"""
from .factors import FIN_INDUSTRIES, UNSTABLE_INDUSTRIES

MIN_VALUE = 20          # 20 日均成交值下限（百萬元）
MAX_PCT = 50            # 即時本益比歷史百分位上限（不高於自身 5 年中位數）
TRAP_PCT = 15           # 低於此百分位另外提醒：極端低檔常是價值陷阱
MAX_PEAK = 1.5          # 目前獲利率 ÷ 5 年常態 的上限（超過視為循環高點）
MAX_NONOP = 0.5         # 近 4 季業外占稅前淨利上限
MAX_EST_M = 4           # 推估月數上限
MAX_OFF_HIGH = -0.25    # 距 52 週高點的下限
WARN_EST_ERR = 0.25     # 近 8 季推估誤差（占近 4 季 EPS）超過此值就提醒；全市場中位數約 12%
WARN_SPIKE = 2.0        # 單月營收達前 6 個月平均的幾倍就提醒
WARN_PLEDGE = 0.3       # 董監（含關係人）質押股數 ÷ 持股；市場常用的警戒線，沒有歷史資料可回測
WARN_CORE = 0.1     # 業外比平常多，墊高推估 EPS 一成以上才提醒
WARN_RIGHTS = 0.03  # 現金增資新股占現有股數


def gates(r):
    """排除層：回傳不通過的原因清單（空清單 = 通過）。"""
    why = []
    if r["industry"] in FIN_INDUSTRIES:
        why.append("金融業，營收無法推估獲利")
    if r["eps_est"] is None or r["eps_est"] <= 0:
        why.append("推估 EPS 為負")
    if r["value20"] < MIN_VALUE:
        why.append("成交值過低")
    if r.get("est_m") is not None and r["est_m"] > MAX_EST_M:
        why.append("季報落後，推估月數過多")
    if r.get("peak") is not None and r["peak"] > MAX_PEAK:
        why.append("獲利率遠高於 5 年常態，疑似循環高點")
    if r.get("nonop") is not None and r["nonop"] > MAX_NONOP:
        why.append("獲利過半來自業外")
    return why


def cheap(r):
    """便宜層：即時本益比不高於自身 5 年中位數。"""
    return r.get("pct") is not None and r["pct"] <= MAX_PCT


def confirm_fail(r):
    """確認層（必要條件）：回傳未達成的項目（空清單 = 通過）。"""
    miss = []
    if not (r.get("accel") is not None and r["accel"] > 0):
        miss.append("營收年增未加速")
    if not (r.get("off_high") is not None and r["off_high"] > MAX_OFF_HIGH):
        miss.append("距 52 週高點跌逾 25%")
    return miss


def signals(r):
    """加分訊號（不是必要條件，用來排序與判讀）。"""
    c = []
    if r.get("high3") == 1:
        c.append("近3月營收創高")
    if r.get("revision") is not None and r["revision"] > 0.05:
        c.append("EPS 上修逾 5%")
    if r.get("om_chg") is not None and r["om_chg"] > 0:
        c.append("營益率年增")
    if r.get("chip") is not None and r["chip"] > 0.02:
        c.append("法人近20日買超")
    return c


def warnings(r):
    """不排除、但要提醒的事項。
    法人／融資（2021–2026 回補完整後檢驗）：入選股中排除或降級法人賣超、加入排序，只有前 10 名微幅變好，
    前 20、30 名與逐年結果不一致；排除融資使用率高或融資大增的反而變差（強勢股本來就吸引融資）；
    全市場融資 20 日大減當半倉訊號也比年線濾網差。所以法人只當加分訊號／提醒，融資只在個股頁顯示。"""
    w = []
    if r.get("pct") is not None and r["pct"] < TRAP_PCT:
        w.append("本益比在歷史極低檔，留意獲利下修")
    if r["industry"] in UNSTABLE_INDUSTRIES:
        w.append("產業獲利率不穩定")
    if r.get("pb_pct") is not None and r["pb_pct"] > 80:
        w.append("股價淨值比在歷史高檔")
    if r.get("om_chg") is not None and r["om_chg"] < -0.02:
        w.append("營益率較去年同季下滑")
    if r.get("chip") is not None and r["chip"] < -0.05:
        w.append("法人近20日賣超")
    if r.get("est_err") is not None and r["est_err"] > WARN_EST_ERR:
        w.append(f"推估誤差大（近8季平均偏離 {r['est_err'] * 100:.0f}%）")
    if r.get("spike") is not None and r["spike"] >= WARN_SPIKE:
        w.append(f"單月營收暴增 {r['spike']:.1f} 倍，可能是一次性認列")
    if r.get("pledge") is not None and r["pledge"] >= WARN_PLEDGE:
        w.append(f"董監質押比 {r['pledge'] * 100:.0f}%")
    # 業外墊高、現金增資：只提醒，不影響入選與排名（拿來改本益比再選股，兩段回測都變差）
    if r.get("eps_core") is not None and r.get("eps_est") and r["eps_est"] > 0:
        if r["eps_core"] <= 0:
            w.append("近一年獲利主要靠業外波動")
        elif r["eps_est"] / r["eps_core"] - 1 >= WARN_CORE:
            w.append(f"業外收益比平常多，扣掉多的部分本益比約 {r['price'] / r['eps_core']:.1f} 倍")
    if r.get("rights") is not None and r["rights"] >= WARN_RIGHTS:
        pe = f"，增資後本益比約 {r['pe_est'] * (1 + r['rights']):.1f} 倍" if r.get("pe_est") else ""
        w.append(f"現金增資股數 +{r['rights'] * 100:.0f}%{pe}")
    return w


def status(r):
    """pass / unconfirmed（便宜但未確認）/ excluded（被排除層剔除）/ not_cheap。"""
    if gates(r):
        return "excluded"
    if not cheap(r):
        return "not_cheap"
    return "unconfirmed" if confirm_fail(r) else "pass"


def rank_key(r):
    """入選後的排序：先看營收是否創高，再看營收加速幅度。
    2026/12/10 測過營建（建案一次入帳）不用加速排序／排最後／直接排除，前 10、前 30 名兩段期間都變差：
    進前 10 名的營建股 75 次，3 個月超額平均 +11%、勝率 67%（2021–23、2024–26 都為正），所以維持原排序。"""
    return (-(r.get("high3") or 0), -(r.get("accel") or 0))


# 大盤濾網：加權指數跌破年線（240 日均線）時只持有半倉。
# 2021–2026 回測：前 10 名年化 37.8% → 36.4%，最大回檔 −25% → −16%；前 30 名 28.3% → 27.9%，−22% → −13%；
# 前後兩段的回檔都明顯縮小。觸發月份為 2022 年空頭與 2025 年 3–5 月。它是風險控制，不改變選股。
MARKET_MA = 240
REGIME_CASH = 0.5


def market_state(ix, D=None):
    """ix＝加權指數 {d, c}；回傳 D（預設最新）當天 (收盤, 年線, 是否在年線之上)。"""
    d, c = ix["d"], ix["c"]
    i = len(d) - 1 if D is None else max(j for j in range(len(d)) if d[j] <= D) if d and d[0] <= D else -1
    if i < MARKET_MA - 1:
        return None
    ma = sum(c[i - MARKET_MA + 1:i + 1]) / MARKET_MA
    return {"date": d[i], "close": c[i], "ma": round(ma, 2), "above": c[i] >= ma, "dist": round(c[i] / ma - 1, 4)}


TIERS = ((10, "首選"), (30, "次選"), (10 ** 9, "其餘入選"))


def tier(rank):
    """入選名次分段。2021–2026 回測（3 個月超額報酬，前段／後段）：
    1–10 名 +7.9%／+5.8%；11–30 名 +2.9%／0.0%；31 名以後 +1.1%／−0.8%。
    近兩年真正有優勢的只有前段，所以把名次分段標示出來。"""
    for i, (hi, _) in enumerate(TIERS):
        if rank <= hi:
            return i + 1
    return len(TIERS)


def old_score(r):
    y3 = r.get("yoy3") or 0
    return (60 * (1 - r["pct"] / 100) + 20 * min(max(-r["discount"], 0), 0.5) / 0.5
            + 20 * min(max(y3, 0), 0.5) / 0.5)


# ---- 回測用策略：輸入當月可交易母體，回傳排序後的清單 ----
def _pe_only(u):
    return sorted([r for r in u if r.get("pct") is not None and r["pct"] <= 30], key=lambda r: r["pct"])


def _old(u):
    out = [r for r in u if r.get("pct") is not None and r["pct"] <= 30
           and (r.get("yoy3") or 0) > 0 and r.get("revision") is not None and r["revision"] >= 0]
    return sorted(out, key=lambda r: -old_score(r))


def _current(u):
    return sorted([r for r in u if status(r) == "pass"], key=rank_key)


def _no_cheap(u):
    out = [r for r in u if not gates(r) and not confirm_fail(r)]
    return sorted(out, key=rank_key)


STRATEGIES = {
    "只看本益比低檔（百分位 ≤ 30）": _pe_only,
    "第一版分數（低檔＋營收成長）": _old,
    "成長估值篩選（現行三層規則）": _current,
    "對照：同規則但不要求便宜": _no_cheap,
}
