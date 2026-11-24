"""The report's PDF, from the HTML `render/markup.py` writes (docs/contracts/M5a.md 8.3 as Revision 17 amends it: M5-5 rulings
1, 5, 10, 11, 14, 20 and 21; the lead's build ruling 7 for the bundled fonts). `to_pdf` is pure except xhtml2pdf's logging
(its warnings pass through the root handler, which scrubs secrets): no file, no temporary file, no socket, no clock. It is
CPU-bound and safe in a worker thread (ruling 21): xhtml2pdf runs one render at a time on its own lock and keeps the active
policy per thread, and everything this module sets process-wide is set once, at import.

Contract:
- `to_pdf(html, *, figures) -> bytes`. `html` is `to_html`'s UTF-8 bytes, passed on as bytes (a str over 100 KiB would spill
  to a temporary file, ruling 14); `figures` maps the relative path `to_html` wrote in `src` to that figure's bytes. In order:
  1. every `figures` value passes `png_ok` (`artifacts/media.py`: a PNG head of at most `FIGURE_MAX_PIXELS`) and then opens
     with Pillow's PNG plugin alone, which decodes no pixel; else `RenderError("figure_invalid")`. So no library parses
     anything but a capped PNG (ruling 20);
  2. `pisaDocument(html, dest=<BytesIO>, link_callback=<the gate>, resource_policy=<the policy>, encoding="utf-8",
     default_css=<xhtml2pdf's own plus the two font rules>)` and nothing else. Any exception out of it, `RenderLimitError`
     included, is `RenderError("render_failed")`, chained;
  3. the gate answers a `figures` key with its bytes and every other URI with the inert `"data:,"`, recording it; it never
     raises (xhtml2pdf swallows a fetcher's exception, so a refusal would end with `err` 0). The policy is
     `ResourceAccessPolicy.server(base_dir=None, allow_remote=False, max_render_seconds=None)`, for the call sites the gate
     does not see: no local read, no remote fetch, no wall clock (one input must not give a PDF once and an error on a
     retry). `server()` alone leaves `allow_remote` True;
  4. after the call, the first that holds: `url_refused:<n>` (n distinct URIs recorded), `render_error` (`err` above 0),
     `figure_lost` (the pages name fewer distinct image XObjects, by object number, their form XObjects' included, than the
     distinct byte strings the gate served: a figure that did not decode vanishes with `err` 0). An output pypdf cannot read
     is `render_failed`.
- `RenderError(ValueError)`: its text is one of those five codes and at most a count, never a URI, a path or document text, so
  it may go to a log. The caller (M5-11) maps it to `pdf_unavailable`.
- `glyphs_missing(html) -> dict[str, int]`: the characters the PDF cannot draw, counted by occurrence per row of 256 code
  points (`"U+0500"`; the standard library has no block table), sorted; empty when every character has a glyph. A caller that
  gets a non-empty answer names the degradation `pdf_glyph_missing` (one `service.degraded` per render; the counts are
  recomputed from the registered HTML, M5b Revision 12 A2; and a banner); `to_pdf` itself still renders, the character as a
  box.
- Fonts (the lead's ruling 7, under ruling 14's rule): the faces under `fonts/` are registered with reportlab from the package
  files at import and named through `default_css`; the gate and the policy are not widened for them. Per document, by its
  own text: the text font is IBM Plex Sans when every face of it has every character drawn outside code, else DejaVu Sans;
  the code font (`pre`, `code`, `kbd`, `samp`, `tt`) is IBM Plex Mono when it has every character inside code, else DejaVu
  Sans Mono. The `head` and an image's `alt` are not drawn and not read. No mono face is italic: italic code draws upright.
- Determinism (ruling 10): `rl_config.invariant = 1` is set once at import and never restored (a set-and-restore around one
  call would race with a concurrent render). The bytes then depend only on the HTML, the figures and the image (library
  versions and zlib); `SOURCE_DATE_EPOCH` and every `RL_*` variable are environment inputs the core image and compose must
  not set. No PDF bytes enter a golden.
- Limits, the HTML being the faithful render (ruling 14): a character outside the bundled fonts (CJK, U+058F) draws as a box,
  reported by `glyphs_missing`; a table cell taller than a page is drawn past the page edge."""
