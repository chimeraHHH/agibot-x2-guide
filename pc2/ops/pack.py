"""打离线安装包：程序 + 语音模型 + 运行库，装的时候不用再下载。

python3 -m pc2.ops.pack               dist/x2shop-版本-aarch64.tar，约 0.6 GB
python3 -m pc2.ops.pack --code-only   只有程序，几百 KB，机器人上已经装过模型时用
"""

from __future__ import annotations

import argparse
import hashlib
import io
import subprocess
import tarfile
import time
from pathlib import Path

from .. import VERSION
from .fetch import assets, collect

ROOT = Path(__file__).resolve().parents[2]
CODE = ("x2", "README.md", "pc2", "pc2_tests", "deploy", "docs/机器人")
SKIP = {"__pycache__", ".DS_Store"}


def commit() -> str:
    try:
        run = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, check=True).stdout.strip()
        return run("rev-parse", "--short=12", "HEAD") + ("（有未提交的改动）" if run("status", "--porcelain", "--", *[c for c in CODE if (ROOT / c).exists()]) else "")
    except (OSError, subprocess.CalledProcessError):
        return "未知"


def files() -> list[Path]:
    out = []
    for name in CODE:
        p = ROOT / name
        out += [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file() and not SKIP & set(x.parts))
    return out


def build(out, arch="aarch64", cache=None, say=print) -> Path:
    """cache 是模型和运行库的存放处；为 None 时只打程序。"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    top = f"x2shop-{VERSION}"
    dest = out / (f"{top}-{arch}.tar" if cache else f"{top}-code.tar.gz")
    if cache:
        collect(cache, arch=arch, say=say)
    with tarfile.open(dest, "w" if cache else "w:gz") as tar:
        def add(name, path=None, data=b""):
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = path.stat().st_size if path else len(data)
            info.mtime = int(path.stat().st_mtime if path else time.time())
            info.mode = 0o755 if name == "x2" or name.endswith(".sh") else 0o644
            with (open(path, "rb") if path else io.BytesIO(data)) as f:
                tar.addfile(info, f)

        for p in files():
            add(p.relative_to(ROOT).as_posix(), p)
        add("BUILD", data=f"版本 {VERSION}\n提交 {commit()}\n打包时间 {time.strftime('%Y-%m-%d %H:%M')}\n".encode())
        for path, *_ in assets(arch) if cache else ():
            add(path, Path(cache) / path)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    dest.with_name(dest.name + ".sha256").write_text(f"{h.hexdigest()}  {dest.name}\n", encoding="utf8")
    return dest


def main(argv=None):
    ap = argparse.ArgumentParser(prog="x2 pack", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code-only", action="store_true")
    ap.add_argument("--arch", default="aarch64")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--cache", default=str(ROOT / ".local" / "assets"), help="模型和运行库的存放处，下次打包不用重下")
    a = ap.parse_args(argv)
    p = build(a.out, a.arch, None if a.code_only else a.cache)
    print(f"{p}（{p.stat().st_size / 1e6:.1f} MB）")
    print(f"拷到机器人上，解压后进入目录运行 ./x2 install：\n  tar xf {p.name} && cd x2shop-{VERSION} && ./x2 install")


if __name__ == "__main__":
    main()
