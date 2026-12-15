"""Build a hardware-specific distribution with an explicit public file list."""

import argparse
import runpy
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = runpy.run_path(str(ROOT / "pc2/__init__.py"))["VERSION"]
FOLDER = "x2-guide-pc2"
FILES = (
    "x2",
    ".gitignore",
    "config/catalog.json",
    "config/faq.json",
    "deploy/site.template.json",
    "deploy/routes.template.json",
    "deploy/asr.txt",
    "deploy/asr.in",
    "guide/__init__.py",
    "guide/dialogue.py",
    "guide/facts.py",
    "guide/shop.py",
    "guide/language.py",
    "pc2/__init__.py",
    "pc2/__main__.py",
    "pc2/site.py",
    "pc2/conversation.py",
    "pc2/ros.py",
    "pc2/guard.py",
    "pc2/audio.py",
    "pc2_tests/__init__.py",
    "pc2_tests/test_runtime.py",
    "deploy/README.md",
)


def pack(out):
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{FOLDER}-{VERSION}.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name in FILES:
            src = ROOT / name
            if not src.is_file() or src.is_symlink() or src.resolve() != src:
                raise ValueError(f"不支持的文件 {name}")
            dest = "README.md" if name == "deploy/README.md" else name
            entry = tarfile.TarInfo(f"{FOLDER}/{dest}")
            entry.mode = 0o755 if name == "x2" else 0o644
            entry.size = src.stat().st_size
            with src.open("rb") as reader:
                archive.addfile(entry, reader)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "artifacts")
    print(pack(parser.parse_args().out))
