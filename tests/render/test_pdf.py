"""M5-5 rulings 1, 2, 5, 10, 13, 14, 20 and 24 (docs/contracts/M5a.md Revision 17) and the lead's build ruling 7 (the bundled
fonts): `render/pdf.py`.

Hermetic: every host is under `.invalid`, and every test that renders runs under `trap`, whose patches record their call and
then raise. `get_data` swallows a fetcher's exception (xhtml2pdf/files.py:253-270), so a raise alone proves nothing: the
tests assert the record is empty. Figures are built here with Pillow; no PDF bytes enter a golden (ruling 10)."""
from __future__ import annotations

import base64
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import pypdf
import pytest
import xhtml2pdf.xhtml2pdf_reportlab
from PIL import Image
from xhtml2pdf import files as pisa_files

import ds_agents
from ds_agents.render import pdf
from ds_agents.render.markup import WRAPPER, to_html
from ds_agents.render.pdf import RenderError, glyphs_missing, to_pdf
from ds_agents.render.verify import ReportVerify
from tests.render.test_html import FIG, FIGURES, PATH, SENTINEL, sentinel_case

MINUS, ALPHA, ARMENIAN, DRAM = "\u2212", "\u03b1", "\u0540\u0561\u0575", "\u058f"
CONTROL = "CTRL-MARKER-7"


def png(colour=(200, 30, 30, 128), *, mode: str = "RGBA", size=(4, 4)) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, format="PNG")
    return out.getvalue()


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def corrupted(data: bytes) -> bytes:
    """The same PNG with its IDAT payload overwritten: it opens (no pixel is decoded at open) and never draws."""
    at = data.index(b"IDAT") + 4
    size = struct.unpack(">I", data[at - 8:at - 4])[0]
    return data[:at] + b"\xff" * size + data[at + size:]


RGBA = png()
OTHER = png((10, 200, 30, 255))
BAD_IDAT = corrupted(OTHER)
HUGE_HEAD = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 6000, 6000, 8, 6, 0, 0, 0)) + chunk(b"IDAT", b"")
             + chunk(b"IEND", b""))
PCD = (RGBA[:29] + b"\x00" * 4 + RGBA[33:]).ljust(2048, b"\x00") + b"PCD_" + b"\x00" * 4096      # ruling 20, R2-3
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4"/></svg>'


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (4, 4), (1, 2, 3)).save(out, format="JPEG")
    return out.getvalue()


def report(markdown: str, *, verify: dict | None = None, figures=FIGURES, banners=()) -> bytes:
    payload = None if verify is None else ReportVerify.model_validate(verify)
    return to_html(markdown, verify=payload, figures=figures, banners=banners)


def wrap(body: str, *, head: str = "") -> bytes:
    """A hand-built document in `to_html`'s wrapper, for markup the sanitiser would never let through."""
    before = WRAPPER[0].replace("</head>", head + "</head>")
    return (before + body + WRAPPER[1]).encode("utf-8")


ONE_FIGURE = f"# Lift\n\nHedges g was {MINUS}0.69.\n\n![The lift by arm]({FIG})\n"


def image_ids(data: bytes) -> set[int]:
    """The object numbers of the image XObjects the pages name (pypdf), read here on its own, not through `pdf.py`."""
    found: set[int] = set()
    for page in pypdf.PdfReader(io.BytesIO(data)).pages:
        xobjects = page["/Resources"].get("/XObject", {})
        for name in xobjects:
            if xobjects[name].get("/Subtype") == "/Image":
                found.add(xobjects.raw_get(name).idnum)
    return found


def page_text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in pypdf.PdfReader(io.BytesIO(data)).pages)


def base_fonts(data: bytes) -> set[str]:
    """The embedded faces' names, without their subset prefix."""
    names: set[str] = set()
    for page in pypdf.PdfReader(io.BytesIO(data)).pages:
        for font in page["/Resources"].get("/Font", {}).values():
            names.add(str(font.get_object()["/BaseFont"]).lstrip("/").split("+")[-1])
    return names


