"""Build clean release artifacts for octop-board (companion Harness plugin + self-contained Plugin App)."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
WEB_SRC = ROOT / "src" / "octop_board" / "web"
UI_BOARD_DIR = ROOT / "ui" / "board"

PLUGIN_FILES = (
    "plugin.yaml",
    "main.py",
    "requirements.txt",
    "icon.png",
    "ui/dist/settings.js",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "README.ja.md",
)

_EXPORT_DECL_RE = re.compile(
    r"^export\s+(?:(async\s+function|function|class|const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*))",
    re.MULTILINE,
)
_LOCAL_IMPORT_RE = re.compile(
    r'^\s*import\s*\{([^}]+)\}\s*from\s*["\']\./([A-Za-z0-9_-]+)\.js["\']\s*;\s*$',
    re.MULTILINE,
)


def _escape_inline_script(js: str) -> str:
    return js.replace("</script>", "<\\/script>").replace("</SCRIPT>", "<\\/SCRIPT>")


def _escape_inline_style(css: str) -> str:
    return css.replace("</style>", "<\\/style>").replace("</STYLE>", "<\\/STYLE>")


def _wrap_module_iife(module_name: str, source: str) -> str:
    """Wrap an ES module in a scoped IIFE returning all its named exports."""
    exported_names: list[str] = []

    def _strip_export(match: re.Match[str]) -> str:
        decl = match.group(1)
        name = match.group(2)
        if name not in exported_names:
            exported_names.append(name)
        return f"{decl} {name}"

    body = _EXPORT_DECL_RE.sub(_strip_export, source)
    exports_obj = ", ".join(exported_names)
    return f"const __mod_{module_name} = (() => {{\n{body}\nreturn {{ {exports_obj} }};\n}})();"


def _rewrite_app_imports(app_source: str) -> str:
    """Replace local ``import { ... } from './mod.js'`` with destructuring from bundled IIFEs."""

    def _replace_import(match: re.Match[str]) -> str:
        specifiers = match.group(1)
        mod_name = match.group(2)
        bindings: list[str] = []
        for raw_item in specifiers.split(","):
            item = raw_item.strip()
            if not item:
                continue
            if " as " in item:
                orig, alias = (part.strip() for part in item.split(" as ", 1))
                bindings.append(f"{orig}: {alias}")
            else:
                bindings.append(item)
        return f"const {{ {', '.join(bindings)} }} = __mod_{mod_name};"

    return _LOCAL_IMPORT_RE.sub(_replace_import, app_source)


def build_inline_board_html() -> str:
    """Produce a single-file self-contained HTML bundle for sandboxed Plugin App iframes.

    Octop's Plugin Apps serve the iframe under an opaque origin (``sandbox`` without
    ``allow-same-origin``) with a ``SameSite=Strict`` session cookie. Subresource
    requests (external ``<link>`` / ``<script src>``) do not carry that cookie and
    receive 401; inlining CSS and JS into ``ui/board/index.html`` matches the official
    Plugin App packaging model with zero subresource requests.
    """
    html = (WEB_SRC / "index.html").read_text(encoding="utf-8")
    css = (WEB_SRC / "app.css").read_text(encoding="utf-8")
    bridge_js = (WEB_SRC / "bridge.js").read_text(encoding="utf-8")
    markdown_js = (WEB_SRC / "markdown.js").read_text(encoding="utf-8")
    voice_js = (WEB_SRC / "voice.js").read_text(encoding="utf-8")
    app_js = (WEB_SRC / "app.js").read_text(encoding="utf-8")

    css_tag = '<link rel="stylesheet" href="./app.css" />'
    js_tag = '<script type="module" src="./app.js"></script>'
    if css_tag not in html:
        raise RuntimeError(f"expected {css_tag!r} in {WEB_SRC / 'index.html'}")
    if js_tag not in html:
        raise RuntimeError(f"expected {js_tag!r} in {WEB_SRC / 'index.html'}")

    bundled_js = "\n\n".join(
        [
            "/* --- bundled module: bridge.js --- */",
            _wrap_module_iife("bridge", bridge_js),
            "/* --- bundled module: markdown.js --- */",
            _wrap_module_iife("markdown", markdown_js),
            "/* --- bundled module: voice.js --- */",
            _wrap_module_iife("voice", voice_js),
            "/* --- entry: app.js --- */",
            "(() => {",
            _rewrite_app_imports(app_js),
            "})();",
        ]
    )

    inline_css_block = f"<style>\n{_escape_inline_style(css)}\n</style>"
    inline_js_block = f'<script type="module">\n{_escape_inline_script(bundled_js)}\n</script>'

    out = html.replace(css_tag, inline_css_block, 1).replace(js_tag, inline_js_block, 1)
    return out


def sync_ui_board_assets() -> Path:
    """Write the self-contained ``ui/board/index.html`` and remove stale sibling files."""
    UI_BOARD_DIR.mkdir(parents=True, exist_ok=True)
    for stale in UI_BOARD_DIR.iterdir():
        if stale.is_file() and stale.name != "index.html":
            stale.unlink()
    dst = UI_BOARD_DIR / "index.html"
    dst.write_text(build_inline_board_html(), encoding="utf-8")
    return dst


def read_version() -> str:
    for line in (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("version:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    raise RuntimeError("version not found in plugin.yaml")


def build_plugin_zip() -> Path:
    bundled_index = sync_ui_board_assets()
    version = read_version()
    DIST.mkdir(parents=True, exist_ok=True)
    archive = DIST / f"octop-board-plugin-v{version}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in PLUGIN_FILES:
            src = ROOT / rel
            if not src.is_file():
                raise FileNotFoundError(f"required plugin package file missing: {src}")
            zf.write(src, arcname=f"board/{rel}")
        zf.write(bundled_index, arcname="board/ui/board/index.html")
    return archive


if __name__ == "__main__":
    out = build_plugin_zip()
    print(f"Built {out} ({out.stat().st_size} bytes)")
