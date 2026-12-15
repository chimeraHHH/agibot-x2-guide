"""Create a portable source bundle from an allowlist. No database, logs or local venv."""

from __future__ import annotations

import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .bench import benchmark
from .data import ROOT
from .replay import run_scenarios

PATTERNS = (
    "README.md",
    "sim",
    "启动模拟台.command",
    "pyproject.toml",
    ".gitignore",
    "guide/*.py",
    "tests/*.py",
    "web/*.css",
    "web/*.js",
    "web/THREE-LICENSE.txt",
    "web/*.html",
    "web/*.svg",
    "config/*.json",
    "config_tests/*.json",
    "scenarios/*.json",
    "docs/门店重建与模型.md",
    "docs/验收映射.md",
    "docs/接口与接机.md",
    "docs/仿真回归.md",
    "docs/showroom.png",
    "tools/*.cjs",
)


def package(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"x2-guide-{__version__}-simulation.tar.gz"
    with TemporaryDirectory() as tmp:
        clean = Path(tmp)
        run_scenarios(clean)
        benchmark(clean)
        pending = folder / (name + ".tmp")
        with tarfile.open(pending, "w:gz") as archive:
            for pattern in PATTERNS:
                files = sorted(ROOT.glob(pattern))
                if not files:
                    raise ValueError("缺少打包文件 " + pattern)
                for file in files:
                    if file.is_symlink() or not file.is_file():
                        raise ValueError("仅支持普通文件 " + str(file))
                    archive.add(
                        file,
                        arcname="x2-guide/" + file.relative_to(ROOT).as_posix(),
                        recursive=False,
                    )
            for file in sorted(clean.iterdir()):
                archive.add(file, arcname="x2-guide/artifacts/" + file.name, recursive=False)
        pending.replace(folder / name)
    print(f"离线源码包  {folder / name}")
