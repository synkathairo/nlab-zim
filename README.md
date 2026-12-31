# nlab-zim

Builds an offline [Kiwix](https://kiwix.org/) `.zim` archive of the [nLab](https://ncatlab.org/nlab/show/HomePage) wiki from [`ncatlab/nlab-content-html`](https://github.com/ncatlab/nlab-content-html).

## Features

- Packages all ~20,800+ nLab pages with native MathML and inline SVG diagrams into a single compressed `.zim` (~66 MB) with full-text search and title autocomplete
- Rewrites internal `/nlab/show/...` links (and `https://ncatlab.org/nlab/show/...` links) to relative offline paths, including `[[!redirects ...]]` aliases streamed from [`ncatlab/nlab-content`](https://github.com/ncatlab/nlab-content), `∞` ↔ `infinity` normalization, and slash-containing titles, and registers ZIM redirects so aliases show up in Kiwix title search
- Bundles nLab's stylesheets and JavaScript from [`ncatlab/nlab`](https://github.com/ncatlab/nlab/tree/master/public) (including patched `thm_numbering.js` so automatic section and theorem numbering works in HTML5 Kiwix viewers)
- Strips online-only edit/search/history chrome and generates an alphabetical **All Pages** index plus per-category index pages
- Verifies ZIM checksum and search index after building

## Quick Start (Local)

Requires [`uv`](https://docs.astral.sh/uv/) and `git`. No manual Python package installation is needed—`uv run` fetches a compatible Python and `libzim` automatically.

```bash
# Shallow-clone (or update) ncatlab/nlab-content-html and build nlab.zim
uv run build_nlab_zim.py --clone
```

If you already have a local checkout of `nlab-content-html`:

```bash
uv run build_nlab_zim.py --repo /path/to/nlab-content-html --output nlab.zim
```

### Useful Options

| Flag | Description |
| --- | --- |
| `--clone` | Shallow-clone `ncatlab/nlab-content-html` into `--repo` (or fast-forward/reset if already cloned) |
| `--repo PATH` | Path to an existing `nlab-content-html` checkout (default: `./nlab-content-html`) |
| `--content-repo PATH` | Optional local `nlab-content` (Markdown) checkout for `[[!redirects ...]]` aliases (otherwise streamed from GitHub and cached in `_zim_assets/redirects.json`) |
| `--refresh-redirects` | Force re-downloading `redirects.json` from `nlab-content` even if cached |
| `--no-redirects` | Skip loading nLab `[[!redirects ...]]` aliases |
| `--output PATH` | Output `.zim` file path (default: `nlab.zim`) |
| `--assets-dir PATH` | Cache directory for downloaded CSS/JS and `redirects.json` (default: `_zim_assets`) |
| `--strict-assets` | Exit with an error if any CSS/JS asset or redirect index fails to download |
| `--no-fetch` | Skip network downloads; use cached assets or built-in fallback CSS |
| `--keep-chrome` | Keep original online wiki navigation bar and edit/history footer |
| `--limit N` | Build a small test ZIM with only `N` pages |
| `--no-index` | Skip Xapian full-text indexing (faster test builds) |

## Automated Builds (GitHub Actions)

[`.github/workflows/build-zim.yml`](.github/workflows/build-zim.yml) runs automatically on the **1st of each month** (and can be triggered anytime via **Actions → Build nLab ZIM → Run workflow**).

It shallow-clones `ncatlab/nlab-content-html`, builds and verifies `nlab_en_all_YYYY-MM.zim` with `--strict-assets`, and publishes the `.zim` file and `SHA256SUMS.txt` to **GitHub Releases**.

## Build with Docker

The GHCR image is a builder: each run can clone the latest `ncatlab/nlab-content-html` and create a fresh ZIM. The output directory must be mounted so the archive is available on the host:

```bash
mkdir -p output
docker run --rm -v "$PWD/output:/out" ghcr.io/synkathairo/nlab-zim:latest
```

By default, the image clones the latest `ncatlab/nlab-content-html` and writes `/out/nlab.zim`. Override the default arguments after the image name when you need a smaller test build, for example `--clone --limit 10 --no-index --output /out/smoke.zim`. `.github/workflows/test-container.yml` runs a quick smoke build on pull requests and pushes to `main`; its manual run defaults to a full ZIM build. The image is published by `.github/workflows/publish-container.yml` on pushes to `main`, version tags (`v*`), or a manual workflow run. `latest` tracks `main`; version tags are also published as matching image tags.