from __future__ import annotations

import io
from collections import Counter
from collections.abc import Mapping
from html.parser import HTMLParser
from pathlib import Path

import pypdf
from PIL import Image
from reportlab import rl_config
from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from xhtml2pdf import default as pisa_default
from xhtml2pdf import pisa
from xhtml2pdf.config.resources import ResourceAccessPolicy

from ds_agents.artifacts.media import png_ok

__all__ = ["RenderError", "glyphs_missing", "to_pdf"]

rl_config.invariant = 1                                  # ruling 10: once, at import, never restored

_INERT = "data:,"                                        # ruling 1: the gate's answer for every URI that is no figure
_POLICY = ResourceAccessPolicy.server(base_dir=None, allow_remote=False, max_render_seconds=None)        # ruling 1
_FONTS = Path(__file__).parent / "fonts"
# family -> its faces as (bold, italic, file); a mono family draws italic with its upright face
_FAMILIES = {
    "ibm plex sans": ((0, 0, "ibm-plex/IBMPlexSans-Regular.ttf"), (1, 0, "ibm-plex/IBMPlexSans-Bold.ttf"),
                      (0, 1, "ibm-plex/IBMPlexSans-Italic.ttf"), (1, 1, "ibm-plex/IBMPlexSans-BoldItalic.ttf")),
    "dejavu sans": ((0, 0, "dejavu/DejaVuSans.ttf"), (1, 0, "dejavu/DejaVuSans-Bold.ttf"),
                    (0, 1, "dejavu/DejaVuSans-Oblique.ttf"), (1, 1, "dejavu/DejaVuSans-BoldOblique.ttf")),
    "ibm plex mono": ((0, 0, "ibm-plex/IBMPlexMono-Regular.ttf"), (1, 0, "ibm-plex/IBMPlexMono-Bold.ttf"),
                      (0, 1, "ibm-plex/IBMPlexMono-Regular.ttf"), (1, 1, "ibm-plex/IBMPlexMono-Bold.ttf")),
    "dejavu sans mono": ((0, 0, "dejavu/DejaVuSansMono.ttf"), (1, 0, "dejavu/DejaVuSansMono-Bold.ttf"),
                         (0, 1, "dejavu/DejaVuSansMono.ttf"), (1, 1, "dejavu/DejaVuSansMono-Bold.ttf")),
}
_TEXT, _CODE = ("ibm plex sans", "dejavu sans"), ("ibm plex mono", "dejavu sans mono")       # first choice, then the fallback
_CODE_TAGS = frozenset({"pre", "code", "kbd", "samp", "tt"})
_UNDRAWN_TAGS = frozenset({"head", "script", "style"})
_FONT_CSS = '\nhtml {{ font-family: "{0}"; }}\npre, code, kbd, samp, tt {{ font-family: "{1}"; }}\n'


def _register() -> dict[str, frozenset[int]]:
    """Register every bundled face with reportlab and name its family to xhtml2pdf (ruling 14: at import, from package files,
    never through the gate). Returns each family's coverage: the code points every one of its faces has."""
    cover: dict[str, frozenset[int]] = {}
    for family, faces in _FAMILIES.items():
        glyphs: list[set[int]] = []
        for bold, italic, file in faces:
            name = Path(file).stem
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(_FONTS / file)))
            addMapping(family, bold, italic, name)
            glyphs.append(set(pdfmetrics.getFont(name).face.charToGlyph))
        # xhtml2pdf copies this table into each document's font list (context.py: `fontList`); `@font-face` would write the
        # font to a temporary file (ruling 14)
        pisa_default.DEFAULT_FONT[family] = family
        cover[family] = frozenset(set.intersection(*glyphs))
    return cover


_COVER = _register()


class RenderError(ValueError):
    """`to_pdf` gave no PDF. The text is a fixed code and at most a count (ruling 5)."""


