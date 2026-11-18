r"""The extension and media type a deliverable is published under, from its kind alone (docs/contracts/M5a.md Revision 17;
M5-5's design check, finding S2). Pure; the standard library only.

Contract:
- `published_as(kind, registered)` is `(extension, media type)` from a fixed table keyed by the deliverable's kind (the plan's,
  never the model's). The type a producer registered is never the answer: a cell chooses it for each file it collects, so it
  could publish a report as `.html` or a figure as `.svg` with a remote image that carries data out when the owner opens the
  file (only the platform's renderer writes HTML). `dataset.tabular` alone reads it, to tell CSV from Parquet (parameters and
  case ignored); registered as anything else it is opaque.
- Every kind the table does not list is opaque (`.bin`, `application/octet-stream`), `report.html` and `report.pdf` included:
  a deliverable declared with either kind holds a cell's bytes. The platform's renderer (M5-11, M5b 6.3) writes its own
  `<name>.html` and `.pdf` outside the deliverable loop, never through this table. So is a `notebook.ipynb` deliverable (the
  lead's security fix of 2026-11-17): a cell collects it, so its outputs are the model's, HTML, SVG or script that Jupyter or
  VS Code render. Only the step notebooks the platform builds (`notebook.build_notebook`, which keeps four output types) are
  published as `.ipynb` with `NOTEBOOK_MEDIA`.
- `png_ok(data)`: the 8-byte PNG signature, `IHDR` at bytes 12-16, a big-endian width and height (bytes 16-24) of at least 1
  each and at most `FIGURE_MAX_PIXELS` together. A `figure.png` that fails it is not published (`figure_invalid`).
- `csv_neutral(data, *, cap=CSV_MAX_BYTES)` (the lead's security fix of 2026-11-17: round 3's ruling 3, finding C4 with
  Revision 17's close checks V3 and K3; round 4's ruling 1): the bytes a `dataset.tabular` published as `.csv` is written and
  sent as, under every `data_policy`, so that a spreadsheet opening it runs no formula. `None`, and the file is published
  opaque, when `data` is larger than `cap` (32 MiB; the publisher names it `csv_too_large`), holds a NUL (a BOM-less UTF-16 or
  UTF-32 file of ASCII text is valid UTF-8 but splits its fields at NULs), is not strict UTF-8 (one leading BOM allowed), or
  starts (after the BOM) with a first line `sep=` in any case whose fifth character is the apostrophe, `=` or missing.
  Separators: `,`, `;`, a tab, and the fifth character `c` of a first line that starts with `sep=` in any case, whatever
  follows `c` on that line (Excel takes that hint, else the system's list separator, `;` in many locales; LibreOffice and
  Google Sheets detect `,`, `;` or a tab). A line ends at CRLF, LF or a lone CR. A field start is each line's start (after the
  BOM) and the position after each separator, quoted or not (a spreadsheet that splits on another character sees no quotes).
  There every run of `"` and spaces is skipped, in any order, and one apostrophe goes before the character when it is `=` or
  `@`; or `+` or `-` when a `"` was skipped (a spreadsheet reads a quoted value whole, across separators and line ends); or
  `+` or `-` whose run is not plain numbers: after a separator `s` the run is the text up to the next `s` or the line end,
  plain when it is one number `N = [+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?` (`\d` any Unicode decimal digit); at a line start,
  where every separator splits, it is the rest of the line, plain when it is `N(S N?)*` (`S` any separator). Nothing else
  changes: a CSV with no such field start is returned as it is, and the result is deterministic. Known costs (the CAS original
  keeps its bytes): a line whose first field is a signed number followed by a field that is not a plain number gets the
  apostrophe (`-0.5,a` becomes `'-0.5,a`); so does a quoted signed number (`a,"-2"` becomes `a,"'-2"`, `"-1,5"` too) and a
  signed number with a space in its run (`a,-1 ` becomes `a,'-1 `). Two choices beyond round 3's ruling, both stricter and
  kept by round 4's: a hint naming the apostrophe is `None` (that separator would split every apostrophe off its formula), and
  the line-start check splits at every separator character, so a hint naming a character of a number (a digit, `.`, `e`, `E`,
  `+`, `-`) can only add apostrophes (and no regular expression backtracks on it). Cost in memory and time: a few linear passes
  over the bytes (the NUL scan, the ASCII and UTF-8 checks, the lazy field-start walk and its run checks) with no per-line or
  per-field state, the output written once, so the peak is about the output's size on top of `data` (below 6 times `data` for
  every shape, pinned with tracemalloc). Linear time, measured on this PC for 32 MiB (rounds 4 and 5, 2026-11-18): the worst
  shape found is a hint naming `+` or `-` followed by that sign repeated (`sep=+`, a line end, then `+` repeated: every byte
  is a field start that needs its run checked and an apostrophe), 98 to 107 s over the runs, so allow two minutes for a CSV
  at the cap; `-,` repeated takes about one minute (57 to 66 s), a file with few field starts to check a few seconds.
"""
from __future__ import annotations

