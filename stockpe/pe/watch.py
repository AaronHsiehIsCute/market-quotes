"""自選清單：存在 data/watchlist.json，網頁與指令列共用。"""
import json
import re
from datetime import date

from . import db

FILE = db.DATA_DIR / "watchlist.json"


def load():
    """回傳 [{"code": "2330", "added": 20261112}, ...]，依加入順序。"""
    try:
        items = json.loads(FILE.read_text(encoding="utf-8"))
        return [x for x in items if isinstance(x, dict) and re.fullmatch(r"\d{4}", str(x.get("code", "")))]
    except (FileNotFoundError, ValueError):
        return []


def _save(items):
    FILE.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def resolve(con, s):
    """代號或名稱 → 代號；找不到回傳 None。"""
    s = str(s).strip()
    row = con.execute("SELECT code FROM stocks WHERE code=? OR name=?", (s, s)).fetchone()
    return row[0] if row else None


def add(con, s):
    code = resolve(con, s)
    if not code:
        return None
    items = load()
    if all(x["code"] != code for x in items):
        items.append({"code": code, "added": int(date.today().strftime("%Y%m%d"))})
        _save(items)
    return code


def remove(con, s):
    code = resolve(con, s) or str(s).strip()
    items = load()
    rest = [x for x in items if x["code"] != code]
    if len(rest) != len(items):
        _save(rest)
        return code
    return None


def named(con):
    names = dict(con.execute("SELECT code, name FROM stocks"))
    return [dict(x, name=names.get(x["code"], "")) for x in load()]


def codes():
    return [x["code"] for x in load()]