class _Drawn(HTMLParser):
    """The characters a document draws, split into those inside code and the rest."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: Counter[str] = Counter()
        self.code: Counter[str] = Counter()
        self._code = self._undrawn = 0

    # ponytail: counts open tags and trusts the nesting, as nh3 writes it for `to_html`; an unbalanced hand-written document
    # can put text in the wrong set, which changes the font choice and the count, never what is fetched
    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._code += tag in _CODE_TAGS
        self._undrawn += tag in _UNDRAWN_TAGS

    def handle_endtag(self, tag: str) -> None:
        self._code = max(0, self._code - (tag in _CODE_TAGS))
        self._undrawn = max(0, self._undrawn - (tag in _UNDRAWN_TAGS))

    def handle_data(self, data: str) -> None:
        if not self._undrawn:
            (self.code if self._code else self.text).update(c for c in data if not c.isspace())


def _fonts(html: bytes) -> tuple[str, str, dict[str, int]]:
    """(text family, code family, what neither choice can draw) for a document: the lead's ruling 7."""
    drawn = _Drawn()
    drawn.feed(html.decode("utf-8", "replace"))
    drawn.close()
    chosen: list[str] = []
    missing: Counter[str] = Counter()
    for used, (first, fallback) in ((drawn.text, _TEXT), (drawn.code, _CODE)):
        family = first if all(ord(c) in _COVER[first] for c in used) else fallback
        chosen.append(family)
        for c, n in used.items():
            if ord(c) not in _COVER[family]:
                missing[f"U+{ord(c) & ~0xFF:04X}"] += n
    return chosen[0], chosen[1], dict(sorted(missing.items()))


def glyphs_missing(html: bytes) -> dict[str, int]:
    """The characters of `html` that `to_pdf` draws as a box, counted per row of 256 code points; empty when none."""
    return _fonts(html)[2]


def _images(data: bytes) -> int:
    """Ruling 5: the distinct image XObjects, by object number, that the pages and their form XObjects name."""
    images: set[int] = set()
    forms: set[int] = set()

    def walk(resources) -> None:
        xobjects = (resources or {}).get("/XObject") or {}
        for name in xobjects:
            ref, obj = xobjects.raw_get(name), xobjects[name]
            number = getattr(ref, "idnum", id(obj))
            if obj.get("/Subtype") == "/Image":
                images.add(number)
            elif obj.get("/Subtype") == "/Form" and number not in forms:
                forms.add(number)
                walk(obj.get("/Resources"))

    for page in pypdf.PdfReader(io.BytesIO(data)).pages:
        walk(page.get("/Resources"))
    return len(images)


def to_pdf(html: bytes, *, figures: Mapping[str, bytes]) -> bytes:
    """Render `html` to PDF bytes, fetching nothing; `RenderError` when no faithful PDF can be given (module docstring)."""
    for data in figures.values():                        # ruling 20: before any library parses a figure
        if not png_ok(data):
            raise RenderError("figure_invalid")
        try:
            Image.open(io.BytesIO(data), formats=["PNG"]).close()
        except Exception as exc:
            raise RenderError("figure_invalid") from exc

    refused: set[str] = set()
    served: set[bytes] = set()

    def gate(uri, rel=None):                             # ruling 1: answers, records, never raises
        data = figures.get(uri) if isinstance(uri, str) else None
        if data is None:
            refused.add(str(uri))
            return _INERT
        served.add(data)
        return data

    text, code, _ = _fonts(html)
    dest = io.BytesIO()
    try:
        status = pisa.pisaDocument(html, dest=dest, link_callback=gate, resource_policy=_POLICY, encoding="utf-8",
                                   default_css=pisa_default.DEFAULT_CSS + _FONT_CSS.format(text, code))
    except Exception as exc:
        raise RenderError("render_failed") from exc
    if refused:                                          # ruling 5: the first that holds
        raise RenderError(f"url_refused:{len(refused)}")
    if status.err:
        raise RenderError("render_error")
    out = dest.getvalue()
    if served:
        try:
            drawn = _images(out)
        except Exception as exc:
            raise RenderError("render_failed") from exc
        if drawn < len(served):
            raise RenderError("figure_lost")
    return out