import codecs
import io
import re
from collections.abc import Iterator
from itertools import chain
from types import MappingProxyType

__all__ = ["CSV_MAX_BYTES", "FIGURE_MAX_PIXELS", "NOTEBOOK_MEDIA", "OPAQUE", "csv_neutral", "png_ok", "published_as"]

FIGURE_MAX_PIXELS = 16_777_216          # 4096 x 4096, as M5a Revision 17 measured it: a decoded RGBA figure peaks near 50 bytes
                                        # a pixel, so about 0.8 GiB at the cap, under half the orchestrator's 2 GiB
CSV_MAX_BYTES = 33_554_432              # 32 MiB: csv_neutral reads no larger CSV (round 4, ruling 1e); the publisher names it
NOTEBOOK_MEDIA = "application/x-ipynb+json"
_PARQUET = "application/vnd.apache.parquet"
_JSON = (".json", "application/json")
OPAQUE = (".bin", "application/octet-stream")
_BY_KIND = MappingProxyType({
    "report.md": (".md", "text/markdown"), "figure.png": (".png", "image/png"), "result.json": _JSON, "spec.json": _JSON,
    "method_choice.json": _JSON, "profile.json": _JSON, "evidence.json": _JSON, "table.parquet": (".parquet", _PARQUET)})
_TABULAR = MappingProxyType({"text/csv": (".csv", "text/csv"), _PARQUET: (".parquet", _PARQUET)})
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BOM = b"\xef\xbb\xbf"
_UTF8_CHUNK = 65_536
_SKIP = re.compile(rb'[ "]*')                            # what a field start skips: every run of quotes and spaces
_D = rb"[0-9\x80-\xff]"                                  # an ASCII digit, or a byte of a non-ASCII character that may be one
_NUMBER = re.compile(rb"[+-]?(?:%s+(?:\.%s*)?|\.%s+)(?:[eE][+-]?%s+)?" % (_D, _D, _D, _D))          # N on bytes
_NON_ASCII = re.compile(rb"[\x80-\xff]+")


def published_as(kind: str, registered: str) -> tuple[str, str]:
    """(extension, media type) of a deliverable of `kind`; `registered` is read for `dataset.tabular` only."""
    if kind == "dataset.tabular":
        return _TABULAR.get(registered.split(";")[0].strip().lower(), OPAQUE)
    return _BY_KIND.get(kind, OPAQUE)


