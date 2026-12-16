"""One-off test: can GitHub's runners reach the TWSE / TPEx sources the stockpe daily update uses?
Writes twse_test.json (status, size, rows, seconds per URL). Python stdlib only."""
import datetime as dt
import json
import time
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

tw = dt.datetime.utcnow() + dt.timedelta(hours=8)
day = tw.date()
if tw.hour < 15:                       # before today's official data: use the previous weekday
    day -= dt.timedelta(days=1)
while day.weekday() >= 5:
    day -= dt.timedelta(days=1)
prev = day - dt.timedelta(days=1)
while prev.weekday() >= 5:
    prev -= dt.timedelta(days=1)
d, p = day.strftime("%Y%m%d"), prev.strftime("%Y%m%d")
ds, ym = day.strftime("%Y/%m/%d"), day.strftime("%Y%m")
ts = int(time.time() * 1000)

URLS = {
    "TWSE OpenAPI STOCK_DAY_ALL": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
    "TPEx OpenAPI daily close": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
    "TWSE MI_INDEX (official close)": f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=ALLBUT0999&response=json",
    "TPEx otc (official close)": f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={ds}&type=EW&response=json",
    "TWSE mis realtime": f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=tse_2330.tw|otc_6488.tw&json=1&delay=0&_={ts}",
    "TWSE T86 (institutional)": f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json",
    "TPEx insti dailyTrade": f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?date={ds}&type=Daily&sect=EW&response=json",
    "TWSE MI_MARGN (margin, prev day)": f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={p}&selectType=ALL&response=json",
    "TPEx margin balance (prev day)": f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={prev.strftime('%Y/%m/%d')}&response=json",
    "TWSE FMTQIK (index volume)": f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ym}01&response=json",
    "TPEx index inx": f"https://www.tpex.org.tw/www/zh-tw/indexInfo/inx?date={day.strftime('%Y/%m')}/01&response=json",
    "TWSE MI_5MINS": f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_5MINS?date={d}&response=json",
    "TWSE OpenAPI t187ap11_L": "https://openapi.twse.com.tw/v1/opendata/t187ap11_L",
    "doc.twse report dates": "https://doc.twse.com.tw/server-java/t57sb01?step=1&colorchoice=1&co_id=2330&year=&seamon=&mtype=A&",
    "Yahoo ^TWII": "https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range=5d&interval=1d",
}


def rows(obj):
    """Largest list found in the JSON (rough count of data rows)."""
    if isinstance(obj, list):
        return max([len(obj)] + [rows(x) for x in obj[:3]])
    if isinstance(obj, dict):
        return max([0] + [rows(v) for v in obj.values()])
    return 0


out = {"run_at_taipei": tw.strftime("%Y-%m-%d %H:%M"), "date": d, "prev": p, "results": []}
for name, url in URLS.items():
    t0 = time.time()
    r = {"name": name}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as resp:
            b = resp.read()
            r["status"] = resp.status
        r["bytes"] = len(b)
        try:
            j = json.loads(b.decode("utf-8"))
            r["rows"] = rows(j)
            if isinstance(j, dict) and "stat" in j:
                r["stat"] = str(j["stat"])[:40]
        except ValueError:
            r["rows"] = None
            r["head"] = b[:80].decode("utf-8", "replace")
    except Exception as e:                       # noqa: BLE001 - report everything
        r["error"] = f"{type(e).__name__}: {e}"[:200]
    r["sec"] = round(time.time() - t0, 1)
    out["results"].append(r)
    print(json.dumps(r, ensure_ascii=False), flush=True)
    time.sleep(1)

with open("twse_test.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
