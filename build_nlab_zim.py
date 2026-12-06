#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["libzim"]
# ///
"""Build an offline Kiwix ZIM archive from ncatlab/nlab-content-html.

Usage:
    uv run build_nlab_zim.py --clone                   # shallow-clone/update nlab-content-html & build
    uv run build_nlab_zim.py --repo ../nlab-content-html
    uv run build_nlab_zim.py --no-fetch                # build offline with cached assets or fallback CSS
    uv run build_nlab_zim.py --limit 500               # quick smoke test on 500 pages
    uv run build_nlab_zim.py --strict-assets           # fail if any CSS/JS asset cannot be fetched
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import struct
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zlib
from collections import defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import unquote, unquote_plus, urlsplit

from libzim.reader import Archive
from libzim.search import Query, Searcher
from libzim.writer import Creator, Hint, Item, StringProvider

DEFAULT_REPO_URL = "https://github.com/ncatlab/nlab-content-html.git"
DEFAULT_CONTENT_TARBALL_URL = (
    "https://github.com/ncatlab/nlab-content/archive/refs/heads/master.tar.gz"
)

STYLESHEETS = [
    "instiki.css",
    "mathematics.css",
    "syntax.css",
    "nlab.css",
]

JAVASCRIPTS = [
    "prototype.js",
    "effects.js",
    "dragdrop.js",
    "controls.js",
    "application.js",
    "page_helper.js",
    "thm_numbering.js",
]

ASSET_BASES = [
    "https://raw.githubusercontent.com/ncatlab/nlab/master/public",
]

FALLBACK_NLAB_CSS = """\
body {
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1.55;
  color: #1f2328;
  background: #ffffff;
  margin: 0;
  padding: 0;
}
#Container {
  max-width: 960px;
  margin: 0 auto;
  padding: 1.25rem 1.5rem 3rem;
}
h1#pageName {
  font-size: 1.85rem;
  margin: 0 0 0.75rem;
  color: #226622;
  border-bottom: 1px solid #d8dee4;
  padding-bottom: 0.4rem;
}
h1#pageName .webName {
  font-size: 0.75rem;
  display: block;
  color: #57606a;
  letter-spacing: 0.04em;
}
.navigation {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  font-size: 0.9rem;
  padding: 0.45rem 0;
  margin-bottom: 1rem;
  border-bottom: 1px solid #eaeef2;
  color: #57606a;
}
.navigation a {
  color: #226622;
  text-decoration: none;
}
.navigation a:hover {
  text-decoration: underline;
}
.rightHandSide {
  float: right;
  max-width: 280px;
  margin: 0 0 1rem 1.25rem;
  padding: 0.75rem 1rem;
  background: #f6f8fa;
  border: 1px solid #d0d7de;
  border-radius: 4px;
  font-size: 0.9rem;
}
.maruku_toc {
  background: #f8faf8;
  border: 1px solid #dce5dc;
  padding: 0.6rem 1rem;
  margin: 0.75rem 0 1.25rem;
  display: inline-block;
  min-width: 220px;
}
.revisedby {
  margin-top: 2rem;
  padding-top: 0.75rem;
  border-top: 1px solid #eaeef2;
  font-size: 0.85rem;
  color: #57606a;
}
.property {
  margin-top: 1.25rem;
  font-size: 0.9rem;
  color: #57606a;
}
blockquote {
  border-left: 3px solid #c8d8c8;
  margin-left: 0.5rem;
  padding-left: 1rem;
  color: #333;
}
pre, code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.9em;
  background: #f6f8fa;
}
pre {
  padding: 0.75rem;
  overflow-x: auto;
}
svg[viewBox] {
  max-width: 100%;
}
.all-pages-nav {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  position: sticky;
  top: 0;
  background: #ffffff;
  padding: 0.5rem 0;
  border-bottom: 1px solid #eaeef2;
  margin-bottom: 1rem;
}
.all-pages-nav a {
  display: inline-block;
  padding: 0.15rem 0.4rem;
  color: #226622;
  text-decoration: none;
  font-weight: 600;
}
.all-pages-list {
  column-width: 260px;
  column-gap: 1.5rem;
  padding-left: 1.25rem;
}
@media (max-width: 720px) {
  .rightHandSide {
    float: none;
    max-width: 100%;
    margin: 0 0 1rem 0;
  }
}
"""

# Compiled HTML rewrite regexes
RE_STYLESHEET = re.compile(
    r'href=(["\'])/stylesheets/([^"\'?]+)(?:\?[^"\']*)?\1'
)
RE_JAVASCRIPT = re.compile(
    r'src=(["\'])/javascripts/([^"\'?]+)(?:\?[^"\']*)?\1'
)
RE_CDN_FONTS = re.compile(
    r'<link[^>]+cdn\.jsdelivr\.net/gh/dreampulse/computer-modern-web-font[^>]*>\s*',
    re.IGNORECASE,
)
RE_ATOM_LINK = re.compile(
    r'<link[^>]+application/atom\+xml[^>]*>\s*',
    re.IGNORECASE,
)
RE_MATHJAX_CONFIG = re.compile(
    r'<script[^>]+type=["\']text/x-mathjax-config["\'][^>]*>.*?</script>\s*',
    re.DOTALL | re.IGNORECASE,
)
RE_MATHJAX_LOADER = re.compile(
    r'<script[^>]*>.*?cdnjs\.cloudflare\.com/ajax/libs/mathjax.*?</script>\s*',
    re.DOTALL | re.IGNORECASE,
)
RE_DOM_OBSERVE = re.compile(
    r'document\.observe\("dom:loaded",\s*function\(\)\s*\{\s*generateThmNumbers\(\);\s*\}\);'
)
RE_TOP_NAV = re.compile(
    r'<div class="navigation">.*?<span id=[\'"]navEnd[\'"]></span>\s*</div>',
    re.DOTALL,
)
RE_NFORUM_LINK = re.compile(
    r'<a\s+href="(https://nforum\.ncatlab\.org/[^"]+)"[^>]*>Discuss this page</a>'
)
RE_NAVFOOT = re.compile(
    r'<div class="navigation navfoot">.*?</div>',
    re.DOTALL,
)
RE_SIDEBAR_EDIT = re.compile(
    r'<p>\s*<a\s+href=[\'"]/nlab/edit/[^\'"]+[\'"]>Edit this sidebar</a>\s*</p>',
    re.IGNORECASE,
)
RE_CATEGORY_LINK = re.compile(
    r'href=(["\'])/nlab/all_pages/([^"\'#?]+)\1'
)
RE_NLAB_SHOW = re.compile(
    r'href=(["\'])(?:https?://(?:www\.)?ncatlab\.org)?/nlab/show/([^"\']+)\1'
)
RE_NLAB_ALL_PAGES = re.compile(
    r'href=(["\'])/nlab/all_pages\1'
)
RE_ROOT_RELATIVE_NLAB = re.compile(
    r'(href|src)=(["\'])(/(?:nlab|nlabmeta)/[^"\']+)\2'
)
RE_NOWIKI_OR_CODE = re.compile(
    r"<nowiki>.*?</nowiki>|<pre\b[^>]*>.*?</pre>|`[^`\n]+`",
    re.DOTALL | re.IGNORECASE,
)
RE_REDIRECT_DIRECTIVE = re.compile(
    r"\[\[!redirects\s+([^\]\s\r\n][^\]\r\n]*?)\s*\]\]",
    re.IGNORECASE,
)


def normalize_name(name: str) -> str:
    """Normalize an nLab page name for fallback link matching."""
    return name.lower().replace("∞", "infinity").strip()


def category_slug(cat_name: str) -> str:
    """Return a deterministic flat ZIM filename for a category page."""
    digest = hashlib.sha1(cat_name.lower().encode("utf-8")).hexdigest()[:10]
    return f"cat_{digest}"


def redirect_slug(alias: str) -> str:
    """Return a deterministic flat ZIM path suffix for a redirect alias."""
    return hashlib.sha1(alias.encode("utf-8")).hexdigest()[:12]


def clone_or_update_repo(repo_dir: Path, repo_url: str) -> None:
    """Shallow-clone nlab-content-html, or fast-forward/reset an existing clone."""
    if not repo_dir.exists():
        print(f"Shallow-cloning {repo_url} into {repo_dir}...")
        subprocess.run(
            ["git", "clone", "--depth", "1", repo_url, str(repo_dir)],
            check=True,
        )
    elif (repo_dir / ".git").exists():
        print(f"Updating existing clone in {repo_dir}...")
        subprocess.run(
            ["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "reset", "--hard", "FETCH_HEAD"],
            check=True,
        )
    else:
        raise RuntimeError(f"{repo_dir} exists but is not a git repository.")


def detect_snapshot_date(repo_dir: Path) -> str:
    """Read the latest commit date (YYYY-MM-DD) from the content repo, or today."""
    if (repo_dir / ".git").exists():
        try:
            out = subprocess.check_output(
                ["git", "-C", str(repo_dir), "log", "-1", "--format=%cs"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", out):
                return out
        except (subprocess.SubprocessError, OSError):
            pass
    return date.today().isoformat()


def make_nlab_favicon_png(size: int = 48) -> bytes:
    """Generate a crisp 48x48 RGBA PNG favicon in pure Python (no Pillow needed)."""
    rows = []
    cx = cy = (size - 1) / 2.0
    r_outer = size * 0.45

    # Three overlapping colored lobes inspired by the nLab trefoil logo
    lobes = [
        (cx - size * 0.14, cy + size * 0.12, size * 0.21, (34, 102, 34)),   # green
        (cx + size * 0.15, cy + size * 0.12, size * 0.21, (164, 30, 50)),   # red
        (cx, cy - size * 0.14, size * 0.21, (25, 60, 120)),                 # blue
    ]

    for y in range(size):
        row = bytearray([0])  # PNG filter type 0 (None)
        for x in range(size):
            dx, dy = x - cx, y - cy
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > r_outer + 0.75:
                row.extend((0, 0, 0, 0))
                continue

            alpha = (
                255
                if dist <= r_outer - 0.5
                else int(max(0, min(255, (r_outer + 0.75 - dist) * 204)))
            )
            r, g, b = 255, 255, 255

            hits = []
            for lx, ly, lr, col in lobes:
                ld = ((x - lx) ** 2 + (y - ly) ** 2) ** 0.5
                if ld <= lr:
                    hits.append((ld / lr, col))
            if hits:
                hits.sort(key=lambda t: t[0])
                r, g, b = hits[0][1]
            elif dist > r_outer - 2.0:
                r, g, b = 34, 102, 34

            row.extend((r, g, b, alpha))
        rows.append(bytes(row))

    def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", zlib.compress(raw, 9))
        + png_chunk(b"IEND", b"")
    )


class StaticItem(Item):
    """A ZIM item backed by in-memory bytes or text."""

    def __init__(
        self,
        path: str,
        title: str,
        mimetype: str,
        content: str | bytes,
        front_article: bool = False,
    ) -> None:
        super().__init__()
        self._path = path
        self._title = title
        self._mimetype = mimetype
        self._content = content
        self._front_article = front_article

    def get_path(self) -> str:
        return self._path

    def get_title(self) -> str:
        return self._title

    def get_mimetype(self) -> str:
        return self._mimetype

    def get_contentprovider(self) -> StringProvider:
        return StringProvider(self._content)

    def get_hints(self) -> dict[Hint, bool]:
        return {Hint.FRONT_ARTICLE: self._front_article}


def fetch_assets(
    assets_dir: Path,
    no_fetch: bool,
    strict_assets: bool,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """Load or download nLab stylesheets and javascripts."""
    css_dir = assets_dir / "stylesheets"
    js_dir = assets_dir / "javascripts"
    css_dir.mkdir(parents=True, exist_ok=True)
    js_dir.mkdir(parents=True, exist_ok=True)

    css_files: dict[str, bytes] = {}
    js_files: dict[str, bytes] = {}
    missing: list[str] = []

    def load_or_download(subdir: str, filename: str, target_dir: Path) -> bytes | None:
        local_path = target_dir / filename
        if local_path.exists() and local_path.stat().st_size > 0:
            return local_path.read_bytes()
        if no_fetch:
            return None

        for base in ASSET_BASES:
            url = f"{base}/{subdir}/{filename}"
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; nlab-zim-builder/1.0)"},
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = resp.read()
                    if data:
                        local_path.write_bytes(data)
                        print(f"  downloaded {subdir}/{filename} ({len(data):,} B) from {base}")
                        return data
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                print(f"  warning: failed {url} ({exc})", file=sys.stderr)
        return None

    print("Preparing CSS/JS assets...")
    fetched_css = 0
    for f in STYLESHEETS:
        data = load_or_download("stylesheets", f, css_dir)
        if data is not None:
            css_files[f] = data
            fetched_css += 1
        else:
            missing.append(f"stylesheets/{f}")
            css_files[f] = FALLBACK_NLAB_CSS.encode("utf-8") if f == "nlab.css" else b""

    fetched_js = 0
    for f in JAVASCRIPTS:
        data = load_or_download("javascripts", f, js_dir)
        if data is not None:
            js_files[f] = data
            fetched_js += 1
        else:
            missing.append(f"javascripts/{f}")
            js_files[f] = b""

    if strict_assets and missing:
        raise RuntimeError(
            "Failed to fetch required CSS/JS assets (--strict-assets): " + ", ".join(missing)
        )

    if fetched_css == 0:
        print("  using built-in fallback stylesheet (offline mode)")

    print(f"Assets ready: {fetched_css}/{len(STYLESHEETS)} CSS, {fetched_js}/{len(JAVASCRIPTS)} JS")
    return css_files, js_files


def extract_redirects_from_markdown(md_text: str) -> list[str]:
    """Extract Instiki [[!redirects ...]] aliases from a page's Markdown source."""
    cleaned = RE_NOWIKI_OR_CODE.sub("", md_text)
    return [
        m.group(1).strip()
        for m in RE_REDIRECT_DIRECTIVE.finditer(cleaned)
        if m.group(1).strip()
    ]


