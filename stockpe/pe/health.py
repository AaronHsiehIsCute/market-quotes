"""每月健檢：檢查「方法還準不準」與資料有沒有默默停更；超過警示標準才在 GitHub 開 issue 通知使用者（GitHub 會寄信）。

和財報體檢（checkup.py，檢查個別公司）是兩回事。只讀資料庫，不改規則。標準是 2026/12/28 用歷史資料定的：
- 選股規則：近 12 個月相對可交易母體 < −8%（2021–2026 最差 −7.8%），或從相對高點落後 > 12%（最差 9.9%）。
  模擬：規則照常有效時一年約 12% 機率誤報；優勢完全消失時兩年內 64% 會抓到。
- 法人預報：六張名單近 12 週命中率比「隨便挑」平均多 < 20 個百分點（2023–2026 逐年考試最低 22.8、中位數 30.5）。
- AI 合理價：近 500 個交易日「低於合理價的程度」與之後 20 日報酬的相關 < 0
  （2019 年後第 5 百分位是 0.07；沒有預測力的 2010–2017 年有 58% 的時間小於 0）。
"""
import json
import math
import os
from datetime import date, datetime

import numpy as np

from . import ailine, backtest, cheap, db, flowcast, rules

REPO = "AaronHsiehIsCute/market-quotes"
OWNER = REPO.split("/")[0]
TITLE = "每月健檢：有項目變差"
REL12, RELDD = -0.08, -0.12
FLOW_EDGE, FLOW_WEEKS = 0.20, 12
AI_DAYS, AI_CORR = 500, 0.0
STALE = 14                  # 天；農曆年連假最長約 10 天


def _pct(x):
    return f"{x * 100:+.1f}%"


def rules_backtest(con, log):
    rows = backtest.build_rows(con, log=log)
    name = next(k for k, f in rules.STRATEGIES.items() if f is rules._current)
    s = next(x for x in backtest.strategies(rows) if x["name"] == name)
    rel = np.log(np.r_[1, s["curve"]] / np.r_[1, s["bench"]])
    r12 = math.exp(rel[-1] - rel[-13]) - 1
    dd = math.exp(rel[-1] - rel.max()) - 1
    return ("rules", "選股規則（重跑回測）", r12 >= REL12 and dd >= RELDD,
            f"近 12 個月（到 {s['dates'][-1]} 那次換股）比大盤平均 {_pct(r12)}，離相對高點 {_pct(dd)}；標準：不低於 {_pct(REL12)}、{_pct(RELDD)}")