@pytest.fixture
def trap(monkeypatch) -> list[str]:
    """Ruling 1's recording patches: each records its call, then raises. The test asserts the record is empty."""
    calls: list[str] = []

    def recorder(name: str):
        def raiser(*args, **kwargs):
            calls.append(name)
            raise AssertionError(name)
        return raiser

    monkeypatch.setattr(socket, "getaddrinfo", recorder("getaddrinfo"))
    monkeypatch.setattr(socket, "create_connection", recorder("create_connection"))
    monkeypatch.setattr(socket.socket, "connect", recorder("connect"))
    for fetcher in (pisa_files.LocalFileURI, pisa_files.LocalProtocolURI, pisa_files.NetworkFileUri):
        monkeypatch.setattr(fetcher, "extract_data", recorder(fetcher.__name__))
    inline = pisa_files.InlineDataURI.extract_data

    def inline_data(self):                                      # R2-6: any data: URI but the gate's own inert answer
        if self.path != "data:,":
            calls.append("InlineDataURI")
            raise AssertionError("InlineDataURI")
        return inline(self)

    monkeypatch.setattr(pisa_files.InlineDataURI, "extract_data", inline_data)
    return calls


# --- ruling 1: nothing is fetched ---------------------------------------------------------------------------------------------


def test_a_figures_path_embeds_exactly_one_image_and_nothing_is_fetched(trap):
    out = to_pdf(report(ONE_FIGURE), figures={PATH: RGBA})
    assert out.startswith(b"%PDF-") and len(image_ids(out)) == 1
    assert trap == []


BS = "\\"
HOSTILE = {
    "http": '<img src="http://evil.invalid/a.png">',
    "https": '<img src="https://evil.invalid/a.png">',
    "HTTPS": '<img src="HTTPS://evil.invalid/a.png">',
    "slashes": '<img src="//evil.invalid/a.png">',
    "encoded_slashes": '<img src="%2F%2Fevil.invalid/a.png">',
    "backslash_host": f'<img src="{BS * 2}evil.invalid{BS}share{BS}a.png">',
    "abs": '<img src="/abs/evil/a.png">',
    "file": '<img src="file:///c:/evil/a.png">',
    "FILE": '<img src="FILE:///c:/evil/a.png">',
    "data": f'<img src="data:image/png;base64,{base64.b64encode(OTHER).decode()}">',
    "DATA": f'<img src="DATA:image/png;base64,{base64.b64encode(OTHER).decode()}">',
    "css_url": '<p style="background-image: url(http://evil.invalid/b.png)">styled</p>',
}


@pytest.mark.parametrize("form", sorted(HOSTILE))
def test_any_other_uri_raises_and_nothing_is_fetched(form, trap):
    figure = f'<p><img src="{PATH}" alt="fig"></p>'
    with pytest.raises(RenderError) as raised:
        to_pdf(wrap(f"<h1>Lift</h1>{figure}<p>x</p>{HOSTILE[form]}"), figures={PATH: RGBA})
    assert str(raised.value) == "url_refused:1"
    assert trap == []


def test_a_stylesheet_link_raises_and_nothing_is_fetched(trap):
    head = '<link rel="stylesheet" href="https://evil.invalid/s.css">\n'
    with pytest.raises(RenderError, match=r"^url_refused:1$"):
        to_pdf(wrap(f'<p><img src="{PATH}"></p>', head=head), figures={PATH: RGBA})
    assert trap == []


def test_the_refusal_counts_distinct_uris(trap):
    body = '<img src="//evil.invalid/a.png"><img src="//evil.invalid/a.png"><img src="/abs/b.png">'
    with pytest.raises(RenderError, match=r"^url_refused:2$"):
        to_pdf(wrap(body), figures={})
    assert trap == []