def _dedup_redirects(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Deterministically collapse (page_id, alias) pairs into alias -> page_id."""
    pairs.sort(key=lambda item: (int(item[0]) if item[0].isdigit() else 0, item[0], item[1]))
    result: dict[str, str] = {}
    for page_id, alias in pairs:
        result.setdefault(alias, page_id)
    return result


def load_redirects_from_dir(content_repo: Path) -> dict[str, str]:
    """Scan a local nlab-content checkout's pages/ directory for [[!redirects ...]]."""
    pages_dir = content_repo / "pages"
    if not pages_dir.is_dir():
        raise RuntimeError(f"{pages_dir} does not exist inside --content-repo {content_repo}")
    pairs: list[tuple[str, str]] = []
    for root, _dirs, files in os.walk(pages_dir):
        if "content.md" not in files:
            continue
        root_path = Path(root)
        page_id = root_path.name
        md_text = (root_path / "content.md").read_text(encoding="utf-8", errors="replace")
        for alias in extract_redirects_from_markdown(md_text):
            pairs.append((page_id, alias))
    return _dedup_redirects(pairs)


def load_redirects_from_tarball(tarball_url: str) -> dict[str, str]:
    """Stream nlab-content's master.tar.gz and extract [[!redirects ...]] in memory."""
    req = urllib.request.Request(
        tarball_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; nlab-zim-builder/1.0)"},
    )
    pairs: list[tuple[str, str]] = []
    with urllib.request.urlopen(req, timeout=120) as resp:
        with tarfile.open(fileobj=resp, mode="r|gz") as tar:
            for member in tar:
                if not member.isfile() or not member.name.endswith("/content.md"):
                    continue
                page_id = Path(member.name).parent.name
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                md_text = extracted.read().decode("utf-8", errors="replace")
                for alias in extract_redirects_from_markdown(md_text):
                    pairs.append((page_id, alias))
    return _dedup_redirects(pairs)


