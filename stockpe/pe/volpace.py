"""盤中量能：照目前的累積成交金額，估今天收盤會是近 20 個交易日均量的百分之幾（只有加權指數）。

- 歷史：證交所「每 5 秒委託成交統計」（MI_5MINS）有每天盤中的累積成交金額，收盤後才查得到。每天留 5 分鐘一點，
  存 data/intraday_tse.json（不進資料庫）；缺的日子由 prices／update 補。
- 今天：證交所即時行情 getChartOhlcStatis 的 staticObj.tz（累積成交金額，元）。
- 估法：量集中在開盤和尾盤，不能按時間比例換算。改用近 20 日「到這個時刻通常已成交幾成」的平均（frac）：
  預估全日 ＝ 目前累積 ÷ frac；和近 20 日平均全日量比，就是百分比。收盤集合競價（13:25–13:30）已含在內。
- 回測（2026/5/18–12/15，只用當天以前的資料）：預估全日量誤差中位數／九成以內，09:15 為 7%／22%、10:00 為 5%／17%、
  11:00 為 4%／12%、12:00 為 3%／9%、13:00 為 2%／5%；10:00 預估偏離均量一成以上時，收盤真的在同一邊的有 96%。
  按時間比例換算的話 10:00 會高估一倍。
- 等級（頁面 common.js 的 VOL_LEVELS）：全日量 ÷ 前 20 日均量的分布為 10% 分位 0.74、中位數 0.94、80% 分位 1.09、95% 分位 1.29，
  所以訂 ≥130% 爆量、≥110% 出量、90–110% 正常、75–90% 偏少、<75% 量縮。
"""
import json
import time

from . import db, fetch

PATH = db.DATA_DIR / "intraday_tse.json"
GRID = [h * 100 + m for h in range(9, 14) for m in range(0, 60, 5) if 905 <= h * 100 + m <= 1330]
BASE = 20          # 近 1 個月
KEEP = 250


def load():
    try:
        return {int(k): v for k, v in json.loads(PATH.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}


def fetch_day(d):
    """某天各時刻的累積成交金額（百萬元），對應 GRID；抓不到回傳 None。"""
    r = fetch._request("GET", f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_5MINS?date={d}&response=json", tries=2)
    try:
        j = r.json()
        i = j["fields"].index("累積成交金額")
        at = {int(x[0][:2] + x[0][3:5]): int(x[i].replace(",", "")) for x in j["data"] if x[0][6:] == "00"}
        out = [at[t] for t in GRID]
        return out if out[-1] > 0 else None
    except (AttributeError, KeyError, ValueError, IndexError, TypeError):
        return None


def update(con, log=print, n=BASE + 5):
    """補最近 n 個交易日缺的盤中曲線。"""
    H = load()
    days = [d for d in db.get_price(con, "^TWII")["d"][-n:] if d not in H]
    bad = []
    for d in days:
        v = fetch_day(d)
        if v:
            H[d] = v
        else:
            bad.append(d)
        time.sleep(3)
    if len(days) > len(bad):
        PATH.write_text(json.dumps({str(d): H[d] for d in sorted(H)[-KEEP:]}, separators=(",", ":")), encoding="utf-8")
    if days:
        log(f"  盤中量能曲線補 {len(days) - len(bad)} 天" + (f"（{len(bad)} 天還沒有資料）" if bad else ""))


def curve(before=None):
    """近 20 日的基準：{d: 最後一天, n, t: 時刻, frac: 到該時刻通常已成交的比例, avg: 平均全日成交金額（億元）}。"""
    H = load()
    ds = [d for d in sorted(H) if before is None or d < before][-BASE:]
    if len(ds) < 10:
        return None
    frac = [sum(H[d][k] / H[d][-1] for d in ds) / len(ds) for k in range(len(GRID))]
    return {"d": ds[-1], "n": len(ds), "t": GRID, "frac": [round(x, 4) for x in frac],
            "avg": round(sum(H[d][-1] for d in ds) / len(ds) / 100, 1)}
