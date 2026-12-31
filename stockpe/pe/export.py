"""匯出靜態網站（Cloudflare Pages 用）：把網頁會用到的 /api/* 全部存成 JSON 檔，網頁原封不動照用。

- 輸出到雲端硬碟以外的資料夾（預設 %USERPROFILE%\\stockpe_site；不放 AppData：Claude 桌面版開的程式寫 AppData\\Local 會被導到它自己的虛擬資料夾，排程看不到）：約 450 MB、6,000 個檔，放雲端硬碟會每天整包同步。
- 網頁在靜態站上由 common.js 的 STATIC 模式把 /api/... 改讀 /data/...json（對照表見 common.js 的 staticUrl）。
- 盤中即時價 /api/live 由 Pages Function（cloud/functions/api/live.js）向證交所抓，不在這裡匯出。
- 自選清單在雲端存在每個人自己的瀏覽器（web/common.js，第一次以這裡匯出的清單當起點）；個股頁的「淨利率基準 近1季」只在本機有（雲端只匯出近 4 季，省一半空間）。
"""
import json
import os
import shutil
import time
from pathlib import Path

from . import ailine, calc, cheap, checkup, chips, db, flowcast, rules, volpace, watch, world

ROOT = db.ROOT
OUT = Path(os.environ.get("STOCKPE_SITE") or Path.home() / "stockpe_site")
PAGES = {"index.html": "cheap.html", "cheap.html": "cheap.html", "screen.html": "cheap.html",      # 舊網址：選股頁的「自訂條件」
         "stock.html": "stock.html", "backtest.html": "backtest.html", "chips.html": "chips.html", "world.html": "world.html",
         "privacy.html": "privacy.html"}


def _dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    s = obj if isinstance(obj, (bytes, str)) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    b = s.encode("utf-8") if isinstance(s, str) else s
    if path.exists() and path.stat().st_size == len(b) and path.read_bytes() == b:
        return 0                                  # 沒變就不重寫
    path.write_bytes(b)
    return 1