def _read_redirect_cache(cache_path: Path) -> dict[str, str] | None:
    if not cache_path.exists() or cache_path.stat().st_size == 0:
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError) as exc:
        print(f"  warning: ignoring unreadable redirect cache {cache_path} ({exc})", file=sys.stderr)
    return None


def fetch_redirects(
    assets_dir: Path,
    content_repo: Path | None,
    tarball_url: str,
    no_fetch: bool,
    strict_assets: bool,
    refresh: bool,
) -> dict[str, str]:
    """Load nLab redirect aliases (alias -> page_id) from local repo, cache, or tarball."""
    if content_repo is not None:
        t0 = time.time()
        print(f"Scanning redirects from {content_repo}...")
        redirects = load_redirects_from_dir(content_repo)
        print(f"Loaded {len(redirects):,} redirects from {content_repo} in {time.time() - t0:.1f}s")
        return redirects

    assets_dir.mkdir(parents=True, exist_ok=True)
    cache_path = assets_dir / "redirects.json"
    cached = _read_redirect_cache(cache_path)
    if cached is not None and not refresh:
        print(f"Loaded {len(cached):,} cached redirects from {cache_path}")
        return cached

    if no_fetch:
        if cached is not None:
            print(f"Loaded {len(cached):,} cached redirects from {cache_path}")
            return cached
        if strict_assets:
            raise RuntimeError(
                "No cached redirects.json available with --no-fetch and --strict-assets"
            )
        print("  skipping redirect download (--no-fetch and no cached redirects.json)")
        return {}

    t0 = time.time()
    print(f"Streaming redirects from {tarball_url}...")
    try:
        redirects = load_redirects_from_tarball(tarball_url)
    except (urllib.error.URLError, tarfile.TarError, TimeoutError, OSError) as exc:
        if strict_assets:
            raise RuntimeError(f"Failed to fetch redirects (--strict-assets): {exc}") from exc
        if cached is not None:
            print(
                f"  warning: failed to refresh redirects ({exc}); using cached {cache_path}",
                file=sys.stderr,
            )
            return cached
        print(
            f"  warning: failed to fetch redirects ({exc}); continuing without redirects",
            file=sys.stderr,
        )
        return {}

    tmp_path = cache_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(redirects, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp_path.replace(cache_path)
    print(f"Fetched and cached {len(redirects):,} redirects in {time.time() - t0:.1f}s")
    return redirects


def apply_redirects(
    redirects: dict[str, str],
    kept_ids: set[str],
    name_to_id: dict[str, str],
    norm_to_id: dict[str, str],
) -> list[tuple[str, str]]:
    """Register redirect aliases into lookup maps without overriding canonical pages."""
    active: list[tuple[str, str]] = []
    for alias, target_id in redirects.items():
        if target_id not in kept_ids:
            continue
        if alias in name_to_id:
            # Per Instiki's Redirect rule, if a page with this name exists, redirect has no effect
            continue
        name_to_id[alias] = target_id
        norm_to_id.setdefault(normalize_name(alias), target_id)
        active.append((alias, target_id))
    return active


def scan_pages(
    pages_dir: Path,
    limit: int | None = None,
) -> tuple[list[tuple[str, str, Path]], dict[str, str], dict[str, str], str]:
    """Scan pages/ directory and build page lookup tables."""
    pages: list[tuple[str, str, Path]] = []
    name_to_id: dict[str, str] = {}
    norm_to_id: dict[str, str] = {}
    home_id: str | None = None

    for root, _dirs, files in os.walk(pages_dir):
        if "name" not in files or "content.html" not in files:
            continue
        root_path = Path(root)
        page_id = root_path.name
        name = (root_path / "name").read_text(encoding="utf-8", errors="replace").strip()
        if not name:
            continue

        pages.append((page_id, name, root_path / "content.html"))
        name_to_id[name] = page_id
        norm_to_id.setdefault(normalize_name(name), page_id)
        if name == "HomePage":
            home_id = page_id

    if home_id is None:
        raise RuntimeError(f"Could not find HomePage inside {pages_dir}")

    pages.sort(key=lambda item: (item[0] != home_id, item[1].lower(), item[0]))

    if limit is not None and limit < len(pages):
        pages = pages[:limit]
        kept_ids = {pid for pid, _, _ in pages}
        name_to_id = {k: v for k, v in name_to_id.items() if v in kept_ids}
        norm_to_id = {k: v for k, v in norm_to_id.items() if v in kept_ids}

    return pages, name_to_id, norm_to_id, home_id


def rewrite_html(
    raw_html: str,
    page_id: str,
    home_id: str,
    name_to_id: dict[str, str],
    norm_to_id: dict[str, str],
    keep_chrome: bool,
    categories_out: dict[str, list[tuple[str, str]]],
    page_name: str,
    stats: dict[str, int],
) -> str:
    """Rewrite a single nLab page's HTML for offline ZIM rendering."""
    text = raw_html

    # 1. Localize CSS/JS and strip external CDN / feed / MathJax fallback requests
    text = RE_STYLESHEET.sub(r'href=\1../stylesheets/\2\1', text)
    text = RE_JAVASCRIPT.sub(r'src=\1../javascripts/\2\1', text)
    text = RE_CDN_FONTS.sub("", text)
    text = RE_ATOM_LINK.sub("", text)
    text = RE_MATHJAX_CONFIG.sub("", text)
    text = RE_MATHJAX_LOADER.sub(
        '<style type="text/css">svg[viewBox] {max-width: 100%;}</style>\n',
        text,
    )
    text = RE_DOM_OBSERVE.sub(
        'if (typeof document.observe === "function") { '
        'document.observe("dom:loaded", function() { '
        'if (typeof generateThmNumbers === "function") generateThmNumbers(); }); }',
        text,
    )

    # 2. Clean up online-only wiki chrome
    if not keep_chrome:
        def replace_top_nav(match: re.Match[str]) -> str:
            block = match.group(0)
            nforum = RE_NFORUM_LINK.search(block)
            home_part = (
                '<b class="navOn" title="Home page">Home Page</b>'
                if page_id == home_id
                else f'<a href="{home_id}" accesskey="H" title="Home page">Home Page</a>'
            )
            parts = [
                home_part,
                '<a href="all_pages" accesskey="A" title="List of all pages">All Pages</a>',
            ]
            if nforum:
                parts.append(
                    f'<a href="{nforum.group(1)}" title="Discuss this page on the nForum (online)">Discuss</a>'
                )
            return '<div class="navigation">\n  ' + " | ".join(parts) + '\n</div>'

        text = RE_TOP_NAV.sub(replace_top_nav, text, count=1)
        text = RE_NAVFOOT.sub("", text)
        text = RE_SIDEBAR_EDIT.sub("", text)

    # 3. Collect and rewrite category links (/nlab/all_pages/<category>)
    def replace_category(match: re.Match[str]) -> str:
        quote = match.group(1)
        raw_cat = match.group(2)
        cat_name = unquote_plus(raw_cat).strip()
        if not cat_name:
            return f"href={quote}all_pages{quote}"
        categories_out[cat_name].append((page_id, page_name))
        return f"href={quote}{category_slug(cat_name)}{quote}"

    text = RE_CATEGORY_LINK.sub(replace_category, text)
    text = RE_NLAB_ALL_PAGES.sub(r'href=\1all_pages\1', text)

    # 4. Rewrite internal /nlab/show/<target> links (both relative and absolute ncatlab.org URLs)
    def replace_show_link(match: re.Match[str]) -> str:
        quote = match.group(1)
        raw_target = match.group(2)
        unescaped_target = html.unescape(raw_target)
        split = urlsplit(unescaped_target)
        path_part = split.path
        fragment = f"#{split.fragment}" if split.fragment else ""

        if path_part.startswith("diff/") or path_part.endswith("/cite"):
            return f"href={quote}https://ncatlab.org/nlab/show/{raw_target}{quote}"

        candidates = [path_part]
        stripped_path = path_part.rstrip("/")
        if stripped_path and stripped_path != path_part:
            candidates.append(stripped_path)

        target_id: str | None = None
        for candidate in candidates:
            decoded_plus = unquote_plus(candidate)
            decoded_pct = unquote(candidate)
            target_id = (
                name_to_id.get(decoded_plus)
                or name_to_id.get(decoded_pct)
                or norm_to_id.get(normalize_name(decoded_plus))
                or norm_to_id.get(normalize_name(decoded_pct))
            )
            if target_id is not None:
                break

        if target_id is not None:
            stats["links_resolved"] += 1
            safe_fragment = html.escape(fragment, quote=True) if fragment else ""
            return f"href={quote}{target_id}{safe_fragment}{quote}"

        stats["links_unresolved"] += 1
        return f"href={quote}https://ncatlab.org/nlab/show/{raw_target}{quote}"

    text = RE_NLAB_SHOW.sub(replace_show_link, text)

    # 5. Any remaining root-relative /nlab/... or /nlabmeta/... URLs -> ncatlab.org
    text = RE_ROOT_RELATIVE_NLAB.sub(r'\1=\2https://ncatlab.org\3\2', text)

    return text


def build_all_pages_html(
    pages: list[tuple[str, str, Path]],
    categories: dict[str, list[tuple[str, str]]],
    home_id: str,
) -> str:
    """Generate an alphabetical All Pages + Categories index page."""
    grouped: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pid, name, _ in pages:
        first = name[0].upper()
        bucket = first if ("A" <= first <= "Z") else "#"
        grouped[bucket].append((pid, name))

    buckets = ["#"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
    present_buckets = [b for b in buckets if b in grouped]

    jump_links = " ".join(
        f'<a href="#sec_{"num" if b == "#" else b}">{html.escape(b)}</a>'
        for b in present_buckets
    )
    if categories:
        jump_links += ' &middot; <a href="#categories">Categories</a>'

    sections = []
    for b in present_buckets:
        sec_id = "sec_num" if b == "#" else f"sec_{b}"
        items = sorted(grouped[b], key=lambda t: t[1].lower())
        lis = "\n".join(
            f'  <li><a class="existingWikiWord" href="{pid}">{html.escape(name)}</a></li>'
            for pid, name in items
        )
        sections.append(
            f'<h2 id="{sec_id}">{html.escape(b)} ({len(items)})</h2>\n'
            f'<ul class="all-pages-list">\n{lis}\n</ul>'
        )

    cat_section = ""
    if categories:
        cat_items = sorted(categories.items(), key=lambda kv: kv[0].lower())
        cat_lis = "\n".join(
            f'  <li><a href="{category_slug(cat)}">{html.escape(cat)}</a> ({len(set(plist))})</li>'
            for cat, plist in cat_items
        )
        cat_section = (
            f'<h2 id="categories">Categories ({len(cat_items)})</h2>\n'
            f'<ul class="all-pages-list">\n{cat_lis}\n</ul>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>All Pages in nLab</title>
  <link href="../stylesheets/instiki.css" media="all" rel="stylesheet" type="text/css" />
  <link href="../stylesheets/nlab.css" media="all" rel="stylesheet" type="text/css" />
  <style type="text/css">
    .all-pages-nav {{ position: sticky; top: 0; background: #fff; padding: 0.4em 0; border-bottom: 1px solid #ddd; }}
    .all-pages-nav a {{ margin-right: 0.45em; color: #226622; text-decoration: none; font-weight: bold; }}
    .all-pages-list {{ column-width: 260px; column-gap: 1.5em; }}
  </style>
</head>
<body>
<div id="Container"><div id="Content">
  <h1 id="pageName"><span class="webName">nLab</span> All Pages ({len(pages):,})</h1>
  <div class="navigation">
    <a href="{home_id}">Home Page</a> | <b class="navOn">All Pages</b>
  </div>
  <div class="all-pages-nav">{jump_links}</div>
  {"".join(sections)}
  {cat_section}
</div></div>
</body>
</html>
"""


def build_category_html(cat_name: str, items: list[tuple[str, str]], home_id: str) -> str:
    """Generate an index page for a single nLab category."""
    unique_items = sorted(set(items), key=lambda t: t[1].lower())
    lis = "\n".join(
        f'  <li><a class="existingWikiWord" href="{pid}">{html.escape(name)}</a></li>'
        for pid, name in unique_items
    )
    escaped_cat = html.escape(cat_name)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Category: {escaped_cat} — nLab</title>
  <link href="../stylesheets/instiki.css" media="all" rel="stylesheet" type="text/css" />
  <link href="../stylesheets/nlab.css" media="all" rel="stylesheet" type="text/css" />
  <style type="text/css">
    .all-pages-list {{ column-width: 260px; column-gap: 1.5em; }}
  </style>
</head>
<body>
<div id="Container"><div id="Content">
  <h1 id="pageName"><span class="webName">nLab Category</span> {escaped_cat} ({len(unique_items)})</h1>
  <div class="navigation">
    <a href="{home_id}">Home Page</a> | <a href="all_pages">All Pages</a>
  </div>
  <ul class="all-pages-list">
{lis}
  </ul>
</div></div>
</body>
</html>
"""


def verify_zim(zim_path: Path) -> None:
    """Verify checksum, key entries, and fulltext search on the generated ZIM."""
    archive = Archive(zim_path)
    if not archive.check():
        raise RuntimeError(f"ZIM checksum verification failed for {zim_path}")

    main = archive.main_entry
    main_item = main.get_item()
    main_html = bytes(main_item.content).decode("utf-8", errors="replace")
    all_pages = archive.get_entry_by_path("p/all_pages")
    nlab_css = archive.get_entry_by_path("stylesheets/nlab.css")

    print("\nVerification:")
    print("  Checksum:        OK")
    print(f"  File size:       {zim_path.stat().st_size / (1024 * 1024):.1f} MB")
    print(f"  Article count:   {archive.article_count:,}")
    print(f"  Total entries:   {archive.all_entry_count:,}")
    print(f"  Main entry:      {main.path} -> {main_item.path} ({main_item.title}) — {len(main_html):,} chars")
    print(f"  All Pages entry: {all_pages.path} ({all_pages.title})")
    print(f"  CSS entry:       {nlab_css.path} ({len(bytes(nlab_css.get_item().content)):,} B)")
    if archive.has_fulltext_index:
        searcher = Searcher(archive)
        matches = searcher.search(Query().set_query("category")).get_estimated_matches()
        print(f"  Fulltext search: enabled ('category' -> ~{matches:,} matches)")
    else:
        print("  Fulltext search: disabled")


def resolve_repo_dir(repo_arg: Path | None) -> Path:
    """Choose the default nlab-content-html checkout directory."""
    if repo_arg is not None:
        return repo_arg
    if Path("pages").is_dir():
        return Path(".")
    return Path("nlab-content-html")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a ZIM file from nlab-content-html.")
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Path to nlab-content-html repo (default: . if ./pages exists, else ./nlab-content-html)",
    )
    parser.add_argument(
        "--clone",
        action="store_true",
        help="Shallow-clone nlab-content-html into --repo (or update it if already cloned)",
    )
    parser.add_argument(
        "--repo-url",
        default=DEFAULT_REPO_URL,
        help=f"Git URL used with --clone (default: {DEFAULT_REPO_URL})",
    )
    parser.add_argument(
        "--content-repo",
        type=Path,
        default=None,
        help="Optional local nlab-content (Markdown) checkout for [[!redirects ...]] aliases",
    )
    parser.add_argument(
        "--content-tarball-url",
        default=DEFAULT_CONTENT_TARBALL_URL,
        help=f"Tarball URL for nlab-content redirects (default: {DEFAULT_CONTENT_TARBALL_URL})",
    )
    parser.add_argument(
        "--refresh-redirects",
        action="store_true",
        help="Re-download redirects.json from nlab-content even if cached",
    )
    parser.add_argument(
        "--no-redirects",
        action="store_true",
        help="Skip loading nLab [[!redirects ...]] aliases",
    )
    parser.add_argument("--output", type=Path, default=Path("nlab.zim"), help="Output ZIM path (default: nlab.zim)")
    parser.add_argument("--assets-dir", type=Path, default=Path("_zim_assets"), help="Directory to cache downloaded CSS/JS")
    parser.add_argument("--date", default=None, help="Override ZIM Date metadata (YYYY-MM-DD)")
    parser.add_argument("--no-fetch", action="store_true", help="Do not download CSS/JS from network; use local cache or fallback")
    parser.add_argument("--strict-assets", action="store_true", help="Fail if any CSS/JS asset cannot be fetched")
    parser.add_argument("--keep-chrome", action="store_true", help="Keep original wiki nav bar and edit/history footer")
    parser.add_argument("--no-index", action="store_true", help="Disable full-text Xapian indexing (faster test builds)")
    parser.add_argument("--limit", type=int, default=None, help="Only include N pages (for quick smoke testing)")
    args = parser.parse_args()

    repo_dir = resolve_repo_dir(args.repo)
    if args.clone:
        clone_or_update_repo(repo_dir, args.repo_url)

    pages_dir = repo_dir / "pages"
    if not pages_dir.is_dir():
        print(
            f"Error: {pages_dir} does not exist.\n"
            f"Pass --clone to shallow-clone {DEFAULT_REPO_URL}, or pass --repo /path/to/nlab-content-html.",
            file=sys.stderr,
        )
        return 1

    snapshot_date = args.date or detect_snapshot_date(repo_dir)

    t0 = time.time()
    css_files, js_files = fetch_assets(
        args.assets_dir,
        no_fetch=args.no_fetch,
        strict_assets=args.strict_assets,
    )

    print(f"Scanning {pages_dir}...")
    pages, name_to_id, norm_to_id, home_id = scan_pages(pages_dir, limit=args.limit)
    print(f"Found {len(pages):,} pages (HomePage = p/{home_id}, snapshot = {snapshot_date}) in {time.time() - t0:.1f}s")

    active_redirects: list[tuple[str, str]] = []
    if not args.no_redirects:
        raw_redirects = fetch_redirects(
            assets_dir=args.assets_dir,
            content_repo=args.content_repo,
            tarball_url=args.content_tarball_url,
            no_fetch=args.no_fetch,
            strict_assets=args.strict_assets,
            refresh=args.refresh_redirects or (args.clone and not args.no_fetch),
        )
        kept_ids = {pid for pid, _, _ in pages}
        active_redirects = apply_redirects(raw_redirects, kept_ids, name_to_id, norm_to_id)
        if active_redirects:
            print(f"Applied {len(active_redirects):,} redirect aliases to link index")

    categories: dict[str, list[tuple[str, str]]] = defaultdict(list)
    stats = {"links_resolved": 0, "links_unresolved": 0}

    build_start = time.time()
    output_path = args.output.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Building {output_path}...")

    creator = Creator(output_path)
    creator.config_indexing(not args.no_index, "eng")
    creator.config_nbworkers(min(os.cpu_count() or 4, 8))

    with creator:
        creator.set_mainpath(f"p/{home_id}")
        creator.add_metadata("Name", "nlab_en_all")
        creator.add_metadata("Title", "nLab")
        creator.add_metadata(
            "Description",
            "Offline snapshot of the nLab wiki (mathematics, physics, and philosophy).",
        )
        creator.add_metadata("Language", "eng")
        creator.add_metadata("Creator", "nLab contributors")
        creator.add_metadata("Publisher", "nLab")
        creator.add_metadata("Date", snapshot_date)
        creator.add_metadata("Tags", "mathematics;physics;philosophy;wiki;nlab")
        creator.add_metadata("Scraper", "synkathairo/nlab-zim")
        creator.add_illustration(make_nlab_favicon_png(48), 48)

        # Bundle stylesheets and javascripts
        for fname, data in css_files.items():
            creator.add_item(
                StaticItem(f"stylesheets/{fname}", fname, "text/css; charset=utf-8", data, front_article=False)
            )
        for fname, data in js_files.items():
            if fname == "thm_numbering.js" and data:
                # Fix XHTML-only lowercase tagName check so section/theorem numbering works in HTML5
                data = data.replace(b'tag.tagName == "h2"', b'tag.tagName.toLowerCase() == "h2"')
            creator.add_item(
                StaticItem(f"javascripts/{fname}", fname, "application/javascript; charset=utf-8", data, front_article=False)
            )

        # Add HomePage redirect at root for convenience
        creator.add_redirection("HomePage", "HomePage", f"p/{home_id}", {Hint.FRONT_ARTICLE: False})

        # Add ZIM redirect entries for nLab [[!redirects ...]] aliases so title search finds them
        seen_redirect_paths: set[str] = set()
        for alias, target_id in active_redirects:
            rpath = f"r/{redirect_slug(alias)}"
            if rpath in seen_redirect_paths:
                continue
            seen_redirect_paths.add(rpath)
            creator.add_redirection(rpath, alias, f"p/{target_id}", {Hint.FRONT_ARTICLE: True})

        # Stream all nLab pages
        total = len(pages)
        for idx, (page_id, name, html_path) in enumerate(pages, start=1):
            raw_html = html_path.read_text(encoding="utf-8", errors="replace")
            rewritten = rewrite_html(
                raw_html=raw_html,
                page_id=page_id,
                home_id=home_id,
                name_to_id=name_to_id,
                norm_to_id=norm_to_id,
                keep_chrome=args.keep_chrome,
                categories_out=categories,
                page_name=name,
                stats=stats,
            )
            title = "nLab" if page_id == home_id else name
            creator.add_item(
                StaticItem(f"p/{page_id}", title, "text/html; charset=utf-8", rewritten, front_article=True)
            )
            if idx % 2000 == 0 or idx == total:
                elapsed = time.time() - build_start
                print(f"  processed {idx:,}/{total:,} pages ({elapsed:.1f}s)")

        # Add generated All Pages and Category index pages
        all_pages_html = build_all_pages_html(pages, categories, home_id)
        creator.add_item(
            StaticItem("p/all_pages", "All Pages", "text/html; charset=utf-8", all_pages_html, front_article=True)
        )
        for cat_name, items in sorted(categories.items(), key=lambda kv: kv[0].lower()):
            cat_html = build_category_html(cat_name, items, home_id)
            creator.add_item(
                StaticItem(
                    f"p/{category_slug(cat_name)}",
                    f"Category: {cat_name}",
                    "text/html; charset=utf-8",
                    cat_html,
                    front_article=False,
                )
            )

        print("Finalizing ZIM compression and search index...")

    total_time = time.time() - t0
    print(f"Done in {total_time:.1f}s!")
    unresolved_label = "missing/unmatched" if active_redirects else "redirects/missing"
    print(
        f"Internal links: {stats['links_resolved']:,} resolved locally, "
        f"{stats['links_unresolved']:,} pointed to ncatlab.org ({unresolved_label}); "
        f"{len(seen_redirect_paths):,} ZIM redirects added"
    )
    verify_zim(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
