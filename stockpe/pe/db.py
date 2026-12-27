"""SQLite 儲存層。所有日期以整數 yyyymmdd、月份以整數 yyyymm（西元）表示。"""
import json
import os
import socket
import sqlite3
import time
import uuid
import zlib
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "stockpe.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks(
  code TEXT PRIMARY KEY, name TEXT, industry TEXT, market TEXT);
CREATE TABLE IF NOT EXISTS revenue(
  code TEXT, ym INTEGER, revenue REAL, first_seen INTEGER,
  PRIMARY KEY(code, ym)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS eps_cum(
  code TEXT, year INTEGER, season INTEGER, eps REAL, first_seen INTEGER,
  PRIMARY KEY(code, year, season)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS price(
  code TEXT PRIMARY KEY, last_date INTEGER, data BLOB);
CREATE TABLE IF NOT EXISTS fin_cum(
  code TEXT, year INTEGER, season INTEGER, rev REAL, gp REAL, op REAL, nonop REAL, pretax REAL, ni REAL,
  first_seen INTEGER, PRIMARY KEY(code, year, season)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bs(
  code TEXT, year INTEGER, season INTEGER, assets REAL, liab REAL, equity REAL, bps REAL,
  first_seen INTEGER, PRIMARY KEY(code, year, season)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS chips(
  code TEXT, date INTEGER, foreign_net REAL, trust_net REAL, PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS splits(
  code TEXT, date INTEGER, ratio REAL, PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS margin(
  code TEXT, date INTEGER, fin_bal REAL, fin_limit REAL, short_bal REAL, PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS insiders(
  code TEXT, ym INTEGER, hold REAL, pledged REAL, PRIMARY KEY(code, ym)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS dividends(
  code TEXT, date INTEGER, amount REAL, PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rights(
  code TEXT, date INTEGER, shares REAL, price REAL, PRIMARY KEY(code, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fetch_log(
  key TEXT PRIMARY KEY, fetched_at INTEGER, rows INTEGER, final INTEGER);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS report_dates(
  code TEXT, year INTEGER, season INTEGER, date INTEGER, PRIMARY KEY(code, year, season)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS reports(
  code TEXT, year INTEGER, season INTEGER, at INTEGER, data TEXT, PRIMARY KEY(code, year, season));
CREATE TABLE IF NOT EXISTS news(
  code TEXT, date INTEGER, title TEXT, UNIQUE(code, date, title));
"""

# ---- 兩台電腦共用一個資料庫檔（Google 雲端硬碟同步）時，避免舊版覆蓋新版 ----
# 每次寫入後把「版本號」記在資料庫的 meta 表，也寫一份到小檔 data/db_gen.json（小檔同步得比 170 MB 的資料庫快）。
# 寫入前比對：本機資料庫的版本號比小檔舊 → 另一台更新過、新資料庫還沒同步過來 → 等，等不到就不寫。
# 2026/12/02 曾發生：另一台睡醒後立刻跑排程，用還沒同步的舊資料庫寫回，蓋掉了這台中午補的法人資料。
GEN_PATH = DATA_DIR / "db_gen.json"


def _gen_of_db():
    if not DB_PATH.exists():
        return 0
    c = sqlite3.connect(DB_PATH, timeout=60)
    try:
        r = c.execute("SELECT v FROM meta WHERE k='gen'").fetchone()
    except sqlite3.OperationalError:
        r = None
    finally:
        c.close()
    return int(r[0]) if r else 0


def _gen_side():
    try:
        return json.loads(GEN_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"gen": 0}


def write_guard(log=print, wait=600):
    """寫入資料庫前呼叫：本機資料庫不是最新版就等雲端硬碟同步（最多 wait 秒），還是舊的就結束程式（exit 3）。"""
    t0, told = time.time(), False
    while True:
        g, s = _gen_of_db(), _gen_side()
        if g >= s.get("gen", 0):
            return g
        if not told:
            log(f"  本機資料庫是第 {g} 版，但 {s.get('pc', '?')} 在 {s.get('at', '?')} 已更新到第 {s['gen']} 版；"
                f"等雲端硬碟同步（最多 {wait // 60} 分鐘）…")
            told = True
        if time.time() - t0 > wait:
            log("[警告] 資料庫一直沒同步到最新版，這次不更新，免得舊資料蓋掉新資料。等同步完成再重跑。")
            raise SystemExit(3)
        time.sleep(30)


def mark_written(con):
    """寫入完成後呼叫：版本號 +1，寫進資料庫與 data/db_gen.json。"""
    try:
        g = int((con.execute("SELECT v FROM meta WHERE k='gen'").fetchone() or [0])[0])
    except sqlite3.OperationalError:
        g = 0
    g = max(g, _gen_side().get("gen", 0)) + 1
    pc = os.environ.get("STOCKPE_PC") or os.environ.get("COMPUTERNAME") or socket.gethostname()
    at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    vid = uuid.uuid4().hex[:12]           # 這一版的身分（版本號可能兩邊各自 +1 撞號；雲端同步用它判斷是不是同一份）
    con.executemany("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)",
                    [("gen", str(g)), ("pc", pc), ("at", at), ("id", vid)])
    con.commit()
    tmp = GEN_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"gen": g, "pc": pc, "at": at, "id": vid}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, GEN_PATH)
    return g


def version():
    """本機資料庫的 {gen, id, pc, at}（meta 表）；沒有資料庫回傳 None。"""
    if not DB_PATH.exists():
        return None
    c = sqlite3.connect(DB_PATH, timeout=60)
    try:
        m = dict(c.execute("SELECT k, v FROM meta WHERE k IN ('gen', 'id', 'pc', 'at')").fetchall())
    except sqlite3.OperationalError:
        m = {}
    finally:
        c.close()
    return {"gen": int(m.get("gen") or 0), "id": m.get("id"), "pc": m.get("pc"), "at": m.get("at")}


def connect():
    DATA_DIR.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=60)
    con.executescript(SCHEMA)
    # 舊資料庫升級：法人表加上自營商
    cols = {r[1] for r in con.execute("PRAGMA table_info(chips)")}
    if "dealer_net" not in cols:
        con.execute("ALTER TABLE chips ADD COLUMN dealer_net REAL")
        con.commit()
    return con


def upsert_revenue(con, rows, ym, today):
    """rows: [(code, name, industry, market, revenue)]。回傳新增筆數。"""
    new = 0
    for code, name, industry, market, rev in rows:
        con.execute(
            "INSERT INTO stocks(code,name,industry,market) VALUES(?,?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET name=excluded.name, "
            "industry=excluded.industry, market=excluded.market",
            (code, name, industry, market))
        cur = con.execute(
            "INSERT OR IGNORE INTO revenue(code,ym,revenue,first_seen) VALUES(?,?,?,?)",
            (code, ym, rev, today))
        if cur.rowcount:
            new += 1
        else:
            con.execute("UPDATE revenue SET revenue=? WHERE code=? AND ym=?", (rev, code, ym))
    return new


def upsert_eps(con, eps_map, year, season, today):
    new = 0
    for code, eps in eps_map.items():
        cur = con.execute(
            "INSERT OR IGNORE INTO eps_cum(code,year,season,eps,first_seen) VALUES(?,?,?,?,?)",
            (code, year, season, eps, today))
        if cur.rowcount:
            new += 1
        else:
            con.execute("UPDATE eps_cum SET eps=? WHERE code=? AND year=? AND season=?",
                        (eps, code, year, season))
    return new


def get_price(con, code):
    row = con.execute("SELECT data FROM price WHERE code=?", (code,)).fetchone()
    if not row:
        return {"d": [], "c": [], "v": []}
    return json.loads(zlib.decompress(row[0]))


def put_price(con, code, p):
    if not p["d"]:
        return
    blob = zlib.compress(json.dumps(p, separators=(",", ":")).encode())
    con.execute(
        "INSERT INTO price(code,last_date,data) VALUES(?,?,?) "
        "ON CONFLICT(code) DO UPDATE SET last_date=excluded.last_date, data=excluded.data",
        (code, p["d"][-1], blob))


PRICE_KEYS = ("c", "v", "o", "h", "l")


def _rows(p):
    """{d,c,v[,o,h,l]} → {日期: (c, v, o, h, l)}；舊資料沒有開高低時以收盤代替。"""
    c = p["c"]
    o, h, l = (p.get(k) or c for k in ("o", "h", "l"))
    return {d: (c[i], p["v"][i], o[i], h[i], l[i]) for i, d in enumerate(p["d"])}


def merge_price(old, new):
    """以 new 覆蓋 old 中相同日期，回傳依日期排序的合併結果（含開高低）。"""
    m = _rows(old)
    m.update(_rows(new))
    ds = sorted(m)
    out = {"d": ds}
    for j, k in enumerate(PRICE_KEYS):
        out[k] = [m[d][j] for d in ds]
    return out


def log_get(con, key):
    return con.execute("SELECT fetched_at, rows, final FROM fetch_log WHERE key=?", (key,)).fetchone()


def log_put(con, key, today, rows, final):
    con.execute("INSERT OR REPLACE INTO fetch_log(key,fetched_at,rows,final) VALUES(?,?,?,?)",
                (key, today, rows, int(final)))


def upsert_rows(con, table, cols, rows, year, season, today):
    """rows: {code: {col: value}}；保留第一次看到的日期。"""
    new = 0
    for code, d in rows.items():
        vals = [d.get(c) for c in cols]
        cur = con.execute(
            f"INSERT OR IGNORE INTO {table}(code,year,season,{','.join(cols)},first_seen) "
            f"VALUES(?,?,?,{','.join('?' * len(cols))},?)", (code, year, season, *vals, today))
        if cur.rowcount:
            new += 1
        else:
            con.execute(f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} "
                        "WHERE code=? AND year=? AND season=?", (*vals, code, year, season))
    return new
