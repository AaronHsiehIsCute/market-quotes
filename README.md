# market-quotes

Recent daily closes of ten international market series (equity indexes, VIX, US 10-year yield, Brent, US dollar, USD/TWD),
refreshed on weekdays by GitHub Actions into `quotes.json`.

`at` is the fetch time (UTC). `series` maps each symbol to `[yyyymmdd, close]` pairs, oldest first.
