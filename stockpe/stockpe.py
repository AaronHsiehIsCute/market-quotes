"""台股即時本益比系統 — 指令列入口。

  python stockpe.py update            完整更新（月營收、季報、全部股價）並重算篩選結果
  python stockpe.py update --quick    快速更新（只抓最新月營收 / 季報 / 最新收盤）
  python stockpe.py prices            更新股價、指數、AI 合理價並重算清單（收盤後 13:40 起就有當天收盤；14:30 後順便補月營收、季報）
  python stockpe.py cheap [-n 30]     「成長估值篩選」清單（三層規則：排除、便宜、確認）
  python stockpe.py watch [add|rm 代號…] 自選清單：不論是否入選都列出估值與卡關原因
  python stockpe.py backtest          重跑回測，檢驗規則與各指標的歷史表現
  python stockpe.py screen [-n 30]    只看本益比歷史百分位的篩選（第一版）
  python stockpe.py stock 2317        單一個股的即時本益比摘要
  python stockpe.py health            每月健檢：規則、預報、AI 合理價還準不準，資料有沒有停更（只讀）
  python stockpe.py checkup [代號…]   財報體檢：最新一季獲利變化拆解與異常
  python stockpe.py ai [--refresh]     大盤 AI 合理價線與近期各因素貢獻（只當參考）
  python stockpe.py serve             啟動網頁介面 http://localhost:8765
"""
import argparse
import os
import sys
import time
from datetime import datetime

for _st in (sys.stdout, sys.stderr):
    try:
        _st.reconfigure(errors="replace")
    except Exception:
        pass


ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))


def log(msg):
    print(msg, flush=True)
    if ON_GITHUB and "[警告]" in msg:       # GitHub 的執行紀錄要登入才看得到，摘要（annotations）是公開的
        print(f"::warning::{msg.strip()}", flush=True)


def cmd_update(a):
    from pe import db, fetch
    con = db.connect()
    log("[1/4] 月營收")
    n_rev, newest = fetch.update_revenue(con, log)
    log(f"  新增 {n_rev} 筆，最新營收月份 {newest}")
    log("[2/4] 季報 EPS")
    n_eps = fetch.update_eps(con, log)
    log(f"  新增 {n_eps} 筆")
    log("[3/4] 股價")
    if a.quick:
        fetch.update_prices_quick(con, log)
    else:
        msg = fetch.update_events(con, log)       # 先補分割與股利（整份核對），再補股價
        log(f"  股利與分割：{msg or '今天已核對過'}")
        fetch.update_prices_full(con, log)
    fetch.update_chips(con, log, refill_dealer=True)
    fetch.update_margin(con, log)
    fetch.update_index(con, log)
    fetch.update_insiders(con, log)
    try:                                    # 只當提醒用，失敗不影響更新
        log(f"  {fetch.update_rights(con, log) or '現金增資今天已查過'}")
    except Exception as e:
        con.rollback()
        log(f"  [警告] 現金增資這次沒抓到：{type(e).__name__}: {e}")
    # 每次最多查 60 家（約 2–3 分鐘）；回補沒完成前不加上限的話，每次更新都會多跑 40 分鐘
    fetch.update_report_dates(con, log, max_n=60)
    from pe import ailine, flowcast, volpace
    volpace.update(con, log)
    ailine.update(con, log)
    try:                                    # 實驗功能，失敗不影響收盤更新
        flowcast.update(con, log)
    except Exception as e:
        log(f"  [警告] 法人動向預報這次沒算成：{type(e).__name__}: {e}")
    log("[4/4] 重算篩選結果")
    from pe import calc, cheap
    for mq in (4, 1):
        rows = calc.screen(con, mq=mq, use_cache=False)
        log(f"  本益比篩選（淨利率基準=近{mq}季）：{len(rows)} 檔可計算")
    data = cheap.compute(con)
    log(f"  成長估值篩選：入選 {sum(1 for r in data['rows'] if r['status'] == 'pass')} 檔")
    run_checkup(con, data["rows"])
    log("完成。")


