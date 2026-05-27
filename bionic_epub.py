#!/usr/bin/env python3
"""
bionic_epub.py -- Convert EPUB files to Bionic Reading format.

Bionic Reading bolds the first portion of each word (a "fixation point"),
letting the brain complete the word from context. This reduces cognitive
load and helps readers with ADHD stay anchored in long texts.

Usage:
    python3 bionic_epub.py input.epub
    python3 bionic_epub.py input.epub -o output.epub
    python3 bionic_epub.py input.epub --fixation 0.4 --min-length 4
    python3 bionic_epub.py input.epub --opacity 0.35

Algorithm:
    bold_chars = ceil(word_length * fixation_ratio)
    <strong>first N chars</strong><span style="opacity:X">rest</span>
"""

import argparse
import math
import os
import re
import shutil
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, NavigableString, Tag


# ---------------------------------------------------------------------------
# Core bionic-reading logic
# ---------------------------------------------------------------------------

def bold_count(word: str, ratio: float) -> int:
    """
    How many leading characters to bold for a given word.

    The ratio is the fraction of the word length to bold (ceiling division).
    A ratio of 0.4 means 40% of the word, rounded up.

    Examples (ratio=0.4):
        'a'        -> 1   (single chars always get 1)
        'in'       -> 1
        'the'      -> 2
        'word'     -> 2
        'brain'    -> 2
        'bionic'   -> 3
        'reading'  -> 3
        'fixation' -> 4
    """
    n = len(word)
    if n == 0:
        return 0
    return max(1, math.ceil(n * ratio))


def apply_bionic_to_word(word: str, ratio: float, opacity: float) -> str:
    """
    Given a plain word string, return an HTML snippet with the
    bold prefix and optionally dimmed suffix.

    Returns plain string for words that should not be bolded (punctuation-only,
    empty strings).
    """
    # Strip surrounding punctuation for length check, but preserve it.
    # We want to measure only the alphabetic "core" of the word.
    # Regex: leading punct | alpha core | trailing punct
    m = re.fullmatch(r'(\W*?)([A-Za-z\u00C0-\u024F\u0400-\u04FF]+)(\W*)', word)
    if not m:
        # No alphabetic content -- return as-is (numbers, pure punctuation, etc.)
        return word

    prefix_punct = m.group(1)   # e.g. opening quote "
    core         = m.group(2)   # e.g. "Reading"
    suffix_punct = m.group(3)   # e.g. trailing comma ,

    n_bold = bold_count(core, ratio)
    bold_part = core[:n_bold]
    dim_part  = core[n_bold:]

    # Build the HTML
    result = prefix_punct
    result += f'<strong>{bold_part}</strong>'
    if dim_part:
        if opacity < 1.0:
            result += f'<span style="opacity:{opacity:.2f}">{dim_part}</span>'
        else:
            result += dim_part
    result += suffix_punct
    return result


def bionify_text(text: str, ratio: float, min_length: int, opacity: float) -> str:
    """
    Take a plain text string and return an HTML string with bionic formatting.

    Splits on whitespace tokens (preserving spacing), applies bionic to each
    word that meets the minimum length requirement.
    """
    # Tokenise preserving spaces. We split on whitespace boundaries but keep
    # the separators so we can reconstruct spacing faithfully.
    tokens = re.split(r'(\s+)', text)
    parts = []
    for token in tokens:
        if re.match(r'\s+', token):
            # Whitespace: preserve as-is
            parts.append(token)
        else:
            # Word token: check alphabetic length
            alpha_len = len(re.findall(r'[A-Za-z\u00C0-\u024F\u0400-\u04FF]', token))
            if alpha_len >= min_length:
                parts.append(apply_bionic_to_word(token, ratio, opacity))
            else:
                parts.append(token)
    return ''.join(parts)


# ---------------------------------------------------------------------------
# HTML/XHTML processing
# ---------------------------------------------------------------------------

# HTML5 void elements — self-closing <tag/> is valid for these only.
# Everything else must use explicit <tag></tag> or Apple Books (WebKit HTML5
# parser) will treat <foo/> as an unclosed opening tag and break the DOM.
_VOID_ELEMENTS = frozenset({
    b'area', b'base', b'br', b'col', b'embed', b'hr', b'img', b'input',
    b'link', b'meta', b'param', b'source', b'track', b'wbr',
})

