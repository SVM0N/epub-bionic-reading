# epub-bionic-reading

Convert any EPUB to [Bionic Reading](https://bionic-reading.com/) format. Bolds the leading portion of each word to create visual anchor points, helping focus-impaired readers stay on track.

## Usage

```bash
python3 bionic_epub.py book.epub                          # → book_bionic.epub
python3 bionic_epub.py book.epub -o out.epub
python3 bionic_epub.py book.epub --fixation 0.5 --opacity 0.4 -v
```

## Options

| Flag | Default | Description |
|---|---|---|
| `-o` / `--output` | `<input>_bionic.epub` | Output path |
| `--fixation` / `-f` | `0.4` | Fraction of each word to bold (0.0–1.0) |
| `--min-length` / `-m` | `4` | Skip words shorter than N letters |
| `--opacity` / `-p` | `1.0` | Opacity of the non-bolded suffix (1.0 = no dimming) |
| `--verbose` / `-v` | off | Print per-file progress |

## Install dependencies

```bash
pip install -r requirements.txt
```

Requires Python 3.12+.

## How it works

For each word with ≥ `min-length` alphabetic characters:

```
bold_chars = ceil(word_length × fixation_ratio)

Bionic  →  <strong>Bio</strong>nic
Reading →  <strong>Rea</strong>ding
```

With `--opacity 0.4`:

```
Bionic  →  <strong>Bio</strong><span style="opacity:0.40">nic</span>
```

Code, pre, script, and EPUB metadata blocks are left untouched. The output EPUB gets a fresh UUID so it imports cleanly alongside the original in Apple Books.