def cmd_prices(a):
    """只更新股價、指數、AI 合理價、近期法人與融資並重算清單。收盤後 13:40 起就能抓到當天收盤。"""
    from pe import db, fetch, ailine, calc, cheap, flowcast, volpace
    con = db.connect()
    if a.chips:
        days = fetch.tw_trading_days(con)
        if days and days[-1] == fetch.today_int():
            return chips_only(con)
        log("還沒有今天的收盤價，改跑完整更新")
    notes = []                              # 補資料各步驟的耗時與結果，GitHub 上寫進公開摘要
    log("[1/3] 最新收盤")
    fetch.update_prices_quick(con, log)
    # 股利與分割：每天只在傍晚後那次核對（約 1 分鐘），不拖慢收盤更新；要在算清單和法人預報之前
    hm = int(datetime.now().strftime("%H%M"))
    if hm >= 1800 or hm < 800:              # 備援有時拖到半夜才跑
        try:
            t0 = time.time()
            msg = fetch.update_events(con, log)
            if msg:
                log(f"  股利與分割：{msg}")
            notes.append(f"股利與分割 {time.time() - t0:.0f} 秒 {msg or '今天已核對過'}")
        except Exception as e:
            con.rollback()
            log(f"  [警告] 股利與分割這次沒補成：{type(e).__name__}: {e}")
    log("[2/3] 指數與 AI 合理價")
    fetch.update_index(con, log)
    volpace.update(con, log)
    ailine.update(con, log)
    log("  " + "\n  ".join(ailine.summary(con).splitlines()[:2]))
    # 法人、融資也順便補（每日排程只跑這個；缺的日子都補，當天還沒公布的先跳過）
    fetch.update_chips(con, log, days=10)
    fetch.update_margin(con, log, days=10)
    try:                                    # 實驗功能，失敗不影響收盤更新
        flowcast.update(con, log)
    except Exception as e:
        log(f"  [警告] 法人動向預報這次沒算成：{type(e).__name__}: {e}")
    # 月營收、季報、董監質押、財報公布日（E 標記）：13:40 那次趕時間不查，14:30 後（含晚上的備援）才補；
    # 平常只有幾個請求（約 30 秒），任何一項失敗都不影響收盤更新
    if hm >= 1430 or hm < 800:
        for name, job in (("月營收", lambda: "新增 {} 筆，最新月份 {}".format(*fetch.update_revenue(con, log, budget=120))),
                          ("季報", lambda: f"新增 {fetch.update_eps(con, log, budget=120)} 筆"),
                          ("新掛牌股價", lambda: fetch.update_new_prices(con, log)),
                          ("董監質押", lambda: fetch.update_insiders(con, log)),
                          ("現金增資", lambda: fetch.update_rights(con, log)),
                          ("財報公布日", lambda: fetch.update_report_dates(con, log, max_n=60, max_streak=2))):
            t0 = time.time()
            try:
                msg = job()
                if msg:
                    log(f"  {name}：{msg}")
                notes.append(f"{name} {time.time() - t0:.0f} 秒 {msg or 'ok'}")
            except Exception as e:
                con.rollback()
                log(f"  [警告] {name}這次沒補成：{type(e).__name__}: {e}")
    if ON_GITHUB and notes:
        print("::notice::" + "｜".join(notes), flush=True)
    log("[3/3] 重算篩選結果")
    for mq in (4, 1):
        calc.screen(con, mq=mq, use_cache=False)
    data = cheap.compute(con)
    log(f"  成長估值篩選：入選 {sum(1 for r in data['rows'] if r['status'] == 'pass')} 檔")
    if hm >= 1430 or hm < 800:              # 要用剛算好的入選名單，所以放最後
        run_checkup(con, data["rows"])
    log("完成。")


def chips_only(con):
    """只補三大法人（prices --chips）：股價、營收、估值 14:47 那次都有了，跳過，讓法人一公布就能上網。"""
    from pe import fetch, cheap, flowcast
    t0 = time.time()
    fetch.update_chips(con, log, days=10)
    try:
        flowcast.update(con, log)
    except Exception as e:
        log(f"  [警告] 法人動向預報這次沒算成：{type(e).__name__}: {e}")
    cheap.compute(con)                      # 清單的「法人近 20 日買超／賣超」
    log(f"法人更新完成（{time.time() - t0:.0f} 秒）。")


