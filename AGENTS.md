# Agent Instructions

- Preserve existing code comments when modifying files in this repository.
- Follow PEP 8 styling for Python files unless existing context dictates otherwise.
- Use two-space indentation for YAML files under `.github/`.
- Prefer adding or updating automated tests or workflows when introducing new build steps.
- Run `python mdconv.py -h` after significant code changes to ensure the CLI remains operational.

## Project Overview

`mdconv.py` converts GitBook-style Markdown documentation into PDF and EPUB. It reads `SUMMARY.md` for the file list, renders Markdown to HTML via mistune, converts LaTeX formulas to SVG images, and produces final output with WeasyPrint (PDF) and EbookLib (EPUB).

## Architecture

- **Entry point**: `main()` → `prepare_build_dir()` → `combine_markdown_to_html_parallel()` → WeasyPrint PDF + EbookLib EPUB
- **Formula pipeline**: `preprocess_formulas()` → `render_latex_to_svg()` → xelatex `-no-pdf` → XDV → dvisvgm → SVG → `<img>` tag; rendered SVGs are cached persistently in `~/.cache/mdconv/formulas` (override via `MDCONV_FORMULA_CACHE`) so repeated builds skip re-rendering
- **Image pipeline**: `convert_local_paths_worker()` handles local copy tasks and remote image downloads; local images are contained to `docdir`, remote images are limited to public http(s) hosts, 20 MiB, known image formats, validated redirects and a post-connect peer check. `build_pdf_url_fetcher()` applies the same policy at PDF render time with redirects disabled; `--no-remote-images` disables remote fetches entirely
- **Navigation**: PDF gets a typeset table of contents page (built from body headings by `build_toc_page`, page numbers via `target-counter`, cover and TOC excluded from page numbering) plus sidebar bookmarks whose depth is controlled by `--bookmark-depth` (Markdown heading level, default 2 → `build_bookmark_css` writes the rules into `pdf.html`); the source TOC files (`mu-lu.md`, `SUMMARY.md`) are excluded from the body and never typeset as a page. EPUB uses its generated `nav`, DOCX inserts a Word TOC field. The TOC page only exists in `pdf.html`; `final.html` (EPUB/DOCX input) has no TOC page
- **Styling**: `start.html` contains all CSS (including `.formula-display` / `.formula-inline` for rendered formulas, heading `bookmark-level` rules, and the named `@page cover` used to hide the cover page number); `absolutize_pdf_assets()` rewrites its `../fonts/` and `../highlight.css` URLs to `file://` in `pdf.html` so the bundled fonts resolve even when `-o` points outside the repository
- **Multi-process**: `ProcessPoolExecutor` is used for Markdown→HTML, path conversion, and image copying
- **PDF/A-4 output**: `pdf_version="2.0"` + `pdf_variant="pdf/a-4u"`; `_patch_pdfa4_output()` wraps WeasyPrint internals to close four ISO 19005-4 gaps (drop `pdfaid:conformance` for base level, add `pdfaid:rev="2020"`, sanitize NaN coordinates in `pydyf._to_bytes`, force `Interpolate` false)
- **PDF/UA-1 output**: a second render with `pdf_version="1.7"` + `pdf_variant="pdf/ua-1"` writes `final-ua.pdf` (tagged, `/StructTreeRoot`, `/Lang`); PDF/A variants carry no tags, so the two files are rendered separately. It is **opt-in**: `make_pdf_ua` defaults to False and `--pdf-ua` enables it
- **Figures and footnotes**: `CustomRenderer.image()` wraps images in `<figure>` with per-file numbering (`图 N：alt`); mistune's `footnotes` plugin handles `[^1]` references
- **EPUB styling**: `strip_epub_css()` removes `@page` / `bookmark-*` / `page:` rules before packaging `css/main.css` — readers cannot parse paged media (EPUBCheck CSS-008)

## Key Files

| File | Purpose |
|---|---|
| `mdconv.py` | Main conversion script |
| `start.html` | HTML template with CSS styles |
| `requirements.txt` | Python dependencies |
| `requirements-dev.txt` | Test-only dependencies (`pypdf`, `pillow`) |
| `constraints.txt` | Exact pins used by CI (`pip -c`) for reproducible builds |
| `tools/mathjax/render.mjs` | Optional MathJax 4 + Bun renderer (run `bun install` in that directory) |
| `tests/test_mdconv.py` | Regression tests (`python -m unittest discover -s tests`) |
| `tests/build_pdfa_sample.py` | Builds the minimal sample PDF validated in CI |
| `tests/verapdf_cli.py` | Downloads veraPDF CLI (cached) and validates a PDF (`-f 4` for PDF/A-4, `-f ua1` for PDF/UA-1) |
| `tests/epubcheck_cli.py` | Downloads EPUBCheck 5.2.1 (cached) and validates an EPUB |
| `AGENTS.md` | This file — AI agent instructions |

## Dependencies

