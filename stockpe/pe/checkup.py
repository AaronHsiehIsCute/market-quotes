"""財報體檢：入選股與自選股最新一季財報，自動拆開獲利變化並挑出異常。只當提醒，不影響入選與排名。

- 來源：公開資訊觀測站財報全文（iXBRL，用標準欄位名稱解析，不靠文字位置）與重大訊息標題（只留增資、可轉債、私募）。
- 原始數字存 reports 表（百萬元），判斷每次重算（judge），改門檻不用重抓。
- 個股頁：這一季還沒有 Claude 的解讀（web/notes.json）時，在同一個位置顯示體檢結果。
- 金融業的報表沒有營業毛利、營業利益，不體檢。
"""
import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from . import db, watch
from .fetch import _request, today_int

BASE = "https://mopsov.twse.com.tw/"
_TAG = re.compile(r"<ix:nonFraction ([^>]*)>([^<]*)</ix:nonFraction>")
_CTX = re.compile(r"From(\d{8})To(\d{8})|AsOf(\d{8})")
# 我們的欄位：XBRL 名稱（依序找第一個有的）
FLOW = {
    "rev": ("Revenue",), "gp": ("GrossProfit", "GrossProfitLossFromOperations"), "opex": ("OperatingExpense",),
    "op": ("ProfitLossFromOperatingActivities",), "nonop": ("NonoperatingIncomeAndExpenses",),
    "pbt": ("ProfitLossBeforeTax",), "tax": ("IncomeTaxExpenseContinuingOperations",), "ni": ("ProfitLoss",),
    "nci": ("ProfitLossAttributableToNoncontrollingInterests",), "parent": ("ProfitLossAttributableToOwnersOfParent",),
    "ocf": ("CashFlowsFromUsedInOperatingActivities",),
    # 業外裡不固定的項目
    "fv": ("GainsLossesOnFinancialAssetsOrLiabilitiesAtFairValueThroughProfitOrLoss_n",), "fx": ("ForeignExchangeGainsLosses_n",),
    "ppe": ("GainsLossesOnDisposalsOfPropertyPlantAndEquipment_n",), "inv": ("GainsLossesOnDisposalsOfInvestments_n",),
    "div": ("DividendIncome_n",)}
STOCK = {"stock": ("Inventories",), "assets": ("Assets",), "equity": ("EquityAttributableToOwnersOfParent",),
         "b1": ("ShorttermBorrowings",), "b2": ("CurrentCommercialPapersIssuedAndCurrentPortionOfNoncurrentCommercialPapersIssued",),
         "b3": ("LongtermBorrowings",), "b4": ("CurrentPortionOfLongtermBorrowings",),
         "b5": ("NoncurrentPortionOfNoncurrentBondsIssued",), "b6": ("CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued",)}
ONEOFF = {"fv": "評價利益", "fx": "匯兌利益", "ppe": "處分設備利益", "inv": "處分投資利益", "div": "股利收入"}
LOSS = {"fv": "評價損失", "fx": "匯兌損失", "ppe": "處分設備損失", "inv": "處分投資損失", "div": "股利"}
_NEWS = re.compile(r"現金增資|轉換公司債|私募")
_NEWS_X = re.compile(r"由本公司現金增資|現金增資\s*[A-Za-z]|(參與|認購|對).{0,20}現金增資(?!發行)|停止轉換|恢復轉換|修訂|異議期間|代收價款|^\s*(代|公告代|補充公告代|更正代)|子公司|限制員工|取得.{0,12}私募|投資.{0,12}私募")


# ---------- 抓資料 ----------
def parse(t, y, s):
    """財報 HTML → {"q": {欄位: [本季, 去年同季]}, "y": {…累計}, "b": {欄位: [期末, 去年底, 去年同期]}}，百萬元。"""
    v = {}
    for a, x in _TAG.findall(t):
        at = dict(re.findall(r'(\w+)="([^"]*)"', a))
        if _CTX.fullmatch(at.get("contextRef", "")):          # 有維度的（部門別、權益變動表）名稱比較長，不收
            x = float(x.replace(",", "").strip() or 0) * 10 ** int(at.get("scale") or 0) / 1e6
            v.setdefault((at.get("name", "").split(":")[-1], at["contextRef"]), -x if at.get("sign") == "-" else x)
    end = ("0331", "0630", "0930", "1231")[s - 1]
    qs = ("0101", "0401", "0701", "1001")[s - 1]
    pick = lambda names, ctx: next((round(v[n, c], 3) for n in names for c in ctx if (n, c) in v), None)
    span = lambda yy, st: [f"From{yy}{st}To{yy}{end}"]
    out = {"q": {}, "y": {}, "b": {}}
    for k, n in FLOW.items():
        for key, st in (("q", qs), ("y", "0101")):
            r = [pick(n, span(yy, st)) for yy in (y, y - 1)]
            if r[0] is not None or r[1] is not None:
                out[key][k] = r
    for k, n in STOCK.items():
        r = [pick(n, [f"AsOf{d}"]) for d in (f"{y}{end}", f"{y - 1}1231", f"{y - 1}{end}")]
        if any(x is not None for x in r):
            out["b"][k] = r
    return out if out["y"].get("parent") or out["y"].get("ni") else None