def cmd_wait(a):
    """等當天的法人或融資公布（GitHub 的 wait.yml 用）：公布了就在 GITHUB_OUTPUT 寫 ready=true。"""
    from pe import fetch
    t = fetch.wait_ready(a.what, a.until, log)
    name = {"chips": "三大法人", "margin": "融資融券"}[a.what]
    msg = f"{name}公布時間：" + "、".join(f"{k} {v}" for k, v in t.items()) if t else f"{name}今天沒等到"
    log(msg)
    if ON_GITHUB:
        print(f"::notice::{msg}", flush=True)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"ready={'true' if t else 'false'}\n")


def run_checkup(con, rows):
    """財報體檢：補入選股與自選股的最新一季財報與增資類公告。失敗不影響更新。"""
    from pe import checkup
    t0 = time.time()
    try:
        msg = checkup.update(con, checkup.targets(con, rows), log)
        log(f"  財報體檢：{msg or '沒有新的'}")
        if ON_GITHUB and msg:
            print(f"::notice::財報體檢 {time.time() - t0:.0f} 秒 {msg}", flush=True)
    except Exception as e:
        con.rollback()
        log(f"  [警告] 財報體檢這次沒做成：{type(e).__name__}: {e}")


def cmd_health(a):
    """每月健檢；--notify 有變差的項目就開 GitHub issue 通知（雲端用）。"""
    from pe import db, health
    res = health.run(db.connect(), lambda m: None)
    log(health.text(res))
    if ON_GITHUB:
        print("::notice::" + health.text(res).replace("\n", "%0A"), flush=True)
    if a.notify:
        health.notify(res, log, test=a.test)


def cmd_checkup(a):
    """印出體檢結果；不給代號＝入選股裡有標籤的。--fetch 先補抓。"""
    from pe import cheap, checkup, db
    con = db.connect()
    codes = a.codes or checkup.targets(con, cheap.get(con, 4)["rows"])
    if a.fetch:
        log(checkup.update(con, codes, log, budget=600) or "沒有新的")
    for c in codes:
        if a.codes or (checkup.judge(con, c) or {}).get("tag"):
            print(checkup.text(con, c))


def cmd_screen(a):
    from pe import db, calc
    rows = calc.screen(db.connect(), mq=a.mq)
    rows = calc.default_filter(rows, min_value=a.min_value, max_pct=a.max_pct)
    log(calc.format_table(rows[:a.n]))


def cmd_cheap(a):
    from pe import db, cheap
    con = db.connect()
    data = cheap.compute(con) if a.refresh else cheap.get(con)
    log(cheap.format_table(data, a.n, a.status))


def cmd_watch(a):
    from pe import db, cheap, watch
    con = db.connect()
    if a.action in ("add", "rm"):
        fn = watch.add if a.action == "add" else watch.remove
        for s in a.codes:
            code = fn(con, s)
            log(f"{'已加入' if a.action == 'add' else '已移除'} {code}" if code else f"找不到「{s}」")
        return
    log(cheap.format_watch(cheap.get(con), watch.named(con)))


def cmd_backtest(a):
    from pe import db, backtest
    log(backtest.format_report(backtest.run(db.connect(), log=log)))


def cmd_stock(a):
    from pe import db, calc
    log(calc.stock_summary(db.connect(), a.code, mq=a.mq))


def cmd_reportdates(a):
    """財報公布日（K 線、河流圖底下的 E 標記）；--full 全部公司重查。"""
    from pe import db, fetch
    fetch.update_report_dates(db.connect(), log, full=a.full, until=a.until)


def cmd_ai(a):
    from pe import db, ailine
    con = db.connect()
    if a.refresh:
        ailine.update(con, log)
    log(ailine.summary(con))


def cmd_export(a):
    from pe import db, export
    log("匯出靜態網站（Cloudflare Pages 用）")
    if export.run(db.connect(), a.out, log, pages_only=a.pages_only, ai_only=a.ai_only) is None:
        sys.exit(1)


