"""Build clean release artifacts for octop-board (companion Harness plugin ZIP)."""

from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"

PLUGIN_FILES = (
    "plugin.yaml",
    "main.py",
    "icon.png",
    "ui/dist/settings.js",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "README.ja.md",
)


def read_version() -> str:
    for line in (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("version:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    raise RuntimeError("version not found in plugin.yaml")


def build_plugin_zip() -> Path:
    version = read_version()
    DIST.mkdir(parents=True, exist_ok=True)
    archive = DIST / f"octop-board-plugin-v{version}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in PLUGIN_FILES:
            src = ROOT / rel
            if src.is_file():
                zf.write(src, arcname=f"octop-board/{rel}")
    return archive


if __name__ == "__main__":
    out = build_plugin_zip()
    print(f"Built {out} ({out.stat().st_size} bytes)")