def fetch_report(code, y, s):
    for kind in ("C", "A"):                                   # 合併；沒有子公司的只有個別
        r = _request("GET", f"{BASE}server-java/t164sb01?step=1&CO_ID={code}&SYEAR={y}&SSEASON={s}&REPORT_ID={kind}", tries=2, timeout=60)
        if r is None:
            raise ConnectionError(code)
        d = parse(r.content.decode("cp950", "replace"), y, s)
        if d:
            return d
    return None


def _title(x):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x))).strip()


def _keep(title):
    return bool(_NEWS.search(title)) and not _NEWS_X.search(title)


def fetch_news(code, y):
    """一家公司一整年的重大訊息標題：[(日期, 標題)]，只留增資、可轉債、私募。查太快會回「查詢過於頻繁」，呼叫端每次間隔 3 秒。"""
    r = _request("POST", BASE + "mops/web/ajax_t05st01", tries=2, timeout=40, data={
        "encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1", "queryName": "co_id", "inpuType": "co_id", "TYPEK": "all",
        "isnew": "false", "co_id": code, "year": str(y - 1911), "month": "", "b_date": "", "e_date": ""})
    if r is None:
        raise ConnectionError(code)
    t = r.content.decode("utf-8", "replace")
    if "Overrun" in t:
        raise ConnectionError("查詢過於頻繁")
    if code not in t and "查無" not in t:
        raise ValueError("重大訊息頁面格式不同")
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        c = [_title(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(c) >= 5 and c[0] == code and re.fullmatch(r"\d+/\d+/\d+", c[2]) and _keep(c[4]):
            a, b, d = map(int, c[2].split("/"))
            out.append(((a + 1911) * 10000 + b * 100 + d, c[4]))
    return out


def fetch_today():
    """全市場最近一天的重大訊息（上市、上櫃各一個請求）：[(代號, 日期, 標題)]。"""
    out = []
    for u in ("https://openapi.twse.com.tw/v1/opendata/t187ap04_L", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"):
        r = _request("GET", u, tries=2, timeout=40)
        for x in (r.json() if r is not None and r.status_code == 200 else []):
            x = {k.strip(): v for k, v in x.items()}
            title = _title(x.get("主旨", ""))
            if _keep(title):
                out.append((x.get("公司代號") or x.get("SecuritiesCompanyCode"), int(x["發言日期"]) + 19110000, title))
    return out


def targets(con, rows):
    """入選股＋自選股。"""
    a = [r["code"] for r in sorted((r for r in rows if r["status"] == "pass"), key=lambda r: r["rank"])]
    return list(dict.fromkeys(a + [x["code"] for x in watch.load()]))


def last_q(con, code):
    return con.execute("SELECT year, season FROM eps_cum WHERE code=? ORDER BY year DESC, season DESC LIMIT 1", (code,)).fetchone()


def update(con, codes, log=print, budget=150):
    """補還沒抓的最新一季財報與增資類公告；時間到或抓不到的下次再補。
    公告每天看全市場當日的（2 個請求），每家另外每 7 天查一次整年的，補漏掉的日子。"""
    t0, today = time.time(), date.today()
    late = lambda: time.time() - t0 > budget
    reps = []
    for c in codes:
        q = last_q(con, c)
        for y, s in ([q] + ([(q[0], 3)] if q[1] == 4 else [])) if q else []:     # 第 4 季要用全年減前三季
            if not con.execute("SELECT 1 FROM reports WHERE code=? AND year=? AND season=?", (c, y, s)).fetchone():
                reps.append((c, y, s))
    old = int((today - timedelta(days=6)).strftime("%Y%m%d"))
    seen = {c: (db.log_get(con, f"news:{c}") or (0,))[0] for c in codes}
    news = sorted((c for c in codes if seen[c] < old), key=lambda c: seen[c])     # 最久沒查的先查
    daily = (db.log_get(con, "news") or (0,))[0] < today_int()
    if not (reps or news or daily):
        return None

    def rep(j):
        try:
            return None if late() else fetch_report(*j)
        except Exception:
            return None

    def slow():                                               # 公告查詢有頻率限制：一條連線、間隔 3 秒，被擋就停
        got = {}
        for c in news:
            if late():
                break
            try:
                got[c] = [x for y in ([today.year - 1] if today.month <= 4 else []) + [today.year] for x in (time.sleep(3), fetch_news(c, y))[1]]
            except Exception:
                break
        return got
    nr = nn = 0
    put = lambda c, d, t: con.execute("INSERT OR IGNORE INTO news(code,date,title) VALUES(?,?,?)", (c, d, t)).rowcount
    with ThreadPoolExecutor(1) as e1, ThreadPoolExecutor(2) as ex:                # 財報同時最多兩條連線
        sl = e1.submit(slow)
        miss = 0
        for i in range(0, len(reps), 8):
            for j, got in zip(reps[i:i + 8], ex.map(rep, reps[i:i + 8])):
                miss = 0 if got else miss + 1
                if got:
                    con.execute("INSERT OR REPLACE INTO reports(code,year,season,at,data) VALUES(?,?,?,?,?)",
                                (*j, today_int(), json.dumps(got, separators=(",", ":"))))
                    nr += 1
            con.commit()
            if miss >= 6 or late():
                break
        got = sl.result()
    for c, rows in got.items():
        nn += sum(put(c, d, t) for d, t in rows)
        db.log_put(con, f"news:{c}", today_int(), len(rows), True)
    if daily:
        try:
            nn += sum(put(*x) for x in fetch_today() if x[0] in seen)
            db.log_put(con, "news", today_int(), 0, True)
        except Exception as e:
            log(f"  [警告] 當日重大訊息沒抓到：{type(e).__name__}")
    con.commit()
    left = [f"{n} {a}" for n, a in ((len(reps) - nr, "份財報"), (len(news) - len(got), "家公告")) if n]
    return f"財報 {nr} 份、增資類公告 {nn} 則" + (f"；還差 {'、'.join(left)}，下次再補" if left else "")


# ---------- 判斷 ----------
def _quarter(con, code, y, s):
    row = con.execute("SELECT data FROM reports WHERE code=? AND year=? AND season=?", (code, y, s)).fetchone()
    if not row:
        return None
    d = json.loads(row[0])
    if s == 4:
        p = _quarter(con, code, y, 3)
        if not p:
            return None
        d["q"] = {}
        for k, a in d["y"].items():
            b = p["y"].get(k) or [None, None]
            # 細項前三季沒列＝當時是 0；主要科目一定都有
            d["q"][k] = [None if x is None else round(x - (z or 0), 3) for x, z in zip(a, b)]
    return d


def judge(con, code, lq=None):
    """一檔的體檢結果；還沒有最新一季財報、或報表格式不同（金融業）回傳 None。"""
    lq = lq or last_q(con, code)
    d = lq and _quarter(con, code, *lq)
    if not d:
        return None
    y, s = lq
    for k in ("q", "y"):                                      # 沒有子公司的個別財報沒有「歸屬母公司」這一列
        if "parent" not in d[k] and "ni" in d[k]:
            d[k]["parent"] = d[k]["ni"]
    q = {k: [x or 0 for x in v] for k, v in d["q"].items()}
    if any(k not in q for k in ("rev", "gp", "op", "pbt", "parent")) or q["rev"][0] <= 0 or q["rev"][1] <= 0:
        return None
    g = lambda k: q.get(k, [0, 0])
    rev, gp, opex, op, nonop, pbt, tax, ni, nci, par = (g(k) for k in ("rev", "gp", "opex", "op", "nonop", "pbt", "tax", "ni", "nci", "parent"))
    gm = [gp[i] / rev[i] for i in (0, 1)]
    dl = lambda a: a[0] - a[1]
    big = max(abs(par[0]), abs(par[1])) < 1000

    def yi(v, sign=False):                                    # 百萬元 → 億元文字
        x = abs(v) / 100
        t = f"{x:,.{2 if big and x < 10 else 1 if x < 1000 else 0}f}"
        return t if not re.search("[1-9]", t) else ("−" if v < 0 else "+" if sign else "") + t
    up_ = lambda r: f"年增 {r:.0%}" if r < 3 else f"是去年同期的 {r + 1:.1f} 倍"
    pc = lambda r: f"{'增' if r >= 0 else '減'} {abs(r):.0%}"
    # 淨利變化拆解：各項相加＝母公司淨利的變化
    br = [["營收增減", dl(rev) * gm[1]], ["毛利率變化", (gm[0] - gm[1]) * rev[0]], ["營業費用", -dl(opex)],
          ["業外", dl(nonop)], ["稅", -dl(tax)], ["少數股東", -dl(nci)]]
    rest = dl(par) - sum(v for _, v in br)
    if abs(rest) > 0.02 * max(abs(par[0]), abs(par[1]), 1):
        br.append(["其他", rest])
    base = max(abs(par[0]), abs(par[1]), 1)
    grow = lambda a: a[0] / a[1] - 1 if a[1] > 0 else None
    gop, gpar, grev = grow(op), grow(par), grow(rev)
    pts = []                                                  # (嚴重度, 短標籤, 說明, 出處)
    add = lambda sev, tag, text, src: pts.append((sev, tag, text, src))
    # 1. 本業和淨利方向不一致
    if gop is not None and gpar is not None and op[0] > 0:
        worse = dl(par) < dl(op)
        why = "、".join(f"{k} {yi(v, True)} 億元" for k, v in sorted(br[3:6], key=lambda x: x[1] if worse else -x[1])[:2]
                       if (v < 0) == worse and abs(v) > 0.05 * base)
        # 營業利益多賺的，扣掉正常的稅後應該有七八成留給母公司；留不到 45% 才算異常
        if why and (gop >= 0.1 and dl(par) < 0.45 * dl(op) or gop >= 0 and gpar <= -0.1):
            add(3 + min(gop - gpar, 3), "本業增、淨利沒跟上" if gpar < 0.05 else "淨利增幅遠不如本業",
                f"營業利益年{pc(gop)}，母公司淨利年{pc(gpar)}；差在{why}", "損益表")
        elif why and gop < 0 and gpar > 0.05:
            add(3 + min(gpar - gop, 3), "本業衰退，淨利卻增加", f"營業利益年{pc(gop)}，母公司淨利卻年{pc(gpar)}；差在{why}", "損益表")
    if par[0] < 0:
        add(5, "本季虧損", f"本季母公司虧損 {yi(abs(par[0]))} 億元", "損益表")
    # 2. 少數股東
    sh = [nci[i] / ni[i] if ni[i] > 0 else None for i in (0, 1)]
    if sh[0] is not None and sh[0] >= 0.2 and (sh[1] is None or sh[0] - sh[1] >= 0.1):
        add(2 + sh[0] * 3, "少數股東分走較多獲利", f"少數股東分走 {sh[0]:.0%} 的獲利" + (f"（去年同季 {max(sh[1], 0):.0%}）" if sh[1] is not None else ""), "損益表")
    # 3. 不固定的業外：本季或今年累計，占稅前淨利一成以上
    yy = {k: [x or 0 for x in v] for k, v in d["y"].items()}
    best = None
    for lab, src in (("本季", q), ("今年累計", yy) if s < 4 else ("全年", yy)):
        p0 = (src.get("pbt") or [0])[0]
        it = [(k, src[k][0]) for k in ONEOFF if k in src and p0 > 0 and abs(src[k][0]) >= 0.1 * p0]
        net = sum(v for _, v in it)
        if it and (best is None or abs(net) / p0 > best[0] + 0.03):
            best = (abs(net) / p0, lab, it, net, p0)
    if best:
        r, lab, it, net, p0 = best
        it.sort(key=lambda x: -abs(x[1]))
        txt = "、".join(f"{(ONEOFF if v > 0 else LOSS)[k]} {yi(abs(v))} 億元" for k, v in it)
        if net > 0 and r >= 0.1:
            add(1 + r * 6, f"獲利有 {min(r, 9.99):.0%} 來自不固定業外", f"{lab}{txt}，合計占稅前獲利 {r:.0%}，不一定每季都有", "業外明細")
        elif net < 0 and r >= 0.1:
            add(0.8 + min(r, 1) * 3, "業外損失壓低獲利", f"{lab}{txt}，合計壓低稅前獲利 {r / (1 + r):.0%}", "業外明細")
    # 4. 稅率
    if pbt[0] > 0 and pbt[1] > 0:
        tr = [tax[i] / pbt[i] for i in (0, 1)]
        if abs(tr[0] - tr[1]) >= 0.1 and min(tr) >= 0 and max(tr) <= 0.6:
            add(1 + abs(tr[0] - tr[1]) * 5, "稅率變動大", f"稅率 {tr[0]:.0%}，去年同季 {tr[1]:.0%}", "損益表")
    # 5. 毛利率
    hist = con.execute("SELECT year, season, rev, gp, ni FROM fin_cum WHERE code=? AND year>=? ORDER BY year, season", (code, y - 2)).fetchall()
    cum = {(a, b): r for a, b, *r in hist}
    sq = {}
    for (a, b), r in cum.items():
        pr = cum.get((a, b - 1)) if b > 1 else [0, 0, 0]
        if pr and None not in r and None not in pr:
            sq[a * 4 + b - 1] = [m - n for m, n in zip(r, pr)]
    k0 = y * 4 + s - 1
    gms = []
    while k0 - len(gms) in sq and sq[k0 - len(gms)][0] > 0 and len(gms) < 8:
        x = sq[k0 - len(gms)]
        gms.append(x[1] / x[0])
    down = 0
    while down + 1 < len(gms) and gms[down] < gms[down + 1] - 0.001:
        down += 1
    dg = gm[0] - gm[1]
    if down >= 3 and gms[down] - gms[0] >= 0.02:
        add(1.5 + (gms[down] - gms[0]) * 12, f"毛利率連 {down} 季下降", f"毛利率連 {down} 季下降：{gms[down]:.1%} → {gms[0]:.1%}", "損益表")
    elif abs(dg) >= 0.03:
        lead = dg > 0 and br[1][1] > max(br[0][1], 0) and dl(par) > 0      # 獲利成長主要來自毛利率
        add((1.5 if dg < 0 else 0.7) + min(abs(dg) * 12, 3), "毛利率大降" if dg < 0 else "獲利靠毛利率大升" if lead else None,
            f"毛利率 {gm[0]:.1%}，去年同季 {gm[1]:.1%}" + ("；這次獲利成長主要靠它" if lead else ""), "損益表")
    if op[0] > 0 and gm[0] >= 0.12 and rev[0] * 0.01 / op[0] >= 0.14:
        add(1.2 + rev[0] * 0.01 / op[0], "獲利薄，本益比容易失準", f"營業利益率只有 {op[0] / rev[0]:.1%}：毛利率差 1 個百分點，營業利益就差 {rev[0] * 0.01 / op[0]:.0%}", "損益表")
    # 6. 單季獲利集中
    l4 = [sq[k0 - i][2] for i in range(4) if k0 - i in sq]
    if len(l4) == 4 and sum(l4) > 0 and max(l4) / sum(l4) >= 0.6:
        i = l4.index(max(l4))
        kk = k0 - i
        add(2 + max(l4) / sum(l4), "獲利集中在一季", f"近四季獲利{'幾乎全部' if max(l4) / sum(l4) >= 0.95 else f'有 {max(l4) / sum(l4):.0%} '}來自 {kk // 4}Q{kk % 4 + 1} 一季", "損益表")
    # 7. 存貨、借款、現金流
    b = {k: [x or 0 for x in v] for k, v in d["b"].items()}
    eq = b.get("equity", [0, 0, 0])
    st = b.get("stock")
    if st and st[2] > 0 and st[0] >= 0.1 * b.get("assets", [1e18])[0]:
        gi = st[0] / st[2] - 1
        if gi >= 0.3 and gi - grev >= 0.3:
            add(1 + min(gi - grev, 3), "存貨增加比營收快", f"存貨 {yi(st[0])} 億元，{up_(gi)}；同期營收年{pc(grev)}", "資產負債表")
    debt = [sum(b[k][i] for k in b if k[0] == "b" and k[1:].isdigit()) for i in (0, 1, 2)]
    if eq[0] > 0 and debt[0] >= 0.2 * eq[0]:
        gd = debt[0] / debt[2] - 1 if debt[2] > 0 else None
        if gd is None or gd >= 0.5:
            add(1 + min(gd or 1, 3) * 0.5 + min(debt[0] / eq[0], 3) * 0.5, "借款大增",
                f"借款 {yi(debt[0])} 億元" + (f"，{up_(gd)}" if gd is not None else "，去年同期沒有借款") + f"，是股東權益的 {debt[0] / eq[0]:.1f} 倍", "資產負債表")
        elif debt[0] >= 2 * eq[0]:
            add(1 + min(debt[0] / eq[0], 5) * 0.4, "借款偏高", f"借款 {yi(debt[0])} 億元，是股東權益的 {debt[0] / eq[0]:.1f} 倍", "資產負債表")
    ocf, yp = (yy.get("ocf") or [None])[0], (yy.get("parent") or [0])[0]
    if ocf is not None and ocf < 0 < yp and -ocf >= 0.3 * yp:
        add(1 + min(-ocf / yp, 5) * 0.3, "帳上賺錢、現金流出", f"{'全年' if s == 4 else '今年累計'}營業現金流出 {yi(-ocf)} 億元，同期母公司淨利 {yi(yp)} 億元", "現金流量表")
    # 8. 增資、可轉債公告（近 120 天，每類只留最新一則）
    since = int((date.today() - timedelta(days=120)).strftime("%Y%m%d"))
    seen = set()
    for dt, title in con.execute("SELECT date, title FROM news WHERE code=? AND date>=? ORDER BY date DESC, rowid DESC", (code, since)):
        if not _keep(title):                                  # 規則改過之後，以前存的也照新規則
            continue
        k = "可轉債" if "轉換公司債" in title else "私募" if "私募" in title else "現金增資"
        if k in seen:
            continue
        seen.add(k)
        short = re.sub(r"^(公告)?(本公司)?", "", title)
        done = re.search(r"收足|轉換發行新股|募集完成|募集完畢|上市買賣|掛牌|轉換價格|到期|賣回|贖回|買回|註銷|終止", title)
        add(1.1 if done else 4, None if done else f"公告{k}", f"{dt // 100 % 100}/{dt % 100} 公告：{short[:60]}{'…' if len(short) > 60 else ''}", "重大訊息")
    pts.sort(key=lambda x: -x[0])
    # 一句結論：淨利變化＋主要原因
    up = dl(par) >= 0
    top = [k for k, v in sorted(br, key=lambda x: -x[1] if up else x[1])[:2] if (v > 0) == up and abs(v) >= 0.25 * max(abs(dl(par)), 1e-9)]
    name = {"營收增減": "營收成長" if up else "營收下滑", "毛利率變化": "毛利率上升" if up else "毛利率下降", "營業費用": "費用減少" if up else "費用增加",
            "業外": "業外收益增加" if up else "業外收益減少", "稅": "稅變少" if up else "稅變多", "少數股東": "少數股東分走較少" if up else "少數股東分走更多", "其他": "其他項目"}
    chg = "虧損" if par[0] < 0 else "由虧轉盈" if par[1] <= 0 else "和去年同季差不多" if abs(gpar) < 0.03 else f"年{pc(gpar)}"
    head = f"母公司淨利 {yi(par[0])} 億元，{chg}" + (f"，主要是{'、'.join(name[k] for k in top)}" if top and "差不多" not in chg else "") + "。"
    if not pts and (gpar is None or gpar > -0.1):
        head += "沒有看到明顯異常。"
    u = {1: (y, 814), 2: (y, 1114), 3: (y + 1, 331), 4: (y + 1, 515)}[s]
    return {"q": f"{y}Q{s}", "until": u[0] * 10000 + u[1], "head": head, "br": [[k, yi(v, True)] for k, v in br],
            "pts": [[t, sr] for _, _, t, sr in pts[:4]], "tag": next((t for sv, t, _, _ in pts if t and sv >= 2), f"淨利年{pc(gpar)}" if gpar is not None and gpar <= -0.2 else None),
            "tags": [t for _, t, _, _ in pts if t]}


def all_(con):
    """代號 → 體檢結果（網頁用，/api/checkup）。只有最新一季已抓到的才有。"""
    out = {}
    for (c,) in con.execute("SELECT DISTINCT code FROM reports ORDER BY code"):
        r = judge(con, c)
        if r:
            out[c] = r
    return out


def text(con, code):
    r = judge(con, code)
    nm = (con.execute("SELECT name FROM stocks WHERE code=?", (code,)).fetchone() or [""])[0]
    if not r:
        return f"{code} {nm}：沒有體檢結果（最新一季財報還沒抓到，或金融業）"
    return "\n".join([f"{code} {nm} {r['q']}　{r['head']}", "  淨利變化（億元，和去年同季比）：" + "、".join(f"{k} {v}" for k, v in r["br"])]
                     + [f"  ・{t}（{s}）" for t, s in r["pts"]])
