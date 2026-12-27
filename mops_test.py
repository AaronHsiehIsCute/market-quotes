import re, html, time, json, sys
from concurrent.futures import ThreadPoolExecutor
import requests
B = "https://mopsov.twse.com.tw/"
UA = {"User-Agent": "Mozilla/5.0"}
AX = {"encodeURIComponent": "1", "firstin": "1", "off": "1"}
def req(name, method, path, **k):
    t = time.time()
    for n in (1, 2):
        try:
            r = requests.request(method, B + path, headers=UA, timeout=40, **k)
            return dict(name=name, status=r.status_code, bytes=len(r.content), sec=round(time.time() - t, 1), tries=n), r
        except Exception as e:
            err = type(e).__name__
            time.sleep(2)
    return dict(name=name, status=0, error=err, sec=round(time.time() - t, 1), tries=2), None
def report(c):
    o, r = req("report " + c, "GET", f"server-java/t164sb01?step=1&CO_ID={c}&SYEAR=2026&SSEASON=3&REPORT_ID=C")
    if r is not None:
        r.encoding = "cp950"
        t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", r.text)))
        o["rows"] = {k: bool(re.search(r"(?<!\d)" + k + r" [^\d(]", t)) for k in ("4000", "6900", "7000", "7950", "8610", "130X")}
        if not all(o["rows"].values()): o["head"] = t[:120]
    return o
def other(a):
    name, method, path, kw, want = a
    o, r = req(name, method, path, **kw)
    if r is not None:
        o["ok"] = r.content.startswith(b"%PDF") if want == "pdf" else want in r.content.decode("utf-8", "replace")
    return o
O = [("conference list", "POST", "mops/web/ajax_t100sb02_1", {"data": {**AX, "step": "1", "TYPEK": "sii", "year": "115", "month": "11", "co_id": "4938"}}, "493820261112M001"),
     ("announcements", "POST", "mops/web/ajax_t05st01", {"data": {**AX, "step": "1", "queryName": "co_id", "inpuType": "co_id", "TYPEK": "all", "isnew": "false", "co_id": "4938", "year": "115", "month": "11", "b_date": "", "e_date": ""}}, "4938"),
     ("slides pdf", "GET", "nas/STR/493820261112M001.pdf", {}, "pdf")]
C = "3661 2540 5209 6667 2607 4938 3044 6526 8415 3594 3706 2330 1232 3023 2606 6782 6605 8213 2707 1216".split()
t = time.time()
print("ip country", requests.get("https://ipinfo.io/country", timeout=15).text.strip())
for a in O: print("RESULT", json.dumps(other(a), ensure_ascii=False))
with ThreadPoolExecutor(2) as ex:
    for o in ex.map(report, C): print("RESULT", json.dumps(o, ensure_ascii=False))
print("TOTAL", round(time.time() - t), "s")