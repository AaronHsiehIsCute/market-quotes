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

URLS = {}
for k in (1, 2, 3):
    URLS[f"TPEx otc (official close) #{k}"] = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={ds}&type=EW&response=json"
    URLS[f"TPEx OpenAPI daily close #{k}"] = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
URLS["TPEx otc csv"] = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={ds}&type=EW&response=csv"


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
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=150) as resp:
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
