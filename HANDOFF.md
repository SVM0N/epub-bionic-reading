# bionic_epub.py — Claude Code Handoff

## What this is

CLI tool that converts EPUB files to Bionic Reading format. Bionic Reading bolds the leading portion of each word to create visual anchor points ("fixation points"), which helps focus-impaired readers stay on track without re-reading lines.

Single file, no package structure, stdlib + `beautifulsoup4` + `lxml`.

---

## Usage

```bash
python3 bionic_epub.py book.epub                          # → book_bionic.epub
python3 bionic_epub.py book.epub -o out.epub
python3 bionic_epub.py book.epub --fixation 0.5 --opacity 0.4 -v
```

**Flags:**

| Flag | Default | Meaning |
|---|---|---|
| `--fixation` / `-f` | `0.4` | Fraction of each word to bold (ceiling). 0.4 = 40% |
| `--min-length` / `-m` | `4` | Skip words shorter than N alphabetic chars |
| `--opacity` / `-p` | `1.0` | Opacity of the non-bolded suffix. 1.0 = no dimming |
| `--verbose` / `-v` | off | Print per-file progress |

---

## Architecture

```
main()
  └── convert_epub()               # orchestrates the pipeline
        ├── zipfile.ZipFile        # unpack EPUB to tempdir
        ├── find_opf()             # META-INF/container.xml → .opf path
        ├── find_content_files()   # parse OPF manifest → list of XHTML paths
        ├── process_html_content() # per-file: parse → walk text nodes → rewrite
        │     ├── BeautifulSoup (lxml-xml / lxml)
        │     ├── bionify_text()   # tokenise text, apply bionic per word
        │     │     └── apply_bionic_to_word()
        │     │           └── bold_count()   # ceil(len * ratio)
        │     └── soup.encode(formatter='minimal')
        └── zipfile.ZipFile        # repack; mimetype first, uncompressed
```

### Core algorithm — `bold_count(word, ratio)`

```python
max(1, math.ceil(len(word) * ratio))
```

Always at least 1. Applied to the alphabetic core of the token only — surrounding punctuation is stripped, preserved, and re-attached after bolding.

### Output HTML per word

```html
<strong>Bio</strong>nic                       # opacity=1.0 (no dimming)
<strong>Bio</strong><span style="opacity:0.40">nic</span>  # opacity=0.4
```

### Text node processing

- Collects all `NavigableString` nodes first, then mutates — avoids iterator invalidation.
- Inserts replacement nodes before the original via `node.insert_before()`, then calls `node.extract()`.
- Fragment parsing: uses a plain `lxml` (not `lxml-xml`) parser for the fragment even when the host document is XHTML, then pulls children from `fragment.find('body')`.

### What gets skipped

`SKIP_TAGS` controls which subtrees are left untouched:

```python
SKIP_TAGS = {
    'script', 'style', 'code', 'pre', 'kbd', 'samp', 'var',
    'head', 'title', 'meta', 'link',
    'dc:title', 'dc:creator', 'dc:description',
}
```

Ancestor-checked: any text node whose parent chain contains a skip tag is left alone.

### EPUB repacking

EPUB spec requires `mimetype` to be the first file in the ZIP and written uncompressed (`ZIP_STORED`). Everything else uses `ZIP_DEFLATED`. Violating this breaks ebook validators and some readers.

---

## Bugs fixed (session 2)

**macOS tempdir symlink** — `Path(tmpdir)` under macOS returns `/var/folders/...` which is a symlink to `/private/var/folders/...`. `.resolve()` on child paths returns the real path, causing `relative_to(epub_root)` to raise `ValueError`. Fixed by calling `.resolve()` on `tmpdir` immediately after creation.

**lxml-xml self-closing non-void elements** — `lxml-xml` serialises empty elements as `<a/>`, `<div/>`, etc. Apple Books uses WebKit's HTML5 parser, which treats `<a/>` as an *unclosed opening tag*, corrupting the entire DOM. Fixed by post-processing the serialised XHTML with a regex that expands `<tag/>` → `<tag></tag>` for every non-void element (void elements like `<br/>`, `<img/>`, `<meta/>` are left alone). See `_expand_empty_elements()`.

**Apple Books duplicate UUID rejection** — Apple Books identifies books by their `dc:identifier`. If the output EPUB carries the same UUID as the original already in the library, Books rejects the file with "formatted incorrectly" before even parsing content. Fixed by `patch_opf_identifier()` which rewrites the `dc:identifier` with a fresh `uuid.uuid4()` before repacking.

---

## Known limitations / good next tasks

**1. Fragment parser mismatch (most impactful bug risk)**
The replacement fragment is always parsed with plain `lxml` (HTML mode), even when the host document is XHTML. This is intentional to avoid `lxml-xml` serialising `<strong/>` as a self-closing void tag, but it means the fragment goes through an HTML normalisation pass. In practice this is fine for `<strong>` and `<span>`, but could cause issues with XHTML-specific constructs inside the bionic fragment if the algorithm ever emits more complex markup.

**2. `__copy__` on NavigableString**
The node copy path uses `rnode.__copy__()` if available, otherwise falls back to `rnode.extract()`. The extract fallback mutates the fragment, which works here but is fragile — if BS4 ever changes iteration order this could silently drop nodes. A cleaner approach would be `copy.copy(rnode)`.

**3. Encoding detection is shallow**
Reads only the first 500 bytes for an `encoding=...` declaration. Sufficient for well-formed XHTML but won't catch `<meta charset>` in HTML5-style files. Most real EPUBs use UTF-8 so this rarely matters.

**4. No batch mode**
Currently processes one EPUB at a time. Adding `glob`/directory input to `main()` would be trivial.

**5. No CSS injection for reader-level styling**
Opacity is baked into inline `style` attributes. A cleaner approach for real EPUB readers would be to inject a CSS rule into the EPUB's stylesheet (`.bionic-dim { opacity: 0.4 }`) and use a class instead. This would allow readers to override the style.

**6. Calibre DRM**
DRM-locked EPUBs from Kindle or Adobe will fail silently — the ZIP unpacks but content is encrypted. There's no workaround in-scope; just document it.

**7. No idempotency guard**
Running the tool twice on the same file will double-bold (the `<strong>` tag text will get wrapped again). Could be fixed by checking for existing `<strong>` children in text nodes before processing.

---

## Dependencies

```
beautifulsoup4>=4.12
lxml>=5.0
```

Python 3.12+ required for `Path | None` union syntax in type hints. To support 3.10/3.11, replace `Path | None` with `Optional[Path]` from `typing`.

---

## Test coverage (manual, no test file yet)

Verified during dev session:

- `bold_count` table: 1–13 letter words at ratio 0.4 — all correct
- Punctuation handling: `"Reading"`, `world,`, `forest.` — prefix/suffix preserved
- `<pre><code>` block — untouched
- `<blockquote>` text — processed
- OPF manifest parsing — finds `application/xhtml+xml` items
- EPUB repacking — `mimetype` first, uncompressed
- Two-chapter test EPUB — both chapters processed, output valid ZIP

No pytest suite exists yet. If adding one, start with `test_bold_count`, `test_apply_bionic_to_word`, and a round-trip test using the minimal EPUB construction from the dev session.
