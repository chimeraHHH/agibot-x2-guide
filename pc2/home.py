"""数据目录：场地文件、店方资料、账本、模型都在一个文件夹里，和程序分开放，升级程序不会丢。"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
DEFAULT_HOME = "~/x2shop"


class BadSite(Exception):
    """场地或资料有问题，重启也没用，要人来改。"""


def where(path=None) -> Path:
    return Path(path or os.environ.get("X2_HOME") or DEFAULT_HOME).expanduser()


def new_pin(length=6):
    """去掉容易被猜中的组合。"""
    while True:
        pin = "".join(secrets.choice("0123456789") for _ in range(length))
        if len(set(pin)) >= 4 and pin not in "01234567890123456789" and pin not in "98765432109876543210":
            return pin


def init(home) -> dict:
    """第一次使用：生成场地文件和随机口令，放入示例资料。已有的东西一律不动。"""
    from .ops.setup import save_site

    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    made = {}
    if not (home / "site.json").exists():
        site = json.loads((HERE / "site_template.json").read_text(encoding="utf8"))
        site["staff"].update(pin=new_pin(), view_pin=new_pin())
        save_site(home / "site.json", site)
        made["site"] = site
    if not (home / "store").exists():
        shutil.copytree(HERE / "demo" / "store", home / "store")
        made["store"] = True
    for d in ("models", "logs", "reports", "voice"):
        (home / d).mkdir(exist_ok=True)
    return made


def read_site(home, name="site.json") -> dict:
    path = Path(home) / name
    try:
        site = json.loads(path.read_text(encoding="utf8"))
        points = site["points"]
    except FileNotFoundError:
        raise BadSite(f"没有场地文件 {path}，请先运行 ./x2 install") from None
    except (ValueError, KeyError, TypeError) as e:
        raise BadSite(f"场地文件 {path} 读不了：{e}。可以从 site_history 里拷回上一份") from None
    if not any(p.get("kind") == "home" for p in points.values()):
        raise BadSite("场地文件里没有接待点（kind 为 home 的点位）")
    site.setdefault("paths", [])
    return site


def heal_site(home):
    """返回（场地, 说明）。场地文件坏了就换回最近一份能读的旧版，坏的留着给人看，不能因此整天开不了门。"""
    home = Path(home)
    try:
        return read_site(home), ""
    except BadSite as e:
        why = e
    for old in sorted((home / "site_history").glob("*.json"), reverse=True) if (home / "site.json").exists() else ():
        with contextlib.suppress(BadSite):
            site = read_site(home / "site_history", old.name)
            broken = f"site_坏_{time.strftime('%Y%m%d_%H%M%S')}.json"
            os.replace(home / "site.json", home / broken)
            shutil.copy2(old, home / "site.json")
            return site, f"场地文件读不了，已自动换回上一份。点位和路线要核对一遍；坏的留在 {broken}"
    raise why


def read_store(home, site):
    """返回（资料, 说明）。现用的资料坏了就用最近一个能读的旧版，不能因为一张表格开不了门。"""
    from . import kb as kbmod

    home, why = Path(home), ""
    for d in [home / "store", *sorted((home / "store_history").glob("*"), reverse=True)]:
        try:
            kb = kbmod.load(d, site)
            if kb.on_sale():
                return kb, f"{why}已改用旧版 {d.name}" if why else ""
            why = why or "现用资料里没有上架商品，"
        except Exception as e:
            why = why or f"现用资料读不了（{e}），"
    raise BadSite(f"{why}也没有能用的旧版。请把店方资料放进 {home / 'store'}")


def set_pin(home, pin="", view="") -> dict:
    from .ops.setup import save_site

    site = read_site(home)
    for p in (pin, view):
        if p and not (p.isdigit() and 4 <= len(p) <= 12):
            raise BadSite("口令用 4 到 12 位数字")
    site.setdefault("staff", {}).update(pin=pin or new_pin(), view_pin=view or new_pin())
    save_site(Path(home) / "site.json", site)
    return site["staff"]


# 换机器人或重装系统时要带走的东西；模型、日志和合成缓存不算
KEEP = ("site.json", "site_history", "store", "store_history", "shop.sqlite")


def backup(home, dest="") -> Path:
    home, stamp = Path(home), time.strftime("%Y%m%d_%H%M%S")
    dest = Path(dest or home / "reports" / f"备份_{stamp}.zip")
    if dest.is_dir():
        dest = dest / f"备份_{stamp}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
        if (home / "shop.sqlite").exists():
            db = Path(tmp) / "shop.sqlite"
            with contextlib.closing(sqlite3.connect(f"file:{home / 'shop.sqlite'}?mode=ro", uri=True)) as a, contextlib.closing(sqlite3.connect(db)) as b:
                a.backup(b)  # 营业中也能拿到一致的快照
            z.write(db, "shop.sqlite")
        for name in KEEP[:-1]:
            p = home / name
            for f in [p] if p.is_file() else sorted(p.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(home).as_posix())
    os.chmod(part, 0o600)
    os.replace(part, dest)
    return dest


def restore(home, src) -> Path:
    """先整个解到旁边核对，再换上；原来的挪到 replaced_ 开头的目录，不删。"""
    home, stamp = Path(home), time.strftime("%Y%m%d_%H%M%S")
    home.mkdir(parents=True, exist_ok=True)
    fresh, old = home / f"restoring_{stamp}", home / f"replaced_{stamp}"
    try:
        with zipfile.ZipFile(src) as z:
            for n in z.namelist():
                if n.split("/")[0] not in KEEP or ".." in Path(n).parts:
                    raise BadSite(f"这不是导购机器人的备份，里面有 {n}")
            z.extractall(fresh)
        read_site(fresh)
        old.mkdir()
        for name in KEEP:
            for f in (name, *(name + x for x in ("-wal", "-shm") if name.endswith(".sqlite"))):
                if (home / f).exists():
                    os.replace(home / f, old / f)
            if (fresh / name).exists():
                os.replace(fresh / name, home / name)
    except (OSError, zipfile.BadZipFile) as e:
        raise BadSite(f"备份读不了：{e}") from None
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return old
