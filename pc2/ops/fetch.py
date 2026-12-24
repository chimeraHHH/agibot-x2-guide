"""语音模型和运行库：核对、下载、安装。只用标准库，电脑和机器人都能跑。

python3 -m pc2.ops.fetch DIR            把缺的文件下载到 DIR，逐个核对校验值
python3 -m pc2.ops.fetch HOME --from D  从离线包 D 里拿，缺的再下载，并把运行库装进 HOME/py
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

LIST = Path(__file__).resolve().parents[2] / "deploy" / "assets.tsv"
HF = ("https://hf-mirror.com", "https://huggingface.co")
PYPI = ("https://pypi.tuna.tsinghua.edu.cn/packages", "https://files.pythonhosted.org/packages")


def machine() -> str:
    return {"arm64": "aarch64", "AMD64": "x86_64"}.get(platform.machine(), platform.machine())


def assets(arch=None, kind="") -> list[tuple]:
    """[(路径, 字节, sha256, [地址])]，运行库只列这种处理器的。"""
    out = []
    for line in LIST.read_text(encoding="utf8").splitlines():
        if not line or line.startswith("#"):
            continue
        path, size, sha, urls = line.split("\t")
        if not path.startswith(kind) or path.startswith("wheels/") and (arch or machine()) not in path:
            continue
        out.append((path, int(size), sha, [x for u in urls.split() for x in expand(u, path)]))
    return out


def expand(u, path):
    if u.startswith("hf:"):
        owner, repo, rest = u[3:].split("/", 2)
        return [f"{h}/{owner}/{repo}/resolve/main/{rest}" for h in HF]
    if u.startswith("pypi:"):
        return [f"{h}/{u[5:]}/{path.rsplit('/', 1)[1]}" for h in PYPI]
    return [u]


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def good(path, size, sha, deep=True) -> bool:
    path = Path(path)
    return path.is_file() and path.stat().st_size == size and (not deep or sha256(path) == sha)


def download(urls, dest, size, sha, say=print, tries=3, wait=2.0):
    """断点续传，校验通过才改成正式文件名。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part, why = dest.with_name(dest.name + ".part"), ""
    for n in range(tries):
        for url in urls:
            have = part.stat().st_size if part.exists() else 0
            if have > size:
                part.unlink()
                have = 0
            try:
                if have < size:
                    req = urllib.request.Request(url, headers={"User-Agent": "x2shop", **({"Range": f"bytes={have}-"} if have else {})})
                    with urllib.request.urlopen(req, timeout=30) as r, open(part, "ab" if have and r.status == 206 else "wb") as f:
                        _copy(r, f, dest.name, have if r.status == 206 else 0, size, say)
                if good(part, size, sha):
                    os.replace(part, dest)
                    return
                why = "下载的内容和校验值对不上"
                if part.stat().st_size >= size:
                    part.unlink()
            except OSError as e:
                why = str(e)
            say(f"  {url.split('/')[2]} 没有成功：{why}")
        time.sleep(wait * (n + 1))
    raise OSError(f"{dest.name} 下载不下来：{why}")


def _copy(r, f, name, done, size, say):
    t = time.monotonic()
    while b := r.read(1 << 18):
        f.write(b)
        done += len(b)
        if time.monotonic() - t > 5:
            t = time.monotonic()
            say(f"  {name} {done * 100 // size}%")


def take(src, dest):
    """优先硬链接，离线包和数据目录在同一块盘上时不多占空间。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


def collect(dest, source=None, arch=None, kind="", say=print) -> int:
    """把清单里的文件凑齐到 dest，返回新下载的个数。"""
    dest, n = Path(dest), 0
    for path, size, sha, urls in assets(arch, kind):
        if good(dest / path, size, sha):
            continue
        if source and good(Path(source) / path, size, sha):
            take(Path(source) / path, dest / path)
            continue
        say(f"下载 {path}（{size / 1e6:.1f} MB）")
        download(urls, dest / path, size, sha, say)
        n += 1
    return n


def install_wheels(wheels, dest, arch=None):
    """运行库是纯解压的轮子，不需要 pip，也不改系统的 Python。"""
    dest = Path(dest)
    fresh = dest.with_name(dest.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    for path, *_ in assets(arch, "wheels/"):
        with zipfile.ZipFile(Path(wheels) / path) as z:
            z.extractall(fresh)
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(fresh, dest)


def missing(home, deep=False) -> list[str]:
    return [p for p, size, sha, _ in assets(kind="models/") if not good(Path(home) / p, size, sha, deep)]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fetch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dest")
    ap.add_argument("--from", dest="source", help="离线包目录")
    ap.add_argument("--arch", help="aarch64 或 x86_64，默认本机")
    a = ap.parse_args(argv)
    try:
        n = collect(a.dest, a.source, a.arch, say=lambda t: print(t, flush=True))
        if a.source:
            install_wheels(a.dest, Path(a.dest) / "py", a.arch)
    except OSError as e:
        print(f"✗ {e}", file=sys.stderr)
        raise SystemExit(1) from None
    print(f"模型和运行库齐全{f'，新下载 {n} 个' if n else ''}")


if __name__ == "__main__":
    main()