def csv_neutral(data: bytes, *, cap: int = CSV_MAX_BYTES) -> bytes | None:
    """`data` with an apostrophe before each formula at a field start, `data` itself when there is none, or None (see the module
    docstring). It walks the bytes in a few linear passes, holds no per-line or per-field state and writes the output once:
    about the output's size on top of `data`."""
    if len(data) > cap or b"\x00" in data:
        return None
    begin = len(_BOM) if data.startswith(_BOM) else 0
    if not data.isascii() and not _utf_8(data, begin):
        return None
    separators = [b",", b";", b"\t"]
    if data[begin:begin + 4].lower() == b"sep=":
        hint = _character(data, begin + 4)
        if hint in (b"", b"\r", b"\n", b"'", b"="):
            return None
        separators.append(hint)
    either = b"|".join(re.escape(s) for s in separators)
    starts = re.compile(rb'(?:(\r\n|\r|\n)|(%s))(?=[ "=@+\-])' % either)       # a field start that may need an apostrophe
    fields = re.compile(rb"([\r\n])|%s" % either)                              # a line-start run: every separator, its end
    ends: dict[bytes, re.Pattern[bytes]] = {}
    view, out, copied, marked = memoryview(data), None, 0, -1
    run_end = run_quote = -1
    plain: tuple[int, bytes | None, bool] | None = None                        # the last run checked: (q, s, plain)
    for p, s in chain([(begin, None)], ((m.end(), m.group(2)) for m in starts.finditer(data, begin))):
        if p >= run_end:                     # else p lies in the quotes and spaces the previous start skipped: the same q
            run_end = _SKIP.match(data, p).end()
            run_quote = data.rfind(b'"', p, run_end)
        q, char = run_end, data[run_end:run_end + 1]
        if char not in (b"=", b"@", b"+", b"-") or q == marked:
            continue
        if char in (b"+", b"-") and run_quote < p:                             # a sign after no skipped quote
            if plain is None or plain[:2] != (q, s):
                plain = (q, s, _plain_line(data, q, fields) if s is None else _plain_run(data, q, s, ends))
            if plain[2]:
                continue
        if out is None:
            out = io.BytesIO()
        out.write(view[copied:q])
        out.write(b"'")
        copied = marked = q
    if out is None:
        return data
    out.write(view[copied:])
    return out.getvalue()


def _texts(data: bytes, a: int, b: int) -> Iterator[str]:
    """The text of `data[a:b]` a chunk at a time, so that no text of the whole is built; `UnicodeDecodeError` when it is not
    strict UTF-8."""
    decoder, view = codecs.getincrementaldecoder("utf-8")("strict"), memoryview(data)
    for i in range(a, b, _UTF8_CHUNK):
        yield decoder.decode(view[i:min(i + _UTF8_CHUNK, b)])
    yield decoder.decode(b"", final=True)


def _utf_8(data: bytes, begin: int) -> bool:
    """Whether `data[begin:]` is strict UTF-8."""
    try:
        for _text in _texts(data, begin, len(data)):
            pass
    except UnicodeDecodeError:
        return False
    return True


def _character(data: bytes, i: int) -> bytes:
    """The UTF-8 character at `data[i]` (b"" past the end); `data` is valid UTF-8 there."""
    lead = data[i:i + 1]
    return data[i:i + (1 if lead < b"\xc0" else 2 if lead < b"\xe0" else 3 if lead < b"\xf0" else 4)]


def _plain_run(data: bytes, q: int, s: bytes, ends: dict[bytes, re.Pattern[bytes]]) -> bool:
    """After the separator `s`: whether the run from `q` to the next `s` or the line end is one number."""
    end = ends.get(s) or ends.setdefault(s, re.compile(re.escape(s) + rb"|[\r\n]"))
    found = end.search(data, q)
    return _number(data, q, len(data) if found is None else found.start())


def _plain_line(data: bytes, q: int, fields: re.Pattern[bytes]) -> bool:
    """At a line start, where every separator splits: whether the rest of the line is a number, then numbers or empty fields."""
    a = q
    for found in fields.finditer(data, q):
        if not (_number(data, a, found.start()) or (a != q and a == found.start())):       # only the first field may not be empty
            return False
        if found.group(1):
            return True
        a = found.end()
    return _number(data, a, len(data)) or (a != q and a == len(data))


def _number(data: bytes, a: int, b: int) -> bool:
    """Whether `data[a:b]` is one number `N`, a digit being any Unicode decimal digit, as `\\d` in a text pattern (round 3)."""
    return _NUMBER.fullmatch(data, a, b) is not None and all(
        not text or text.isdecimal() for m in _NON_ASCII.finditer(data, a, b) for text in _texts(data, m.start(), m.end()))


def png_ok(data: bytes) -> bool:
    """Whether the head of `data` is a PNG's with at least one and at most `FIGURE_MAX_PIXELS` pixels."""
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return False
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return width >= 1 and height >= 1 and width * height <= FIGURE_MAX_PIXELS
