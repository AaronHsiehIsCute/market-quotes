"""本機網頁介面（只綁定 127.0.0.1）。每個頁面各自獨立，只透過 /api 取資料。"""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import ailine, calc, cheap, checkup, chips, db, flowcast, live, rules, volpace, watch, world

WEB = db.ROOT / "web"
LOCK = threading.Lock()      # 重算很吃 CPU，同時間只跑一份
PAGES = {"/": "cheap.html", "/cheap": "cheap.html", "/screen": "cheap.html",      # 舊網址：選股頁的「自訂條件」
         "/stock": "stock.html", "/backtest": "backtest.html", "/chips": "chips.html", "/world": "world.html",
         "/privacy": "privacy.html"}
STATIC = {"/common.css": "text/css; charset=utf-8", "/common.js": "application/javascript; charset=utf-8",
          "/kchart.js": "application/javascript; charset=utf-8", "/river.js": "application/javascript; charset=utf-8",
          "/notes.json": "application/json; charset=utf-8"}        # 財報解讀（Claude 寫的結論）


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype="application/json; charset=utf-8", status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        mq = 1 if q.get("mq", ["4"])[0] == "1" else 4
        try:
            if u.path in PAGES:
                return self._send((WEB / PAGES[u.path]).read_bytes(), "text/html; charset=utf-8")
            if u.path in STATIC:
                return self._send((WEB / u.path[1:]).read_bytes(), STATIC[u.path])
            if u.path == "/api/live":           # 盤中即時報價（只在記憶體，見 pe/live.py）
                return self._send(live.get(q.get("codes", [""])[0].split(",")))
            con = db.connect()
            try:
                if u.path == "/api/cheap":
                    f = db.DATA_DIR / "cheap_mq4.json"
                    if f.exists():              # 快取由 update 指令重建，直接回傳檔案
                        return self._send(f.read_bytes())
                    with LOCK:
                        return self._send(cheap.get(con, 4))
                if u.path == "/api/track":
                    return self._send(cheap.track(con))
                if u.path == "/api/watch":
                    return self._send({"items": watch.named(con), "editable": self._local()})
                if u.path == "/api/screen":
                    with LOCK:
                        return self._send(calc.screen(con, mq=mq))
                if u.path == "/api/backtest":
                    f = db.DATA_DIR / "backtest.json"
                    if f.exists():
                        return self._send(f.read_bytes())
                    return self._send({"error": "尚未執行回測：python stockpe.py backtest"}, status=404)
                if u.path == "/api/names":      # 搜尋欄下拉選單用的全部名單（前端自己篩）
                    return self._send([[c, n] for c, n in con.execute("SELECT code, name FROM stocks ORDER BY code")])
                if u.path == "/api/search":
                    s = q.get("q", [""])[0].strip()[:20]
                    rows = con.execute(
                        "SELECT code, name FROM stocks WHERE code=? OR name=? OR name LIKE ? "
                        "ORDER BY (code=?) DESC, (name=?) DESC, code LIMIT 8",
                        (s, s, f"%{s}%", s, s)).fetchall() if s else []
                    return self._send([{"code": c, "name": n} for c, n in rows])
                if u.path == "/api/status":
                    return self._send({
                        "rev_month": con.execute("SELECT MAX(ym) FROM revenue").fetchone()[0],
                        "rev_count": con.execute(
                            "SELECT COUNT(*) FROM revenue WHERE ym=(SELECT MAX(ym) FROM revenue)").fetchone()[0],
                        "eps_q": con.execute(
                            "SELECT year, season, COUNT(*) FROM eps_cum GROUP BY year, season "
                            "ORDER BY year DESC, season DESC LIMIT 1").fetchone(),
                        "price_date": con.execute("SELECT MAX(last_date) FROM price WHERE code NOT LIKE '^%' AND code NOT LIKE 'm:%'").fetchone()[0],
                        "market": rules.market_state(db.get_price(con, "^TWII")),
                    })
                m = re.fullmatch(r"/api/index/(TWII|TWOII)", u.path)
                if m:     # 加權指數／櫃買指數的開高低收與年線位置
                    p = db.get_price(con, "^" + m.group(1))
                    pace = volpace.curve() if m.group(1) == "TWII" else None
                    return self._send({**p, "state": rules.market_state(p), "pace": pace} if p["d"] else {"error": "尚無指數資料"},
                                      status=200 if p["d"] else 404)
                if u.path == "/api/ailine":     # 大盤 AI 合理價線
                    d = ailine.compute(con)
                    return self._send(d or {"error": "尚無國際行情資料"}, status=200 if d else 404)
                if u.path == "/api/world":         # 國際行情頁
                    d = world.compute(con)
                    return self._send(d or {"error": "尚無國際行情資料"}, status=200 if d else 404)
                if u.path == "/api/checkup":       # 財報體檢（入選股、自選股；程式自動產生）
                    return self._send(checkup.all_(con))
                if u.path == "/api/flowcast":      # 法人動向預報（收盤更新時算好的檔）
                    d = flowcast.get()
                    return self._send(d or {"error": "尚無預報"}, status=200 if d else 404)
                if u.path == "/api/rotation":      # 法人輪動四象限（產業／個股，近 20 日軌跡）
                    d = chips.rotation(con)
                    return self._send(d or {"error": "尚無法人資料"}, status=200 if d else 404)
                if u.path == "/api/chipsrank":     # 全市場法人買賣超排行
                    n = q.get("days", ["1"])[0]
                    d = chips.ranking(con, int(n) if n in ("1", "5", "20") else 1)
                    return self._send(d or {"error": "尚無法人資料"}, status=200 if d else 404)
                m = re.fullmatch(r"/api/chips/(\d{4})", u.path)
                if m:     # 三大法人、融資融券
                    d = chips.stock_chips(con, m.group(1))
                    return self._send(d or {"error": "not found"}, status=200 if d else 404)
                m = re.fullmatch(r"/api/peers/(\d{4})", u.path)
                if m:
                    d = cheap.peers(con, m.group(1))
                    return self._send(d or {"error": "not found"}, status=200 if d else 404)
                m = re.fullmatch(r"/api/stock/(\d{4})", u.path)
                if m:
                    d = calc.stock_detail(con, m.group(1), mq=mq)
                    return self._send(d or {"error": "not found"}, status=200 if d else 404)
            finally:
                con.close()
            self._send({"error": "not found"}, status=404)
        except Exception as e:  # noqa: BLE001  （對外分享時不洩漏內部錯誤訊息）
            print("ERROR", self.path, repr(e), flush=True)
            self._send({"error": "server error"}, status=500)

    def _local(self):
        """只有本機直接連線、或自己 Tailscale 私人網路裡的裝置可以修改自選清單。
        經 Cloudflare 通道進來的請求一定帶 Cf-Connecting-Ip（由 Cloudflare 加上，外人無法拿掉）；
        tailscale serve 轉進來的會帶 Tailscale-User-Login（同一個 Tailscale 帳號的裝置）。"""
        if self.headers.get("Cf-Connecting-Ip"):
            return False
        return not self.headers.get("X-Forwarded-For") or bool(self.headers.get("Tailscale-User-Login"))

    def do_POST(self):
        try:
            if urlparse(self.path).path != "/api/watch":
                return self._send({"error": "not found"}, status=404)
            # 要求 JSON：跨站表單無法送出這種請求，避免別的網站代為修改
            if not self._local() or "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._send({"error": "自選清單只能在本機修改"}, status=403)
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            body = json.loads(self.rfile.read(n) or b"{}")
            con = db.connect()
            try:
                fn = watch.add if body.get("action") == "add" else watch.remove
                code = fn(con, str(body.get("code", ""))[:20])
                if not code:
                    return self._send({"error": "找不到這檔股票"}, status=404)
                return self._send({"code": code, "items": watch.named(con), "editable": True})
            finally:
                con.close()
        except Exception as e:  # noqa: BLE001
            print("ERROR", self.path, repr(e), flush=True)
            self._send({"error": "server error"}, status=500)


def run(port=8765):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    chips.warm()
    print(f"本益比系統已啟動： http://localhost:{port}", flush=True)
    srv.serve_forever()