def test_the_call_is_ruling_1s_and_the_bundled_font_css_only(monkeypatch):
    seen: dict = {}

    def fake(src, **kwargs):
        seen.update(kwargs, src=src)
        kwargs["dest"].write(b"%PDF-fake")
        return type("Status", (), {"err": 0})()

    monkeypatch.setattr(pdf.pisa, "pisaDocument", fake)
    html = report("plain\n")
    assert to_pdf(html, figures={}) == b"%PDF-fake"
    assert seen["src"] is html and isinstance(seen["dest"], io.BytesIO) and seen["encoding"] == "utf-8"
    # ruling 14 (R1-13) and the lead's ruling 7: `default_css` is the one addition, a fixed text per font pair
    assert set(seen) == {"src", "dest", "link_callback", "resource_policy", "encoding", "default_css"}
    policy = seen["resource_policy"]
    assert policy.allow_remote is False and policy.base_dir is None and policy.max_render_seconds is None
    assert policy.max_image_pixels == 25_000_000 and policy.max_depth == 200                # server()'s other limits stay
    assert seen["link_callback"]("//evil.invalid/x", None) == "data:,"


def test_an_exception_out_of_the_render_is_render_failed_chained(monkeypatch):
    def boom(src, **kwargs):
        raise RuntimeError("https://evil.invalid/ c:/secret/path")

    monkeypatch.setattr(pdf.pisa, "pisaDocument", boom)
    with pytest.raises(RenderError) as raised:
        to_pdf(report("plain\n"), figures={})
    assert str(raised.value) == "render_failed" and isinstance(raised.value.__cause__, RuntimeError)


def test_err_above_zero_is_render_error(monkeypatch):
    monkeypatch.setattr(pdf.pisa, "pisaDocument", lambda src, **kwargs: type("Status", (), {"err": 2})())
    with pytest.raises(RenderError, match=r"^render_error$"):
        to_pdf(report("plain\n"), figures={})


def test_a_refused_uri_is_named_before_err_above_zero(monkeypatch):
    def fake(src, **kwargs):                                    # ruling 5: the first that holds
        kwargs["link_callback"]("//evil.invalid/x", None)
        return type("Status", (), {"err": 2})()

    monkeypatch.setattr(pdf.pisa, "pisaDocument", fake)
    with pytest.raises(RenderError, match=r"^url_refused:1$"):
        to_pdf(report("plain\n"), figures={})


def test_render_error_is_a_value_error():
    assert issubclass(RenderError, ValueError)


# --- rulings 2 and 24, and the lead's ruling 7: the text layer and the fonts --------------------------------------------------


def test_a_minus_sign_an_alpha_and_an_accented_letter_read_back_and_plex_draws_them(trap):
    text = f"The lift was {MINUS}0.5 at {ALPHA} = 0.05 in the caf\u00e9 arm."
    html = report(f"# Result\n\n{text}\n\n`x = {MINUS}1`\n")
    out = to_pdf(html, figures={})
    read = page_text(out)
    assert f"{MINUS}0.5" in read and f"{ALPHA} = 0.05" in read and "caf\u00e9" in read and f"x = {MINUS}1" in read
    assert glyphs_missing(html) == {}
    fonts = base_fonts(out)
    assert any(name.startswith("IBMPlexSans") for name in fonts) and any(name.startswith("IBMPlexMono") for name in fonts)
    # reportlab names Helvetica in every page's resources (the canvas' initial font) and Symbol for a bullet; neither draws text
    assert not any(name.startswith(("DejaVu", "Courier", "Times")) for name in fonts)
    assert trap == []