def cmd_serve(a):
    from pe import server
    server.run(a.port)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("update"); u.add_argument("--quick", action="store_true"); u.set_defaults(f=cmd_update)
    pr = sub.add_parser("prices", help="只更新股價、指數、AI 合理價（收盤後 13:40 起）")
    pr.add_argument("--chips", action="store_true", help="只補三大法人並重算預報與提醒（今天的收盤價已經有了才行）"); pr.set_defaults(f=cmd_prices)
    wt = sub.add_parser("wait", help="等當天的法人或融資公布（GitHub 用）")
    wt.add_argument("what", choices=("chips", "margin")); wt.add_argument("--until", type=int, default=2359, help="最晚等到（HHMM）"); wt.set_defaults(f=cmd_wait)
    s = sub.add_parser("screen")
    s.add_argument("-n", type=int, default=30)
    s.add_argument("--mq", type=int, default=4, choices=(1, 4), help="淨利率基準：近幾季")
    s.add_argument("--min-value", type=float, default=20, help="20日均成交值下限（百萬元）")
    s.add_argument("--max-pct", type=float, default=30, help="本益比歷史百分位上限")
    s.set_defaults(f=cmd_screen)
    c = sub.add_parser("cheap")
    c.add_argument("-n", type=int, default=30)
    c.add_argument("--status", default="pass", choices=("pass", "momentum", "unconfirmed", "excluded"),
                   help="momentum＝成長動能（不要求便宜）")
    c.add_argument("--refresh", action="store_true", help="不用快取，重新計算")
    c.set_defaults(f=cmd_cheap)
    w = sub.add_parser("watch", help="自選清單")
    w.add_argument("action", nargs="?", default="list", choices=("list", "add", "rm"))
    w.add_argument("codes", nargs="*", help="代號或名稱")
    w.set_defaults(f=cmd_watch)
    he = sub.add_parser("health", help="每月健檢：方法還準不準、資料有沒有停更")
    he.add_argument("--notify", action="store_true", help="有變差的項目就開 GitHub issue（要有 GITHUB_TOKEN）")
    he.add_argument("--test", action="store_true", help="搭配 --notify：不管結果都送一則測試通知"); he.set_defaults(f=cmd_health)
    ck = sub.add_parser("checkup", help="財報體檢：拆解最新一季獲利變化並挑出異常")
    ck.add_argument("codes", nargs="*", help="代號；不給＝入選股與自選股裡有標籤的")
    ck.add_argument("--fetch", action="store_true", help="先補抓財報與公告（會寫資料庫）"); ck.set_defaults(f=cmd_checkup)
    b = sub.add_parser("backtest"); b.set_defaults(f=cmd_backtest)
    k = sub.add_parser("stock"); k.add_argument("code")
    k.add_argument("--mq", type=int, default=4, choices=(1, 4)); k.set_defaults(f=cmd_stock)
    ai = sub.add_parser("ai", help="大盤 AI 合理價線與近期各因素貢獻")
    ai.add_argument("--refresh", action="store_true", help="先重抓國際行情"); ai.set_defaults(f=cmd_ai)
    rd = sub.add_parser("reportdates", help="財報公布日（證交所電子書上傳日）")
    rd.add_argument("--until", type=int, help="到這個時間（HHMM）就停，例如 1320")
    rd.add_argument("--full", action="store_true", help="全部公司重查（第一次回補，約 1.5 小時）"); rd.set_defaults(f=cmd_reportdates)
    e = sub.add_parser("export", help="匯出靜態網站（Cloudflare Pages 用）")
    e.add_argument("--out", help="輸出資料夾（預設 %%LOCALAPPDATA%%/stockpe_site）"); e.add_argument("--pages-only", action="store_true", help="只更新網頁檔與 Pages Function（改了前端時用）")
    e.add_argument("--ai-only", action="store_true", help="只更新 AI 合理價（開盤前排程用）")
    e.set_defaults(f=cmd_export)
    v = sub.add_parser("serve"); v.add_argument("--port", type=int, default=8765); v.set_defaults(f=cmd_serve)
    a = p.parse_args()
    # 會寫資料庫的指令：先確認本機資料庫是最新版（另一台更新過、還沒同步過來就等），寫完版本號 +1（見 pe/db.py）
    writes = a.f in (cmd_update, cmd_prices, cmd_reportdates) or (a.f is cmd_ai and a.refresh) or (a.f is cmd_checkup and a.fetch)
    # 雲端主檔（GitHub release，見 pe/dbsync.py）：寫入前和雲端版對齊，寫完上傳
    if writes:
        from pe import db, dbsync
        db.write_guard(log)
        dbsync.before_write(log)
    a.f(a)
    if writes:
        db.mark_written(db.connect())
        dbsync.after_write(log)


if __name__ == "__main__":
    main()
