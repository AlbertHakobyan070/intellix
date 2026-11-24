"""The imported Noetrix themes and their generator (docs/contracts/M7.md section 6.4; ported from ARGUS
tests/test_noetrix_themes.py at 44f7076).

The committed `static/themes-noetrix.css` and `.json`: each theme defines every token a kit theme does and has a swatch;
its id is a `ThemeId` an `Appearance` accepts (section 3.3) and is neither `ledger` nor `dark`; its shadows and chart steps
`--c1` to `--c8` are the kit's for its mode. The palette check of CONSOLE_UX_BRIEF.md:171-180 on those steps against each
theme's `--panel` is pinned here: `RELIEF` names every slot under 3:1, where the relief rule applies.
`scripts/console/import_noetrix_themes.py` on a fixture export: the two files it writes, and its explicit errors.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from ds_agents.api import models, server

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("import_noetrix_themes", ROOT / "scripts" / "console" / "import_noetrix_themes.py")
imp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(imp)

STATIC = server.STATIC_DIR
LISTING = json.loads((STATIC / "themes-noetrix.json").read_text(encoding="utf-8"))
CSS = (STATIC / "themes-noetrix.css").read_text(encoding="utf-8")
IDS = [t["id"] for t in LISTING]
# CONSOLE_UX_BRIEF.md:179: a slot under 3:1 on its theme's panel puts the relief rule on that theme (visible direct labels
# or the table view on every chart that uses it). Every other theme and slot is at 3:1 or above.
RELIEF = {"matcha-dragon-fruit": ["c8"]}


def _kit_css() -> str:
    (tokens,) = STATIC.glob("vendor/arsenal@*/tokens/tokens.css")
    return tokens.read_text(encoding="utf-8")


def _block(css: str, theme: str) -> dict[str, str]:
    m = re.search(r':root\[data-theme="' + theme + r'"\][^{]*\{([^}]*)\}', css)
    assert m, f"no block for {theme}"
    return {k: v.strip() for k, v in re.findall(r"--([\w-]+):\s*([^;]+);", m.group(1))}


def _luminance(colour: str) -> float:
    """WCAG 2.1 relative luminance of `#rrggbb`."""
    rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# --- the committed themes ---------------------------------------------------------------------------------------------

def test_the_listing_names_each_theme_once_with_a_mode():
    assert len(set(IDS)) == len(IDS) > 0
    assert all(set(t) == {"id", "name", "mode"} and t["mode"] in ("light", "dark") and t["name"] for t in LISTING)
    assert set(re.findall(r':root\[data-theme="([^"]+)"\]', CSS)) == set(IDS)      # the same ids in both files


@pytest.mark.parametrize("theme", IDS)
def test_every_imported_theme_is_complete_and_has_a_swatch(theme):
    assert set(_block(_kit_css(), "graphite")) <= set(_block(CSS, theme))
    assert f'.tsw[data-theme-id="{theme}"]' in CSS


@pytest.mark.parametrize("theme", LISTING, ids=IDS)
def test_an_appearance_accepts_every_imported_theme(theme):
    """Section 3.3: `ThemeId` is "ledger", "dark" or a Noetrix theme id."""
    assert theme["id"] not in ("ledger", "dark")
    slot = theme["mode"]
    assert getattr(models.Appearance(**{slot: theme["id"]}), slot) == theme["id"]
    assert models.Appearance(mode="pinned", pinned=theme["id"]).pinned == theme["id"]


@pytest.mark.parametrize("theme", LISTING, ids=IDS)
def test_the_shadows_and_chart_steps_are_the_kits_for_the_mode(theme):
    kit, block = _block(_kit_css(), imp.KIT_BASE[theme["mode"]]), _block(CSS, theme["id"])
    assert {k: block[k] for k in imp.FROM_KIT} == {k: kit[k] for k in imp.FROM_KIT}
    assert re.search(r':root\[data-theme="' + theme["id"] + r'"\][^}]*color-scheme: ' + theme["mode"] + ";", CSS)


@pytest.mark.parametrize("theme", IDS)
def test_the_chart_steps_against_the_panel_and_the_relief_rule(theme):
    block = _block(CSS, theme)
    below = [f"c{i}" for i in range(1, 9) if _contrast(block[f"c{i}"], block["panel"]) < 3.0]
    assert below == RELIEF.get(theme, [])


def test_the_relief_rule_names_only_listed_themes():
    assert set(RELIEF) <= set(IDS)


# --- the generator ----------------------------------------------------------------------------------------------------

NX = {"bg": "#101010", "panel": "#181818", "panel-2": "#202020", "log-bg": "#0A0A0A", "line": "#303030",
      "td-line": "rgba(48, 48, 48, 0.5)", "ink": "#EEEEEE", "ink-dim": "#AAAAAA", "ink-faint": "#666666", "amber": "#E0AF68",
      "red": "#F7768E", "blue": "#7AA2F7", "green": "#9ECE6A", "row-sel": "rgba(224, 175, 104, 0.1)",
      "btn-primary-ink": "#15161E"}
KIT = "".join(f':root[data-theme="{name}"] {{\n  --shadow: 0 1px 2px rgba(0,0,0,.2);\n  --pop-shadow: 0 9px 9px rgba(0,0,0,.5);\n'
              + "".join(f"  --c{i}: #{i}{i}{i}{i}{i}{i};\n" for i in range(1, 9)) + "}\n" for name in ("ledger", "dark"))


def _export(tmp_path: Path, themes: dict, fmt: str = "noetrix-themes") -> str:
    path = tmp_path / "noetrix-themes-test.json"
    path.write_text(json.dumps({"format": fmt, "themes": themes}), encoding="utf-8")
    return str(path)


def _theme(mode: str = "dark", label: str | None = None, **changed: str) -> dict:
    css = "".join(f"--{k}: {v};" for k, v in {**NX, **changed}.items())
    return {"mode": mode, "css": css, **({"label": label} if label else {})}


@pytest.fixture
def static(tmp_path, monkeypatch) -> Path:
    """A static directory of the test's own, holding one kit snapshot's tokens."""
    root = tmp_path / "static"
    (root / "vendor" / "arsenal@9" / "tokens").mkdir(parents=True)
    (root / "vendor" / "arsenal@9" / "tokens" / "tokens.css").write_bytes(KIT.encode())
    monkeypatch.setattr(imp, "STATIC", root)
    return root


def test_the_generator_writes_the_css_and_the_listing(static, tmp_path, capsys):
    themes = {"night-owl": _theme(), "day-owl": _theme("light", label="Day & Owl")}
    assert imp.main([_export(tmp_path, themes)]) == 0
    css, listing = (static / "themes-noetrix.css").read_bytes(), (static / "themes-noetrix.json").read_bytes()
    assert b"\r" not in css + listing                                       # LF on every platform
    assert json.loads(listing) == [{"id": "night-owl", "name": "Night Owl", "mode": "dark"},
                                   {"id": "day-owl", "name": "Day & Owl", "mode": "light"}]
    block = _block(css.decode(), "night-owl")
    assert block["ground"] == "#101010" and block["accent"] == "#E0AF68" and block["accent-soft"] == "rgba(224,175,104,0.1)"
    assert block["c3"] == "#333333" and block["pop-shadow"] == "0 9px 9px rgba(0,0,0,.5)"      # from the kit's block
    assert "color-scheme: light;" in css.decode() and '.tsw[data-theme-id="day-owl"]{--a:#101010;--b:#E0AF68}' in css.decode()
    assert "2 themes" in capsys.readouterr().out


def test_the_same_export_gives_the_same_bytes(static, tmp_path):
    export = _export(tmp_path, {"night-owl": _theme()})
    imp.main([export])
    first = (static / "themes-noetrix.css").read_bytes(), (static / "themes-noetrix.json").read_bytes()
    imp.main([export])
    assert first == ((static / "themes-noetrix.css").read_bytes(), (static / "themes-noetrix.json").read_bytes())


@pytest.mark.parametrize(("themes", "fmt", "message"), [
    ({"night-owl": _theme()}, "other", "not a Noetrix theme export"),
    ({"dark": _theme()}, "noetrix-themes", "clashes"),
    ({"Night Owl": _theme()}, "noetrix-themes", "plain slug"),
    ({"night-owl": _theme("sepia")}, "noetrix-themes", "mode must be light or dark"),
    ({"night-owl": _theme(ink="red")}, "noetrix-themes", "--ink is not a colour"),
    ({"night-owl": _theme(amber="rgb(1, 2, 3)")}, "noetrix-themes", "--amber must be a #rrggbb colour"),
    ({"night-owl": {"mode": "dark", "css": "--bg: #101010;"}}, "noetrix-themes", "'night-owl'.*misses.*--amber"),
])
def test_a_bad_export_raises_and_writes_nothing(static, tmp_path, themes, fmt, message):
    with pytest.raises(ValueError, match=message):
        imp.main([_export(tmp_path, {"fine": _theme(), **themes}, fmt)])
    assert not (static / "themes-noetrix.css").exists() and not (static / "themes-noetrix.json").exists()


def test_a_static_directory_without_exactly_one_kit_raises(static, tmp_path):
    (static / "vendor" / "arsenal@10" / "tokens").mkdir(parents=True)
    (static / "vendor" / "arsenal@10" / "tokens" / "tokens.css").write_bytes(KIT.encode())
    with pytest.raises(ValueError, match="exactly one"):
        imp.main([_export(tmp_path, {"night-owl": _theme()})])


def test_no_argument_is_a_usage_error(capsys):
    assert imp.main([]) == 2 and "import_noetrix_themes.py" in capsys.readouterr().err