def test_armenian_text_switches_the_text_font_to_dejavu_with_no_degradation(trap):
    html = report(f"# {ARMENIAN}\n\n{ARMENIAN} **{ARMENIAN}** was {MINUS}0.5 and `code`.\n")
    out = to_pdf(html, figures={})
    assert ARMENIAN in page_text(out) and glyphs_missing(html) == {}
    fonts = base_fonts(out)
    assert any(name.startswith("DejaVuSans") and "Mono" not in name for name in fonts)
    assert any(name.startswith("IBMPlexMono") for name in fonts) and not any(name.startswith("IBMPlexSans") for name in fonts)
    assert trap == []


def test_greek_inside_a_code_span_switches_the_code_font_to_dejavu_sans_mono(trap):
    html = report(f"The level is `{ALPHA} = 0.05`.\n")
    out = to_pdf(html, figures={})
    assert f"{ALPHA} = 0.05" in page_text(out) and glyphs_missing(html) == {}
    fonts = base_fonts(out)
    assert any(name.startswith("DejaVuSansMono") for name in fonts) and any(name.startswith("IBMPlexSans") for name in fonts)
    assert not any(name.startswith("IBMPlexMono") for name in fonts)
    assert trap == []


def test_the_dram_sign_is_reported_with_its_count_never_silently(trap):
    html = report(f"The price was 500 {DRAM} and then 700 {DRAM}; in code `{DRAM}`.\n")
    assert glyphs_missing(html) == {"U+0500": 3}
    assert to_pdf(html, figures={}).startswith(b"%PDF-")                # a degradation the caller names, not a failure
    assert glyphs_missing(report("plain\n")) == {}
    assert trap == []


def test_the_title_and_an_images_alt_are_not_drawn_so_they_are_not_counted():
    assert glyphs_missing(wrap(f'<p>x</p><img src="{PATH}" alt="{DRAM}">').replace(b"Report</title>", DRAM.encode() + b"</title>")
                          ) == {}


def test_to_pdf_renders_the_wrapper_with_err_0(trap):
    out = to_pdf(report(f"g was 0.69[^g].\n\n![fig]({FIG})\n", banners=("ungrounded_report",)), figures={PATH: RGBA})
    assert "0.69" in page_text(out) and "ungrounded_report" in page_text(out)
    assert trap == []


# --- ruling 5: a figure or a URL that does not render is never silent ---------------------------------------------------------


def test_a_corrupted_idat_and_a_hostile_src_raise_with_no_uri_and_no_path(trap):
    with pytest.raises(RenderError) as lost:
        to_pdf(report(ONE_FIGURE), figures={PATH: BAD_IDAT})
    with pytest.raises(RenderError) as refused:
        to_pdf(wrap('<img src="https://evil.invalid/secret/path.png?v=7319.8642">'), figures={})
    assert str(lost.value) == "figure_lost" and str(refused.value) == "url_refused:1"
    for error in (lost.value, refused.value):
        assert not any(part in str(error) + repr(error.args) for part in ("evil", "path", "figures/", "7319"))
    assert trap == []


def test_an_rgba_figure_beside_a_corrupted_one_raises_figure_lost(trap):
    html = wrap('<p><img src="a.png"></p><p><img src="b.png"></p>')
    with pytest.raises(RenderError, match=r"^figure_lost$"):
        to_pdf(html, figures={"a.png": RGBA, "b.png": BAD_IDAT})
    assert len(image_ids(to_pdf(html, figures={"a.png": RGBA, "b.png": OTHER}))) == 2
    assert trap == []


def test_two_keys_with_equal_bytes_one_used_twice_render(trap):
    html = wrap('<p><img src="a.png"></p><p><img src="b.png"></p><p><img src="a.png"></p>')
    out = to_pdf(html, figures={"a.png": RGBA, "b.png": bytes(RGBA)})
    assert len(image_ids(out)) == 1                                       # reportlab stores equal images once
    assert trap == []


def test_a_figure_no_image_names_is_not_lost(trap):
    assert to_pdf(report("plain\n"), figures={PATH: RGBA}).startswith(b"%PDF-")
    assert trap == []


# --- ruling 20: a figure is a capped PNG before any library parses it ---------------------------------------------------------