_SELF_CLOSING_RE = re.compile(rb'<([A-Za-z][A-Za-z0-9:.-]*)((?:[^>"\']|"[^"]*"|\'[^\']*\')*)/>')

def _expand_empty_elements(content: bytes) -> bytes:
    """Expand <tag/> → <tag></tag> for non-void elements (HTML5 compatibility)."""
    def _replace(m: re.Match) -> bytes:
        tag_name = m.group(1)
        local = tag_name.split(b':')[-1].lower()
        if local in _VOID_ELEMENTS:
            return m.group(0)
        return b'<' + tag_name + m.group(2) + b'></' + tag_name + b'>'
    return _SELF_CLOSING_RE.sub(_replace, content)


# Tags whose text content should NOT be touched (metadata, scripts, etc.)
SKIP_TAGS = {
    'script', 'style', 'code', 'pre', 'kbd', 'samp', 'var',
    'head', 'title', 'meta', 'link',
    # EPUB-specific metadata
    'dc:title', 'dc:creator', 'dc:description',
}

def should_skip(tag: Tag) -> bool:
    """Return True if this tag's text should be left alone."""
    name = tag.name.lower() if tag.name else ''
    # Strip namespace prefix for comparison
    local_name = name.split(':')[-1]
    return local_name in SKIP_TAGS


def process_html_content(html_bytes: bytes, ratio: float, min_length: int,
                          opacity: float, is_xhtml: bool = True) -> bytes:
    """
    Parse an HTML/XHTML file, walk all NavigableString text nodes,
    and replace each with bionic-formatted HTML fragments.

    Returns the modified file content as bytes.
    """
    # Detect encoding from XML declaration or meta charset
    encoding = 'utf-8'
    enc_match = re.search(rb'encoding=["\']([^"\']+)["\']', html_bytes[:500])
    if enc_match:
        encoding = enc_match.group(1).decode('ascii', errors='replace')

    parser = 'lxml-xml' if is_xhtml else 'lxml'
    soup = BeautifulSoup(html_bytes, parser)

    # Walk all NavigableString nodes (actual text content)
    # We collect them first to avoid mutation-during-iteration issues.
    text_nodes = []
    for node in soup.descendants:
        if not isinstance(node, NavigableString):
            continue
        # Check ancestors for skip tags
        skip = False
        for parent in node.parents:
            if isinstance(parent, Tag) and should_skip(parent):
                skip = True
                break
        if skip:
            continue
        # Skip whitespace-only nodes
        if not node.strip():
            continue
        text_nodes.append(node)

    # Now replace each text node with a bionic-formatted fragment
    for node in text_nodes:
        original = str(node)
        bionic_html = bionify_text(original, ratio, min_length, opacity)

        if bionic_html == original:
            # No change (e.g. all words below min_length)
            continue

        # Parse the bionic HTML into a soup fragment and insert it
        fragment = BeautifulSoup(bionic_html, 'lxml')
        # lxml wraps in <html><body>; we want only the inner nodes
        body = fragment.find('body')
        if body is None:
            continue

        replacement_nodes = list(body.children)
        if not replacement_nodes:
            continue

        # Insert each replacement node before the original, then remove original
        for rnode in replacement_nodes:
            rnode_copy = rnode.__copy__() if hasattr(rnode, '__copy__') else rnode.extract()
            node.insert_before(rnode_copy)
        node.extract()

    # Serialise back
    # 'minimal' formatter: escapes &, <, > but preserves attribute quote style.
    # Works for both lxml and lxml-xml parsers in all BS4 versions.
    result = soup.encode(encoding=encoding, formatter='minimal')
    # lxml-xml collapses empty non-void elements to <tag/>, which breaks
    # Apple Books (WebKit parses XHTML as HTML5 and treats <a/> as unclosed).
    if is_xhtml:
        result = _expand_empty_elements(result)
    return result


# ---------------------------------------------------------------------------
# EPUB processing
# ---------------------------------------------------------------------------

XHTML_EXTENSIONS = {'.xhtml', '.html', '.htm', '.xml'}
XHTML_MEDIA_TYPES = {
    'application/xhtml+xml',
    'text/html',
}


