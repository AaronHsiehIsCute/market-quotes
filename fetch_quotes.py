"""Fetch recent daily closes of a few international market series and write quotes.json.

Run by GitHub Actions on weekdays (see .github/workflows/quotes.yml). Standard library only.
Nothing is written when any series is missing, so readers keep the last complete file and can
tell from "at" how old it is.
"""
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

# (symbol, hours added to UTC to get the trading date). Futures and currency bars are stamped at local
# midnight, so the summer-time offset is used all year: it gives the right date in both seasons.
SERIES = [("^SOX", -4), ("^IXIC", -4), ("^GSPC", -4), ("^VIX", -4), ("^TNX", -4), ("BZ=F", -4), ("DX-Y.NYB", -4),
          ("TWD=X", 1), ("^KS11", 0), ("^N225", 0)]
URL = "https://query1.finance.yahoo.com/v8/finance/spark?symbols={}&range=10d&interval=1d"
OUT = Path(__file__).with_name("quotes.json")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    err = None
    for k in range(3):
        if k:
            time.sleep(20 * k)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
            if e.code == 429:      # rate limited: stop, the next scheduled run tries again
                break
        except (OSError, ValueError) as e:
            err = str(e)
    sys.exit(f"fetch failed: {err}")


def main():
    raw = get(URL.format(",".join(quote(s) for s, _ in SERIES)))
    out = {}
    for sym, off in SERIES:
        s = raw.get(sym) or {}
        bars = {}
        for ts, c in zip(s.get("timestamp") or [], s.get("close") or []):
            if c and c > 0:
                d = datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=off)
                if d.weekday() < 5:        # weekend bars are partial Sunday-evening sessions
                    bars[int(d.strftime("%Y%m%d"))] = round(c, 4)
        if not bars:
            sys.exit(f"no data for {sym}")
        out[sym] = [[d, bars[d]] for d in sorted(bars)]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    OUT.write_text(json.dumps({"at": now, "series": out}, indent=1) + "\n", encoding="utf-8")
    print(now, {s: v[-1] for s, v in out.items()})


if __name__ == "__main__":
    main()