@pytest.mark.parametrize("name, data", [("svg", SVG), ("jpeg", jpeg()), ("huge_head", HUGE_HEAD), ("pcd_fall_through", PCD)])
def test_a_figure_that_is_no_capped_png_is_refused_before_any_library_parses_it(name, data, monkeypatch, trap):
    def never(*args, **kwargs):
        raise AssertionError("the renderer ran")

    monkeypatch.setattr(pdf.pisa, "pisaDocument", never)
    monkeypatch.setattr(xhtml2pdf.xhtml2pdf_reportlab, "svg2rlg", never)
    with pytest.raises(RenderError) as raised:
        to_pdf(report(ONE_FIGURE), figures={PATH: RGBA, "other.png": data})
    assert str(raised.value) == "figure_invalid" and not isinstance(raised.value.__cause__, AssertionError)
    assert trap == []


def test_the_fall_through_fixture_is_what_r2_3_describes():
    assert pdf.png_ok(PCD) and Image.open(io.BytesIO(PCD)).format == "PCD"          # png_ok alone lets another plugin open it
    assert pdf.png_ok(HUGE_HEAD) is False and pdf.png_ok(SVG) is False


def test_a_4_by_4_png_renders_with_one_image(trap):
    assert len(image_ids(to_pdf(report(ONE_FIGURE), figures={PATH: png((1, 2, 3), mode="RGB")}))) == 1
    assert trap == []


# --- ruling 10: the bytes depend only on the HTML, the figures and the image ---------------------------------------------------

CHILD = ("import base64, json, sys\n"
         "from ds_agents.render.pdf import to_pdf\n"
         "job = json.load(sys.stdin)\n"
         "figures = {k: base64.b64decode(v) for k, v in job['figures'].items()}\n"
         "sys.stdout.write(base64.b64encode(to_pdf(job['html'].encode('utf-8'), figures=figures)).decode('ascii'))\n")