def find_content_files(opf_path: Path, epub_root: Path) -> list[Path]:
    """
    Parse the OPF manifest to find all content document paths.
    Returns absolute paths relative to epub_root.
    """
    try:
        tree = ET.parse(opf_path)
        root = tree.getroot()
    except ET.ParseError:
        return []

    # OPF namespace (OPF 2 or 3)
    # Namespace-agnostic search using local name matching
    content_files = []
    opf_dir = opf_path.parent

    for elem in root.iter():
        local = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
        if local == 'item':
            media_type = elem.get('media-type', '')
            href = elem.get('href', '')
            if media_type in XHTML_MEDIA_TYPES and href:
                # href is relative to OPF file location
                full_path = (opf_dir / href).resolve()
                if full_path.exists():
                    content_files.append(full_path)

    return content_files


def find_opf(epub_root: Path) -> Path | None:
    """Locate the OPF package file via META-INF/container.xml."""
    container_path = epub_root / 'META-INF' / 'container.xml'
    if not container_path.exists():
        return None
    try:
        tree = ET.parse(container_path)
        root = tree.getroot()
        for elem in root.iter():
            local = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
            if local == 'rootfile':
                full_path = elem.get('full-path', '')
                if full_path:
                    return (epub_root / full_path).resolve()
    except ET.ParseError:
        pass
    return None


def patch_opf_identifier(opf_path: Path) -> None:
    """Replace the EPUB unique identifier with a new UUID so Apple Books
    treats the bionic output as a distinct book from the original."""
    raw = opf_path.read_bytes()
    new_id = str(uuid.uuid4())
    # Replace any urn:uuid:... value inside a dc:identifier element
    patched = re.sub(
        rb'(<dc:identifier\b[^>]*>)[^<]*(</dc:identifier>)',
        lambda m: m.group(1) + new_id.encode() + m.group(2),
        raw,
    )
    if patched == raw:
        # Fallback: no dc:identifier found; insert one after <metadata ...>
        patched = re.sub(
            rb'(<metadata\b[^>]*>)',
            rb'\1<dc:identifier id="bionic-uuid">' + new_id.encode() + rb'</dc:identifier>',
            raw, count=1,
        )
    opf_path.write_bytes(patched)