def rules_live(con, log):
    """實際名單（data/history 每月最後一份快照）持有到下個月的報酬，對照可交易母體。"""
    snaps = {}
    for f in sorted(cheap.HIST.glob("*.json")):
        x = json.loads(f.read_text(encoding="utf-8"))
        snaps[x["asof"] // 100] = x
    snaps = [snaps[k] for k in sorted(snaps)][-13:]
    cache = {}

    def ret(c, a, b):
        if c not in cache:
            p = db.get_price(con, c)
            cache[c] = np.array(p["d"], dtype=np.int64), p["c"]
        d, v = cache[c]
        i, j = (int(np.searchsorted(d, x, side="right")) - 1 for x in (a, b))
        return v[j] / v[i] - 1 if i >= 0 and v[i] else None

    rel = []
    for a, b in zip(snaps, snaps[1:]):
        x, y = ([r for r in (ret(c, a["asof"], b["asof"]) for c in cs) if r is not None]
                for cs in ([r["code"] for r in a["pass"]], a["universe"]))
        if x and y:
            rel.append(math.log((1 + np.mean(x)) / (1 + np.mean(y))))
    n = len(rel)
    if n < 3:
        return "live", "選股規則（實際名單）", None, f"目前累積 {n} 個月，滿 3 個月才判斷"
    r = math.exp(sum(rel)) - 1
    return "live", "選股規則（實際名單）", r >= REL12, f"近 {n} 個月實際入選股比大盤平均 {_pct(r)}；標準：不低於 {_pct(REL12)}"


def flow(con, log):
    w = (flowcast.get() or {}).get("weeks", [])[-FLOW_WEEKS:]
    if len(w) < FLOW_WEEKS:
        return "flow", "法人動向預報", None, f"目前 {len(w)} 週，滿 {FLOW_WEEKS} 週才判斷"
    k = [(x[m][q], x[m]["base"][i]) for x in w for m in flowcast.MODES for i, q in enumerate(("buy", "stop")) if x[m][q][1]]
    hit, base = float(np.mean([a / b for (a, b), _ in k])), float(np.mean([b for _, b in k]))
    return ("flow", "法人動向預報", hit - base >= FLOW_EDGE,
            f"近 {len(w)} 週（到 {w[-1]['to']}）猜中 {hit:.0%}，隨便挑 {base:.0%}；標準：至少多 {FLOW_EDGE * 100:.0f} 個百分點")


def fair(con, log):
    r = ailine.compute(con)
    if not r:
        return "ai", "AI 合理價", False, "沒有國際行情資料"
    px = {}
    for k in (ailine.KEY + "^TWII", "^TWII"):
        p = db.get_price(con, k)
        px.update(zip(p["d"], p["c"]))
    v = [(px[d], f, lo) for d, f, lo in zip(r["d"], r["fair"], r["lo"]) if d in px]
    c, f, lo = np.array(v).T
    z = np.log(c / f) / np.log(f / lo)
    n = AI_DAYS
    k = float(np.corrcoef(-z[-n - 20:-20], c[-n:] / c[-n - 20:-20] - 1)[0, 1])
    return "ai", "AI 合理價", k >= AI_CORR, f"近 {n} 個交易日的預測力 {k:+.2f}（−1～1）；標準：不低於 {AI_CORR:.0f}"


def fresh(con, log):
    """每項資料的最新日期；抓取失敗時收盤更新只寫警告、不會失敗，所以在這裡把關。"""
    t = date.today()
    ago = lambda d: 9999 if not d else (t - datetime.strptime(str(d), "%Y%m%d").date()).days
    one = lambda q: (con.execute(q).fetchone() or [None])[0]
    bad = [f"{n}停在 {d or '（沒有資料）'}" for n, d in (
        ("股價", one("SELECT MAX(last_date) FROM price WHERE length(code)=4")), ("法人買賣超", one("SELECT MAX(date) FROM chips")),
        ("融資融券", one("SELECT MAX(date) FROM margin")), ("股利與分割核對", one("SELECT fetched_at FROM fetch_log WHERE key='events'")),
        ("AI 合理價的國際行情", (db.get_price(con, ailine.KEY + "^SOX")["d"] or [None])[-1]),
        ("法人動向預報", (flowcast.get() or {}).get("d"))) if ago(d) > STALE]
    nd = min((db.get_price(con, ailine.KEY + c)["d"] or [0])[-1] // 100 for c, *_ in ailine.MACRO)
    if nd < ailine.macro_due() and t.day not in (29, 30, 31):      # 公布日附近遇連假會晚幾天
        bad.append(f"國發會景氣資料停在 {nd}")
    # 月營收：每月 10 日截止；季報：法定期限後一週。大多數公司（1,500 家）要到齊
    m = t.year * 12 + t.month - 1 - (1 if t.day >= 13 else 2)
    ym = m // 12 * 100 + m % 12 + 1
    if one(f"SELECT COUNT(*) FROM revenue WHERE ym={ym}") < 1500:
        bad.append(f"{ym} 月營收沒到齊")
    md = t.month * 100 + t.day
    y, s = next(((t.year + dy, q) for lim, dy, q in ((1121, 0, 3), (821, 0, 2), (522, 0, 1), (407, -1, 4)) if md >= lim), (t.year - 1, 3))
    if one(f"SELECT COUNT(*) FROM eps_cum WHERE year={y} AND season={s}") < 1500:
        bad.append(f"{y}Q{s} 季報沒到齊")
    return "fresh", "資料更新", not bad, "；".join(bad) or "股價、法人、融資、股利、月營收、季報都是最新的"


def token(con, log):
    t = date.today()
    near = (2027, 11) <= (t.year, t.month) <= (2027, 12)
    return "token", "GitHub 權杖", not near, "約 2027 年 12 月到期" + ("，請重新產生並跑 cloud/timer/set_token.ps1，過期後準時更新會停" if near else "")


def run(con, log=print):
    """回傳 [(代號, 項目, True 正常／False 變差／None 資料還不夠, 說明)]。單項算不出來也算變差，才不會默默失效。"""
    out = []
    for f in (fresh, rules_backtest, rules_live, flow, fair, token):
        try:
            k, n, ok, msg = f(con, log)
            out.append((k, n, None if ok is None else bool(ok), msg))
        except Exception as e:
            out.append((f.__name__, f.__name__, False, f"健檢沒算成：{type(e).__name__}: {e}"))
    return out


def text(res):
    return "\n".join(f"{'—' if ok is None else '正常' if ok else '變差'}｜{n}：{m}" for _, n, ok, m in res)


def notify(res, log=print, test=False):
    """有變差的項目就開 issue（GitHub 寄信）；已經開著的 issue 提過的項目不重複通知。需要 GITHUB_TOKEN（Actions 內建）。"""
    import requests
    bad = [r for r in res if r[2] is False]
    if not bad and not test:
        log("全部正常，不通知")
        return
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json", "User-Agent": "stockpe"})
    api = f"https://api.github.com/repos/{REPO}/issues"

    def call(method, url, **kw):
        r = s.request(method, url, timeout=30, **kw)
        r.raise_for_status()
        return r.json()

    body = (f"@{OWNER}\n\n" + ("這是測試信，收到就代表通知正常，不用處理。\n\n" if test else "")
            + "| 狀態 | 項目 | 說明 |\n|---|---|---|\n"
            + "".join(f"| {'—' if ok is None else '正常' if ok else '**變差**'} | {n} | {m.replace('|', '/')} |\n" for _, n, ok, m in res)
            + ("" if test else "\n打開 Claude 說「看一下每月健檢」，再判斷是運氣還是規則失效。處理完把這個 issue 關掉；關掉前，同一個項目不會重複通知。\n"))
    mark = "".join(f"<!-- health:{k} -->" for k, *_ in bad)
    if test:
        i = call("POST", api, json={"title": "每月健檢：測試通知", "body": body})
        call("PATCH", i["url"], json={"state": "closed"})
        log(f"已送出測試通知：{i['html_url']}")
        return
    old = next((i for i in call("GET", api, params={"state": "open", "per_page": 100}) if i["title"] == TITLE), None)
    if not old:
        i = call("POST", api, json={"title": TITLE, "body": body + mark, "assignees": [OWNER]})
        log(f"已開 issue 通知：{i['html_url']}")
        return
    said = old["body"] + "".join(c["body"] for c in call("GET", old["comments_url"], params={"per_page": 100}))
    if all(f"<!-- health:{k} -->" in said for k, *_ in bad):
        log("都是已經通知過、還沒關掉的項目，不重複通知")
        return
    call("POST", old["comments_url"], json={"body": body + mark})
    log(f"已在原本的 issue 補充：{old['html_url']}")
