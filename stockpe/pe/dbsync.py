"""資料庫的雲端主檔：GitHub 專案 market-quotes 的 release「db」（公開專案，2026/12/16 使用者選擇）。

每天收盤後由 GitHub Actions（.github/workflows/close.yml，原始檔在 cloud/quotes/）下載主檔、跑 `prices`、
傳回主檔並上傳網站，電腦不用開。電腦上會寫資料庫的指令（update、prices、ai --refresh、reportdates）也照樣能跑：
- 寫入前 before_write：雲端版和本機不同就先下載雲端版（本機有還沒傳上去的新版就先補傳）。
- 寫入後 after_write：打包 data/（資料庫、清單快取、history、自選股…）上傳成新的主檔。
判斷「是不是同一版」用資料庫 meta 表的 id（每次寫入都換新，見 db.mark_written）；
data/db_sync.json 記上次和雲端一致的 id（兩台電腦經 Google 雲端硬碟共用這個檔）。
上傳前雲端若已被別人更新（和本機分岔）就不傳，下次寫入前以雲端為準重新下載。

指令：python -m pe.dbsync status | pull | push [--force] | sync（deploy.ps1 用：先和雲端對齊）
權杖：GitHub Actions 用 GITHUB_TOKEN；電腦上用 git 記住的 GitHub 登入（git credential fill，不會跳視窗）。
設 STOCKPE_CLOUD_DB=0 可整個關掉（只用本機資料庫）。
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

import requests

from . import db

REPO = os.environ.get("STOCKPE_REPO", "AaronHsiehIsCute/market-quotes")
TAG = "db"
API = f"https://api.github.com/repos/{REPO}"
SYNC_PATH = db.DATA_DIR / "db_sync.json"
SKIP = {"bt_rows.pkl", "stocks.db", "db_sync.json"}         # 回測快取（63 MB，可重建）、舊的空檔、本機同步狀態
KEEP_LOCAL = {"watchlist.json", "backtest.json"}             # 只在電腦上改的檔：下載時本機已有就不覆蓋
KEEP_ASSETS = 3                                              # 雲端保留最近幾份


class SyncError(Exception):
    pass


def enabled():
    return os.environ.get("STOCKPE_CLOUD_DB", "1") != "0"


_tok = []


def _token():
    if _tok:
        return _tok[0]
    t = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip() or None
    if not t:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        try:
            r = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                               capture_output=True, text=True, timeout=30, env=env)
            t = next((ln[9:].strip() for ln in r.stdout.splitlines() if ln.startswith("password=")), None) or None
        except (OSError, subprocess.SubprocessError):
            pass
    _tok.append(t)
    return t


def _hdr(token=None):
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "stockpe"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def remote(token=None):
    """雲端主檔的 {gen, id, pc, at, asset, size}；還沒有回傳 None。"""
    token = token or _token()             # 不帶權杖每小時只能查 60 次（同一個 IP 共用）
    r = requests.get(f"{API}/releases/tags/{TAG}", headers=_hdr(token), timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    rel = r.json()
    try:
        st = json.loads(rel.get("body") or "{}")
    except ValueError:
        st = {}
    st["_release"] = rel
    return st


def _synced():
    try:
        return json.loads(SYNC_PATH.read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError):
        return None


def _set_synced(vid):
    tmp = SYNC_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": vid, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
    os.replace(tmp, SYNC_PATH)


def _files():
    d = db.DATA_DIR
    out = [p for p in d.iterdir() if p.is_file() and p.name not in SKIP
           and not p.name.endswith((".tmp", ".dl", "-journal", "-wal", "-shm"))]
    h = d / "history"
    if h.is_dir():
        out += [p for p in h.iterdir() if p.is_file()]
    return out


def _quiesce():
    """打開一次資料庫：有中斷寫入留下的 journal 會先自動回滾。回滾後還有 journal 就不能動這個檔。"""
    db.version()
    if (db.DATA_DIR / "stockpe.db-journal").exists():
        raise SyncError("資料庫有未完成的寫入（stockpe.db-journal），先不同步")


def push(log=print, force=False):
    v = db.version()
    if not v or not v.get("id"):
        raise SyncError("本機資料庫還沒有版本 id（跑一次會寫資料庫的指令就有）")
    _quiesce()
    token = _token()
    if not token:
        raise SyncError("找不到 GitHub 權杖（這台電腦沒登入 GitHub），這次不上傳雲端資料庫")
    rem = remote(token)
    if rem and rem.get("id") == v["id"]:
        _set_synced(v["id"])
        log("  雲端資料庫已是這一版")
        return
    base = _synced()
    if rem and rem.get("id") and rem["id"] != base and not force:
        raise SyncError(f"雲端資料庫已被 {rem.get('pc')} 在 {rem.get('at')} 更新成第 {rem.get('gen')} 版，"
                        "和本機分岔；這次不上傳，下次寫入前會改用雲端版")
    if rem:
        rel = rem["_release"]
    else:
        r = requests.post(f"{API}/releases", headers=_hdr(token), timeout=30,
                          json={"tag_name": TAG, "name": "stockpe database", "body": "{}",
                                "target_commitish": "main"})
        r.raise_for_status()
        rel = r.json()
    name = f"stockpe-data-{v['gen']}-{v['id']}.tar.gz"
    t0 = time.time()
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / name
        with tarfile.open(fp, "w:gz", compresslevel=6) as tf:
            for p in _files():
                tf.add(p, arcname=p.relative_to(db.DATA_DIR).as_posix())
        size = fp.stat().st_size
        url = rel["upload_url"].split("{")[0] + f"?name={name}"
        for k in range(3):
            try:
                with open(fp, "rb") as f:
                    r = requests.post(url, data=f, timeout=1200,
                                      headers={**_hdr(token), "Content-Type": "application/gzip"})
                if r.status_code < 300 or r.status_code == 422:      # 422＝同名檔已在（上次傳到一半成功）
                    break
            except requests.RequestException as e:
                r = e
            time.sleep(10 * (k + 1))
        else:
            raise SyncError(f"上傳雲端資料庫失敗：{r}")
    body = {k: v[k] for k in ("gen", "id", "pc", "at")}
    body.update(asset=name, size=size)
    requests.patch(f"{API}/releases/{rel['id']}", headers=_hdr(token), timeout=30,
                   json={"body": json.dumps(body, ensure_ascii=False)}).raise_for_status()
    _set_synced(v["id"])
    # 舊的主檔留最近幾份（萬一要退回），其餘刪掉
    assets = requests.get(f"{API}/releases/{rel['id']}/assets?per_page=100", headers=_hdr(token), timeout=30).json()
    assets = sorted((a for a in assets if a["name"].startswith("stockpe-data-")), key=lambda a: a["created_at"])
    for a in assets[:-KEEP_ASSETS]:
        if a["name"] != name:
            requests.delete(f"{API}/releases/assets/{a['id']}", headers=_hdr(token), timeout=30)
    log(f"  已上傳雲端資料庫：第 {v['gen']} 版，{size / 1e6:.0f} MB（{time.time() - t0:.0f} 秒）")


def pull(log=print, rem=None):
    rem = rem or remote()
    if not rem or not rem.get("asset"):
        raise SyncError("雲端還沒有資料庫")
    url = f"https://github.com/{REPO}/releases/download/{TAG}/{rem['asset']}"
    t0 = time.time()
    db.DATA_DIR.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "bundle.tar.gz"
        for k in range(3):
            try:
                with requests.get(url, stream=True, timeout=120, headers={"User-Agent": "stockpe"}) as r:
                    r.raise_for_status()
                    with open(fp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                if rem.get("size") in (None, fp.stat().st_size):
                    break
            except requests.RequestException:
                pass
            time.sleep(10 * (k + 1))
        else:
            raise SyncError("下載雲端資料庫失敗")
        if db.DB_PATH.exists():
            _quiesce()
        with tarfile.open(fp) as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            for m in members:
                if m.name.startswith(("/", "\\")) or ".." in Path(m.name).parts:
                    raise SyncError(f"雲端資料庫裡有不合法的路徑：{m.name}")
            # 資料庫最後換（中途失敗時本機版本號仍是舊的，下次會重下）
            for m in sorted(members, key=lambda m: m.name in ("stockpe.db", "db_gen.json")):
                dest = db.DATA_DIR / m.name
                if m.name in KEEP_LOCAL and dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".dl")
                with tf.extractfile(m) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out)
                try:
                    os.replace(tmp, dest)
                except PermissionError:
                    tmp.unlink(missing_ok=True)
                    raise SyncError(f"{m.name} 正被其他程式使用（網頁伺服器開著？），先關掉再更新")
    _set_synced(rem["id"])
    log(f"  已下載雲端資料庫：第 {rem.get('gen')} 版（{rem.get('pc')} {rem.get('at')}，{time.time() - t0:.0f} 秒）")


def before_write(log=print):
    """寫資料庫前：本機和雲端不同就先下載雲端版；本機有還沒上傳的新版就先補傳。"""
    if not enabled():
        return
    try:
        rem = remote()
    except requests.RequestException as e:
        log(f"  [警告] 查不到雲端資料庫（{e}），這次只用本機資料庫")
        return
    if not rem or not rem.get("id"):
        return
    v = db.version() or {}
    base = _synced()
    if rem["id"] == v.get("id"):
        if base != rem["id"]:
            _set_synced(rem["id"])
        return
    if v.get("id") and v["id"] != base:
        if rem["id"] == base:
            log("  本機有還沒上傳的資料庫版本，先補傳")
            try:
                push(log)
            except (SyncError, requests.RequestException) as e:
                log(f"  [警告] {e}")
            return
        log(f"  [警告] 本機資料庫（第 {v.get('gen')} 版）和雲端（第 {rem.get('gen')} 版，{rem.get('pc')}）分岔，以雲端為準")
    try:
        pull(log, rem)
    except (SyncError, requests.RequestException, OSError, tarfile.TarError) as e:
        log(f"[警告] 雲端資料庫下載失敗（{e}）；這次不更新，免得舊資料蓋掉新資料。")
        raise SystemExit(3)


def after_write(log=print):
    if not enabled():
        return
    try:
        push(log)
    except SyncError as e:
        log(f"  [警告] {e}")
    except (requests.RequestException, OSError, tarfile.TarError) as e:
        log(f"  [警告] 上傳雲端資料庫失敗（{e}），下次寫入前會補傳")


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "pull":
        pull()
    elif cmd == "sync":                        # 和雲端對齊（deploy.ps1 匯出前用）：雲端不同就下載，本機有沒傳的就上傳
        before_write()
        v = db.version() or {"gen": 0, "id": None}
        print(f"db={v['gen']}-{v['id']}")
    elif cmd == "push":
        if not (db.version() or {}).get("id"):
            db.mark_written(db.connect())      # 舊資料庫還沒有 id：補一個（版本號 +1）
        push(force="--force" in argv)
    else:
        rem = remote()
        rem and rem.pop("_release", None)
        print("本機：", db.version())
        print("雲端：", rem)
        print("上次一致：", _synced())


if __name__ == "__main__":
    for _st in (sys.stdout, sys.stderr):
        try:
            _st.reconfigure(errors="replace")
        except Exception:
            pass
    main(sys.argv[1:])