def convert_epub(input_path: str, output_path: str, ratio: float,
                 min_length: int, opacity: float, verbose: bool = False) -> None:
    """
    Main conversion pipeline:
    1. Unzip EPUB to temp directory
    2. Locate OPF and enumerate content documents
    3. Process each XHTML file with bionic formatting
    4. Repack into a new EPUB
    """
    input_path  = Path(input_path).resolve()
    output_path = Path(output_path).resolve()

    if not input_path.exists():
        print(f"Error: input file not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    if not zipfile.is_zipfile(input_path):
        print(f"Error: {input_path.name} is not a valid EPUB/ZIP file.", file=sys.stderr)
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix='bionic_epub_') as tmpdir:
        tmpdir = Path(tmpdir).resolve()
        epub_root = tmpdir / 'epub'

        # --- 1. Unzip ---
        if verbose:
            print(f"  Extracting {input_path.name}...")
        with zipfile.ZipFile(input_path, 'r') as zf:
            zf.extractall(epub_root)

        # --- 2. Locate content files ---
        opf_path = find_opf(epub_root)
        if opf_path is None:
            # Fallback: scan for any OPF file
            opf_candidates = list(epub_root.rglob('*.opf'))
            if opf_candidates:
                opf_path = opf_candidates[0]
            else:
                print("Error: could not locate OPF package file in EPUB.", file=sys.stderr)
                sys.exit(1)

        if verbose:
            print(f"  OPF found: {opf_path.relative_to(epub_root)}")

        # Give the output a fresh UUID so Apple Books doesn't confuse it
        # with the original already in the library.
        patch_opf_identifier(opf_path)

        content_files = find_content_files(opf_path, epub_root)

        if not content_files:
            # Fallback: just process all XHTML files we can find
            if verbose:
                print("  No content files in manifest -- scanning for XHTML files...")
            content_files = [
                p for p in epub_root.rglob('*')
                if p.suffix.lower() in XHTML_EXTENSIONS and p.is_file()
                and 'META-INF' not in str(p)
            ]

        if not content_files:
            print("Warning: no HTML/XHTML content files found. "
                  "Output will be unchanged.", file=sys.stderr)

        # --- 3. Process each content file ---
        processed = 0
        for cf in content_files:
            if verbose:
                print(f"  Processing: {cf.name}")
            try:
                raw = cf.read_bytes()
                is_xhtml = cf.suffix.lower() in {'.xhtml', '.xml'}
                modified = process_html_content(raw, ratio, min_length, opacity, is_xhtml)
                cf.write_bytes(modified)
                processed += 1
            except Exception as e:
                print(f"  Warning: failed to process {cf.name}: {e}", file=sys.stderr)

        if verbose:
            print(f"  Processed {processed}/{len(content_files)} content files.")

        # --- 4. Repack into EPUB ---
        # EPUB spec requires 'mimetype' file to be first, uncompressed.
        if verbose:
            print(f"  Repacking -> {output_path.name}...")

        mimetype_path = epub_root / 'mimetype'

        with zipfile.ZipFile(output_path, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
            # Write mimetype first, uncompressed (EPUB spec requirement)
            if mimetype_path.exists():
                zout.write(mimetype_path, 'mimetype', compress_type=zipfile.ZIP_STORED)

            for file_path in sorted(epub_root.rglob('*')):
                if not file_path.is_file():
                    continue
                arcname = file_path.relative_to(epub_root)
                if str(arcname) == 'mimetype':
                    continue  # Already written
                zout.write(file_path, arcname)

    print(f"Done. Bionic EPUB saved to: {output_path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_output_path(input_path: str, output_arg: str | None) -> str:
    if output_arg:
        return output_arg
    p = Path(input_path)
    return str(p.parent / (p.stem + '_bionic' + p.suffix))


def main():
    parser = argparse.ArgumentParser(
        prog='bionic_epub',
        description='Convert an EPUB to Bionic Reading format.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Fixation ratio guide:
  0.3  -- subtle (30%% of each word bolded) -- good for fast scanning
  0.4  -- balanced (40%%) -- recommended default
  0.5  -- strong  (50%%) -- best for ADHD / focus retention

Opacity guide:
  1.0  -- no dimming, just bold prefix
  0.5  -- dim suffix at 50%% -- high visual contrast
  0.35 -- strong dimming -- maximum fixation pop

Examples:
  python3 bionic_epub.py book.epub
  python3 bionic_epub.py book.epub -o book_bionic.epub
  python3 bionic_epub.py book.epub --fixation 0.5 --opacity 0.4
  python3 bionic_epub.py book.epub --min-length 3 --fixation 0.4 -v
        """
    )
    parser.add_argument(
        'input',
        help='Path to the input EPUB file.'
    )
    parser.add_argument(
        '-o', '--output',
        default=None,
        help='Path for the output EPUB. Defaults to <input>_bionic.epub.'
    )
    parser.add_argument(
        '--fixation', '-f',
        type=float,
        default=0.4,
        metavar='RATIO',
        help='Fraction of each word to bold (0.0-1.0). Default: 0.4'
    )
    parser.add_argument(
        '--min-length', '-m',
        type=int,
        default=4,
        metavar='N',
        help='Minimum word length to apply bionic formatting. '
             'Words shorter than this are left untouched. Default: 4'
    )
    parser.add_argument(
        '--opacity', '-p',
        type=float,
        default=1.0,
        metavar='OPACITY',
        help='Opacity of the non-bolded suffix (0.0-1.0). '
             '1.0 = no dimming (just bold). 0.35 = strong dim. Default: 1.0'
    )
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Print progress details.'
    )

    args = parser.parse_args()

    # Validate
    if not (0.0 < args.fixation <= 1.0):
        parser.error("--fixation must be between 0.0 (exclusive) and 1.0.")
    if args.min_length < 1:
        parser.error("--min-length must be at least 1.")
    if not (0.0 <= args.opacity <= 1.0):
        parser.error("--opacity must be between 0.0 and 1.0.")

    output = build_output_path(args.input, args.output)

    print(f"Bionic EPUB Converter")
    print(f"  Input:     {args.input}")
    print(f"  Output:    {output}")
    print(f"  Fixation:  {args.fixation:.0%} of word length")
    print(f"  Min length: {args.min_length} chars")
    print(f"  Opacity:   {args.opacity:.0%} (non-bold suffix)")
    print()

    convert_epub(
        input_path=args.input,
        output_path=output,
        ratio=args.fixation,
        min_length=args.min_length,
        opacity=args.opacity,
        verbose=args.verbose,
    )


if __name__ == '__main__':
    main()