### Python (pip / requirements.txt)

Direct dependencies are pinned to the current release with a major-version
ceiling (`~=`) because `_patch_pdfa4_output()` monkeypatches WeasyPrint
internals; never let a major bump in silently. Dependabot watches every
`.txt` file, including `requirements-dev.txt`. CI additionally installs with
`-c constraints.txt`, which pins exact versions (including PyInstaller) for
reproducible release builds; update both files together. `--require-hashes`
is not enabled yet, so constraints protect against silent version drift, not
against a replaced artifact at the same version.

- `weasyprint~=70.0` — PDF generation (includes CairoSVG for SVG rendering)
- `mistune~=3.4` — Markdown to HTML
- `pygments~=2.21` — Code syntax highlighting
- `EbookLib~=0.21` — EPUB generation
- `beautifulsoup4~=4.15` — HTML parsing
- `python-docx~=1.2` — Word (OOXML) generation
- `requirements-dev.txt` — test-only additions: `pypdf` (PDF assertions) and
  `pillow` (generating a mislabelled JPEG in the fixture)

No Python package is needed for formula rendering — it uses system tools (LaTeX + dvisvgm) or the optional MathJax + Bun backend.

### Node/Bun (optional, MathJax formula backend)

- `tools/mathjax/package.json` pins `@mathjax/src` 4.1.3; run `bun install` there.
- The renderer imports MathJax source modules instead of the `tex-svg` bundle: the bundle preloads `a11y/sre`, whose speech worker crashes under Bun (`fetch() URL is invalid`).
- Requirements: `bun` on PATH and `tools/mathjax/node_modules` present. `MDCONV_MATHJAX_RENDERER` can point at another copy of `render.mjs`; an empty value disables the backend.

### System (optional, for LaTeX formula support)

- **LaTeX engine**: xelatex (preferred, CJK support) > lualatex > pdflatex
- **dvisvgm**: converts DVI/XDV to SVG (included in standard TeX distributions)
  - Windows: MiKTeX (`winget install MiKTeX.MiKTeX`) — dvisvgm included
  - Ubuntu: `sudo apt install texlive-xetex texlive-lang-chinese fonts-wqy-microhei` — dvisvgm included in `texlive-extra-utils`
  - FreeBSD: `pkg install texlive-xetex` — dvisvgm included

Formula rendering is **gracefully degraded**: with no usable backend the formulas are left as raw `$$...$$` text in the output.

## Formula Rendering Details

- Backend selection (`--formula-engine`): `auto` (default) → LaTeX if present, otherwise MathJax for formulas without CJK, otherwise raw text; `latex` / `mathjax` force one backend. The policy reaches workers through `MDCONV_FORMULA_ENGINE`.
- Display formulas (`$$...$$`) → `<img class="formula-display">` (block, centered, SVG vector)
- Inline formulas (`$...$`) → `<img class="formula-inline">` (inline, height 1.2em, SVG vector)
- Code blocks (`` ```...``` `` and `` `...` ``) are protected from formula substitution
- Each formula is hashed (full SHA-256) for caching — re-rendering is skipped if the SVG already exists. MathJax results use `formula_mathjax_<hash>.svg`, LaTeX keeps the historical `formula_<hash>.svg`, so switching backends never reuses the wrong file. Existing MD5-named cache entries are ignored once after the SHA-256 switch
- CJK-containing formulas require xelatex/lualatex with `ctex` package; pdflatex will fail for CJK. MathJax's newcm font has no CJK glyphs, so `auto` leaves those formulas raw
- LaTeX SVG output uses `--no-fonts` in dvisvgm; MathJax uses `fontCache: 'none'` and converts `ex` dimensions to `pt` inside `render.mjs` (WeasyPrint resolves `pt` reliably)

## CI/CD

- `.github/workflows/build-binaries.yml` — builds PyInstaller binaries on Python 3.15 for Ubuntu, Windows (x64/arm64), and FreeBSD 15.1 (ZFS image, py312 packages); macOS is out of the support matrix. Every job runs the produced binary on its own platform (`-h` plus a real export, asserting `%PDF-2.0`); pushing a `[0-9]*` tag publishes the artifacts plus `SHA-256SUMS` and `BUILD-INFO.txt` to a GitHub Release, and a failing platform blocks the release
- `.github/workflows/tests.yml` — runs the full unittest suite on Python 3.15 with Bun 1.4.5 installed (`oven-sh/setup-bun` + `bun install --frozen-lockfile --ignore-scripts` in `tools/mathjax`), builds a sample (PDF + PDF/UA + EPUB) and validates it with veraPDF (PDF/A-4 `-f 4`, PDF/UA-1 `-f ua1`) and EPUBCheck
- `.github/dependabot.yml` — daily dependency updates for GitHub Actions and pip
- WeasyPrint is imported lazily in `main()` (it dlopens pango at import time), so CLI/HTML/EPUB/DOCX work on platforms without GTK