def run(con, out=None, log=print, pages_only=False, ai_only=False):
    out = Path(out or OUT)
    data = out / "data"
    t0 = time.time()
    if ai_only:
        # 開盤前排程用：只重寫 AI 合理價（今天的暫定值），其餘沿用上次完整匯出的檔案
        if not (out / "common.js").exists():
            log("  還沒有完整匯出過，先跑一次 export")
            return None
        a = ailine.compute(con)
        n = _dump(data / "ailine.json", a) if a else 0
        log(f"  只更新 AI 合理價：{'有變動' if n else '沒有變動'}（{a['latest']['d'] if a else '-'}）")
        return out
    # ---- 頁面與共用檔：STATIC 旗標寫進 common.js 開頭 ----
    for dst, src in PAGES.items():
        _dump(out / dst, (ROOT / "web" / src).read_bytes())
    # 沒有 404.html 時 Pages 會把找不到的網址都回首頁（200），網頁就分不出「這檔沒有資料」
    _dump(out / "404.html", "<!doctype html><meta charset=utf-8><title>找不到</title><p>找不到這個頁面</p>")
    json.loads((ROOT / "web" / "notes.json").read_text(encoding="utf-8"))      # 財報解讀是手寫檔：格式壞掉就在這裡停，不要傳上去
    for f in ("common.css", "kchart.js", "river.js", "notes.json"):
        _dump(out / f, (ROOT / "web" / f).read_bytes())
    _dump(out / "common.js", "const STATIC = true;\n" + (ROOT / "web" / "common.js").read_text(encoding="utf-8"))
    fn = ROOT / "cloud" / "functions"
    if fn.exists():
        shutil.copytree(fn, out / "functions", dirs_exist_ok=True)
    if pages_only:
        log(f"  只更新頁面與 Pages Function：{out}")
        return out
    # ---- 全站資料 ----
    n = 0
    cj = db.DATA_DIR / "cheap_mq4.json"
    n += _dump(data / "cheap.json", cj.read_bytes() if cj.exists() else cheap.get(con, 4))
    n += _dump(data / "track.json", cheap.track(con))
    n += _dump(data / "watch.json", {"items": watch.named(con), "editable": False})
    for mq in (4, 1):
        n += _dump(data / f"screen_{mq}.json", calc.screen(con, mq=mq))
    bt = db.DATA_DIR / "backtest.json"
    if bt.exists():
        n += _dump(data / "backtest.json", bt.read_bytes())
    n += _dump(data / "status.json", {
        "rev_month": con.execute("SELECT MAX(ym) FROM revenue").fetchone()[0],
        "rev_count": con.execute("SELECT COUNT(*) FROM revenue WHERE ym=(SELECT MAX(ym) FROM revenue)").fetchone()[0],
        "eps_q": con.execute("SELECT year, season, COUNT(*) FROM eps_cum GROUP BY year, season "
                             "ORDER BY year DESC, season DESC LIMIT 1").fetchone(),
        "price_date": con.execute("SELECT MAX(last_date) FROM price WHERE code NOT LIKE '^%' AND code NOT LIKE 'm:%'").fetchone()[0],
        "market": rules.market_state(db.get_price(con, "^TWII")),
        "exported": time.strftime("%Y-%m-%d %H:%M"),
        # 匯出時的資料庫版本：deploy.ps1 -SkipExport 用它判斷匯出資料夾是不是目前這份資料庫匯出的
        "db": "{gen}-{id}".format(**(db.version() or {"gen": 0, "id": None})),
    })
    for ix in ("TWII", "TWOII"):
        p = db.get_price(con, "^" + ix)
        if p["d"]:
            n += _dump(data / f"index_{ix}.json", {**p, "state": rules.market_state(p),
                                                  "pace": volpace.curve() if ix == "TWII" else None})
    a = ailine.compute(con)
    if a:
        n += _dump(data / "ailine.json", a)
    r = world.compute(con)
    if r:
        n += _dump(data / "world.json", r)
    r = chips.rotation(con)
    if r:
        n += _dump(data / "rotation.json", r)
    n += _dump(data / "checkup.json", checkup.all_(con))
    r = flowcast.get()
    if r:
        n += _dump(data / "flowcast.json", r)
    for d in (1, 5, 20):
        r = chips.ranking(con, d)
        if r:
            n += _dump(data / f"chipsrank_{d}.json", r)
    # 搜尋用的名單、盤中即時價用的上市／上櫃對照（Pages Function 讀）
    allst = con.execute("SELECT code, name, market FROM stocks ORDER BY code").fetchall()
    n += _dump(data / "names.json", [[c, nm] for c, nm, _ in allst])
    n += _dump(data / "markets.json", {c: m for c, _, m in allst})
    log(f"  全站資料完成（{time.time() - t0:.0f} 秒）")
    # ---- 個股：河流圖、法人／融資、同業 ----
    cdata = cheap.get(con, 4)
    codes = [c for (c,) in con.execute("SELECT code FROM price WHERE code NOT LIKE '^%' AND code NOT LIKE 'm:%' ORDER BY code")]
    for i, code in enumerate(codes):
        if len(code) != 4 or not code.isdigit():
            continue
        d = calc.stock_detail(con, code, mq=4)
        if d:
            n += _dump(data / "stock" / f"{code}.json", d)
        c = chips.stock_chips(con, code)
        if c:
            n += _dump(data / "chips" / f"{code}.json", c)
        p = cheap.peers(con, code, data=cdata)
        if p:
            n += _dump(data / "peers" / f"{code}.json", p)
        if i % 300 == 0:
            log(f"  個股 {i}/{len(codes)}（{time.time() - t0:.0f} 秒）")
    files = sum(1 for _ in out.rglob("*") if _.is_file())
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    log(f"  匯出完成：{out}｜{files} 個檔、{size / 1e6:.0f} MB，本次變動 {n} 個資料檔（{time.time() - t0:.0f} 秒）")
    return out
