"""Keep the report searchable when Chrome maps a CJK glyph to a radical.

The Chrome/macOS print engine can pick radicals instead of the identically
drawn ideograph in the ToUnicode mapping. Only change individual character
destinations in bfchar and bfrange blocks of the generated report. Do not edit glyphs,
page contents, links, ligatures, punctuation, or the input PDF.
"""
from argparse import ArgumentParser
from io import BytesIO
from pathlib import Path
import re
from unicodedata import normalize

from pypdf import PdfReader, PdfWriter


BLOCK = re.compile(rb"beginbfchar\b.*?endbfchar", re.DOTALL)
ENTRY = re.compile(rb"(?m)^(<[0-9A-Fa-f]+>[ \t]+)<([0-9A-Fa-f]{4})>$")
RANGE_BLOCK = re.compile(rb"beginbfrange\b.*?endbfrange", re.DOTALL)
RANGE_ENTRY = re.compile(rb"(?m)^(<([0-9A-Fa-f]+)>[ \t]+<([0-9A-Fa-f]+)>[ \t]+)<([0-9A-Fa-f]{4})>$")
# Supplement characters seen in this report, some without Unicode decomposition.
SUPPLEMENT = {
    "\u2e9f": "母", "\u2ea0": "民", "\u2ec5": "见", "\u2ed3": "长",
    "\u2ed4": "门", "\u2eda": "页", "\u2edb": "风", "\u2eec": "齐",
}


def ideograph(char):
    return normalize("NFKC", char) if "\u2f00" <= char <= "\u2fd5" else SUPPLEMENT.get(char, char)


def normalize_entry(match):
    code = chr(int(match[2], 16))
    replacement = ideograph(code)
    if code == replacement:
        return match[0]
    return match[1] + f"<{ord(replacement):04X}>".encode("ascii")


def normalize_range(match):
    # Chrome may encode consecutive radicals as a single range. Their
    # replacement ideographs need not be consecutive, so give each a target.
    first, last, start = (int(match[i], 16) for i in (2, 3, 4))
    end = start + last - first
    if end < 0x2e80 or start > 0x2fd5 or end > 0xffff:
        return match[0]
    chars = [chr(value) for value in range(start, end + 1)]
    revised = list(map(ideograph, chars))
    if revised == chars:
        return match[0]
    return match[1] + b"[" + b" ".join(f"<{ord(c):04X}>".encode("ascii") for c in revised) + b"]"


def convert(source, output):
    if source.resolve() == output.resolve():
        raise ValueError("Keep the original print output separate")
    reader = PdfReader(source)
    # Append only the affected CMaps. Rewriting all pages can round Chrome's
    # floating-point coordinates and change the rasterization of figure edges.
    writer = PdfWriter(source, incremental=True)
    before = [page.extract_text() for page in reader.pages]
    expected = ["".join(map(ideograph, text)) for text in before]
    if any(re.search(r"[\u2e80-\u2fd5\ufffd]", text) for text in expected):
        raise ValueError("Unknown CJK radical or replacement character")
    seen = set()
    for page in writer.pages:
        for font in page["/Resources"]["/Font"].values():
            mapping = font.get_object().get("/ToUnicode")
            if mapping is None:
                continue
            stream = mapping.get_object()
            if id(stream) in seen:
                continue
            seen.add(id(stream))
            raw = stream.get_data()
            revised = BLOCK.sub(lambda m: ENTRY.sub(normalize_entry, m[0]), raw)
            revised = RANGE_BLOCK.sub(lambda m: RANGE_ENTRY.sub(normalize_range, m[0]), revised)
            if revised != raw:
                stream.set_data(revised)
    buf = BytesIO()
    writer.write(buf)
    result = PdfReader(buf)
    if [page.extract_text() for page in result.pages] != expected:
        raise ValueError("Unexpected change in extracted report text")
    if any(a.get_contents().get_data() != b.get_contents().get_data()
           for a, b in zip(reader.pages, result.pages)):
        raise ValueError("Page drawing commands changed")
    output.write_bytes(buf.getvalue())
    print("Normalized", sum(c != ideograph(c) for page in before for c in page), "CJK radical mappings in text.")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    convert(args.source, args.output)