def child_pdf(job: str, seed: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH" and not k.upper().startswith("RL_")}
    env.update(PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(Path(ds_agents.__file__).resolve().parents[1]))
    done = subprocess.run([sys.executable, "-B", "-c", CHILD], input=job, env=env, capture_output=True, text=True, timeout=300,
                          check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return base64.b64decode(done.stdout)


def test_two_processes_with_other_hash_seeds_give_equal_bytes():
    markdown = (f"# Lift\n\n## Result\n\nHedges g was {MINUS}0.69[^g] at {ALPHA} = 0.05, **bold** and *italic*.\n\n"
                f"| arm | n |\n|:--|--:|\n| a | 500 |\n| b | 498 |\n\n`code {MINUS}1`\n\n- one\n- two\n\n![fig]({FIG})\n")
    html = report(markdown, banners=("ungrounded_report",))
    job = json.dumps({"html": html.decode("utf-8"), "figures": {PATH: base64.b64encode(RGBA).decode("ascii")}})
    first, second = child_pdf(job, "0"), child_pdf(job, "4242")
    assert first.startswith(b"%PDF-") and len(image_ids(first)) == 1
    assert first == second


def test_the_invariant_is_set_at_import_and_a_second_render_in_one_process_gives_the_same_bytes(trap):
    from reportlab import rl_config

    assert rl_config.invariant == 1
    html = report(ONE_FIGURE)
    assert to_pdf(html, figures={PATH: RGBA}) == to_pdf(html, figures={PATH: RGBA})
    assert trap == []


# --- ruling 13: the sentinel is nowhere in the PDF ----------------------------------------------------------------------------


def outline_titles(items) -> list[str]:
    titles: list[str] = []
    for item in items:
        titles.extend(outline_titles(item) if isinstance(item, list) else [str(item.get("/Title", ""))])
    return titles


def search(data: bytes, needle: str) -> dict[str, bool]:
    """Ruling 13's search: every page's text, every outline title, every metadata value, every link's /URI, the raw bytes."""
    reader = pypdf.PdfReader(io.BytesIO(data))
    uris = [str(note.get_object().get("/A", {}).get("/URI", "")) for page in reader.pages for note in page.get("/Annots", [])]
    return {"text": any(needle in page.extract_text() for page in reader.pages),
            "outline": any(needle in title for title in outline_titles(reader.outline)),
            "metadata": any(needle in str(value) for value in (reader.metadata or {}).values()),
            "uri": any(needle in uri for uri in uris),
            "bytes": needle.encode("utf-8") in data or needle.encode("utf-16-be") in data}


def test_under_redacted_the_sentinel_is_nowhere_in_the_pdf_after_a_positive_control(trap):
    control = to_pdf(report(f"# About {CONTROL}\n\nThe body names {CONTROL} too.\n"), figures={})
    found = search(control, CONTROL)
    assert found["outline"] and found["text"] and found["bytes"]

    case = sentinel_case()
    assert SENTINEL in json.dumps(case["verify"])
    html = to_html(case["markdown"], verify=ReportVerify.model_validate(case["verify"]), figures=case["figures"],
                   banners=case["banners"])
    out = to_pdf(html, figures={})
    assert search(out, SENTINEL) == {"text": False, "outline": False, "metadata": False, "uri": False, "bytes": False}
    assert not any(search(out, part)["text"] or search(out, part)["bytes"] for part in ("ZQX", "7319"))
    assert '"<value>"' in page_text(out)                                    # the filtered value is what the reader sees
    assert trap == []


# --- ruling 14: no temporary file, and the module's limits --------------------------------------------------------------------


def test_a_report_over_100_kib_with_a_figure_spills_to_no_temporary_file(monkeypatch, trap):
    made: list[str] = []
    spilled: list[str] = []

    def recorder(record: list[str], name: str):
        def raiser(*args, **kwargs):
            record.append(name)
            raise AssertionError(name)
        return raiser

    for name in ("mkdtemp", "NamedTemporaryFile", "mkstemp", "TemporaryFile"):
        monkeypatch.setattr(tempfile, name, recorder(made, name))
    # STRATEGIES holds NamedTemporaryFile captured at import, which the patches above cannot see (files.py:41-43, :112)
    monkeypatch.setattr(pisa_files.pisaTempFile, "STRATEGIES", (io.BytesIO, recorder(spilled, "spill")))
    paragraph = "The lift was 0.69 in the treated arm and the interval excluded zero for every stratum we looked at. "
    html = report(ONE_FIGURE + "\n".join(f"{paragraph}{n}\n" for n in range(1100)))
    assert len(html) > 100 * 1024
    out = to_pdf(html, figures={PATH: RGBA})
    assert len(image_ids(out)) == 1 and len(pypdf.PdfReader(io.BytesIO(out)).pages) > 10
    assert made == [] and spilled == [] and trap == []


def test_the_docstring_names_the_limits_and_the_module_imports_what_ruling_11_says():
    doc = " ".join(pdf.__doc__.split())
    for phrase in ("pure except xhtml2pdf's logging", "worker thread", "taller than a page", "SOURCE_DATE_EPOCH", "RL_"):
        assert phrase in doc
    assert pdf.png_ok.__module__ == "ds_agents.artifacts.media" and not hasattr(pdf, "FIGURE_MAX_PIXELS")
    assert pdf.Image is Image and pdf.pypdf is pypdf


def test_the_bundled_fonts_are_package_files_with_their_licences():
    fonts = Path(pdf.__file__).parent / "fonts"
    assert {p.name for p in (fonts / "ibm-plex").iterdir()} >= {"OFL.txt", "SOURCE.txt", "IBMPlexSans-Regular.ttf"}
    assert {p.name for p in (fonts / "dejavu").iterdir()} >= {"LICENSE", "SOURCE.txt", "DejaVuSans.ttf"}
