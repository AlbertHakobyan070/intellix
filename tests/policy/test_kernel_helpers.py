"""M4-6: the in-kernel helpers (`dsa_kernel`: col, show, pii) and the two copies of `aggregate_ok` (M4a §6.2)."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import dsa_kernel
import dsa_kernel.show as ksh
import pytest

from ds_agents.policy import data_policy as dp
from ds_agents.sandboxd.contract import ShowLimits
from tests.policy import fake_pii

pd = pytest.importorskip("pandas")  # the `checks` extra; CI installs only `dev`

MIME = "application/vnd.dsa.aggregate+json"
ROOT = Path(__file__).parents[2]


@pytest.fixture
def shown(monkeypatch):
    out: list = []
    monkeypatch.setattr(ksh, "_display", lambda bundle: out.append(bundle))
    return out


UNITS = 10_000                                   # a step whose data bounds every n used below (M4a Revision 17)


def limits(n=10, chars=64, rows=50, max_n=UNITS):
    ksh.set_limits(small_cell_n=n, cell_chars=chars, max_rows=rows, max_n=max_n if n > 0 else None)


def test_the_charters_show_shapes_display_and_run_1s_shapes_raise(shown):
    """L-97: the analyst charter's two shapes are the ones show accepts; the six calls B9's second live run made all raise."""
    limits()
    df = pd.DataFrame({"arm": ["a"] * 40 + ["b"] * 15, "y": [float(i) for i in range(55)]})
    charter = (ROOT / "src" / "ds_agents" / "agents" / "charters" / "analyst.md").read_text(encoding="utf-8")
    example = re.search(r"`(dsa_kernel\.show\(df\.groupby.*?\))`", charter, re.S)
    assert example, "the analyst charter lost its shape (b) example"
    eval(" ".join(example.group(1).split()), {"dsa_kernel": dsa_kernel, "df": df})          # the charter's own text, evaluated
    dsa_kernel.show({"estimate": 1.5, "ci_low": 0.2, "ci_high": 2.8}, n=55)
    assert len(shown) == 2
    for args, kwargs in [(([1, 2],), {"n": 100}), (("text",), {}), ((pd.DataFrame({"r": [1]}),), {"n": 200}),
                         (({"a": 1.0},), {"n": 5}), ((1,), {}), ((1,), {"n": 3})]:
        with pytest.raises(TypeError):
            dsa_kernel.show(*args, **kwargs)
    assert len(shown) == 2


def test_set_limits_is_keyword_only_and_needs_max_n():
    with pytest.raises(TypeError):
        ksh.set_limits(10, 64, 50, 100)  # type: ignore[misc]
    with pytest.raises(TypeError):
        ksh.set_limits(small_cell_n=10, cell_chars=64, max_rows=50)  # type: ignore[call-arg]


def test_show_before_limits_raises(monkeypatch, shown):
    monkeypatch.setattr(ksh, "_LIMITS", None)
    with pytest.raises(RuntimeError):
        ksh.show({"a": 1}, n=20)


def test_show_refuses_raw_frame_and_mapping_without_n_under_redacted(shown):
    limits(10)
    with pytest.raises(TypeError):
        ksh.show(pd.DataFrame({"a": [1, 2]}))
    with pytest.raises(TypeError):
        ksh.show({"mean": 1.5})
    with pytest.raises(TypeError):
        ksh.show({"mean": 1.5}, n=9)
    with pytest.raises(TypeError):
        ksh.show(7319.8642)
    with pytest.raises(TypeError):
        ksh.show([1, 2, 3], n=20)           # a list that is not rows of mappings
    assert shown == []


def test_show_suppresses_small_rows_under_redacted_but_shows_them_with_zero(shown):
    df = pd.DataFrame({"arm": ["a", "b"], "mean": [1.0, 2.0], "n": [8, 12]})
    limits(10)
    ksh.show(df, title="t")
    assert shown[-1][MIME]["values"] == ["<10", {"arm": "b", "mean": 2.0, "n": 12}]
    limits(0)
    ksh.show(df, title="t")
    assert shown[-1][MIME]["values"][0] == {"arm": "a", "mean": 1.0, "n": 8}      # cloud_ok: the n = 8 means are shown
    ksh.show({"mean": 1.5})                                                        # no n needed when small_cell_n is 0
    assert shown[-1][MIME] == {"title": "", "values": {"mean": 1.5}, "n": None}


def test_show_cuts_strings(shown):
    limits(10, chars=8)
    ksh.show({"k": "x" * 50}, title="y" * 50, n=10)
    p = shown[-1][MIME]
    assert p["values"] == {"k": "x" * 8} and p["title"] == "y" * 8 and p["n"] == 10
    assert shown[-1].keys() == {MIME}


def test_show_series_is_a_typeerror(shown):
    limits(10)
    with pytest.raises(TypeError):
        ksh.show(pd.Series([1, 2, 3]), n=20)
    assert shown == []


def test_module_is_callable_as_the_contract_spells_it():
    _run("import dsa_kernel, dsa_kernel.show\nimport pandas as pd\n"
         "dsa_kernel.show.set_limits(small_cell_n=10, cell_chars=64, max_rows=50, max_n=1000)\n"
         "out = []\ndsa_kernel.show._display = out.append\n"
         "for i in range(100):\n    dsa_kernel.show(pd.DataFrame({'n': [12 + i]}), title='t')\n"
         "assert len(out) == 100 and callable(dsa_kernel.show.aggregate_ok)")


def test_show_grouped_frame_keeps_index_labels(shown):
    limits(0)
    df = pd.DataFrame({"tier": ["gold", "gold", "silver"], "salary": [1.0, 2.0, 3.0]})
    ksh.show(df.groupby("tier").agg(mean=("salary", "mean"), n=("salary", "size")), title="by tier")
    assert shown[-1][MIME]["values"] == [{"tier": "gold", "mean": 1.5, "n": 2}, {"tier": "silver", "mean": 3.0, "n": 1}]


def test_show_unnamed_string_index_and_name_collision(shown):
    limits(0)
    ksh.show(pd.DataFrame.from_dict({"gold": {"mean": 5.5, "n": 12}, "silver": {"mean": 19.0, "n": 15}}, orient="index"))
    assert shown[-1][MIME]["values"] == [{"index": "gold", "mean": 5.5, "n": 12}, {"index": "silver", "mean": 19.0, "n": 15}]
    ksh.show(pd.DataFrame({"n": [12, 13]}, index=pd.Index(["p1", "p2"])))
    assert [r["index"] for r in shown[-1][MIME]["values"]] == ["p1", "p2"]
    df = pd.DataFrame({"tier": ["a", "b"], "n": [12, 13]}).set_index("tier")
    df["tier"] = ["x", "y"]
    with pytest.raises(TypeError):
        ksh.show(df)
    ksh.show(pd.Series([2020, 2020, 2021, 2021, 2021]).value_counts().to_frame("n"))
    assert shown[-1][MIME]["values"] == [{"index": 2021, "n": 3}, {"index": 2020, "n": 2}]
    ksh.show(pd.DataFrame({"n": [4, 5]}, index=[2019, 2020]))
    assert [r["index"] for r in shown[-1][MIME]["values"]] == [2019, 2020]
    ksh.show(pd.DataFrame({"n": [4, 5]}))                                         # default positional index: dropped
    assert shown[-1][MIME]["values"] == [{"n": 4}, {"n": 5}]
    with pytest.raises(TypeError):
        ksh.show(pd.DataFrame({"index": [1], "level_0": [3], "n": [2]}, index=["a"]))


def test_show_row_limit_and_numpy_scalars(shown):
    limits(0, rows=3)
    with pytest.raises(TypeError):
        ksh.show(pd.DataFrame({"n": [1, 2, 3, 4]}))
    ksh.show(pd.DataFrame({"n": [1, 2], "m": [0.5, float("nan")]}))
    assert shown[-1][MIME]["values"] == [{"n": 1, "m": 0.5}, {"n": 2, "m": None}]
    with pytest.raises(TypeError):
        ksh.show(pd.DataFrame({"n": [1.5]}))                                      # n must be an integer column
    with pytest.raises(TypeError):
        ksh.show(pd.DataFrame({"n": [1], "x": [float("inf")]}))


def _cases():
    ok = {"title": "t", "values": {"a": 1}, "n": 12}
    return [
        (ok, True), ({**ok, "n": 9}, False), ({**ok, "n": None}, False), ({**ok, "title": "t" * 65}, False),
        ({**ok, "values": 3}, True), ({**ok, "values": "s" * 65}, False), ({**ok, "values": {"a": [1]}}, False),
        ({**ok, "values": {"a": {"b": 1}}}, False), ({**ok, "values": {"k" * 65: 1}}, False),
        ({"title": "t", "values": [{"n": 10, "m": 1}], "n": None}, True),
        ({"title": "t", "values": [{"n": 9, "m": 1}], "n": None}, False),
        ({"title": "t", "values": ["<10", {"n": 11}], "n": None}, True),
        ({"title": "t", "values": ["<5"], "n": None}, False),
        ({"title": "t", "values": [{"n": True}], "n": None}, False),
        ({"title": "t", "values": [{"m": 1}], "n": None}, False),
        ({"title": "t", "values": [{"n": 20}] * 51, "n": None}, False),
        ({"title": "t", "values": [{"n": 20}] * 50, "n": None}, True),
        ({"values": {"a": 1}, "n": 12}, False), ({**ok, "extra": 1}, False), ([], False), ("x", False),
        ({**ok, "values": {"a": float("inf")}}, False), ({**ok, "n": 1.5}, False), ({**ok, "n": True}, False),
    ]


@pytest.mark.parametrize("small", [10, 0])
def test_aggregate_ok_copies_agree(small):
    lim = ShowLimits(small_cell_n=small, cell_chars=64, max_rows=50, max_n=UNITS if small else None)
    seen = set()
    for payload, _ in _cases():
        a, b = dp.aggregate_ok(payload, lim), ksh.aggregate_ok(payload, lim.model_dump())
        assert a == b, payload
        seen.add(a)
    assert seen == {True, False}
    if small == 10:
        for payload, expect in _cases():
            assert dp.aggregate_ok(payload, lim) is expect, payload


def _run(code: str) -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT / "images" / "ds-py"), str(ROOT)])}
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(ROOT), env=env)


def test_dsa_kernel_import_is_light():
    _run("import sys, dsa_kernel, dsa_kernel.show\n"
         "bad = [m for m in ('presidio_analyzer', 'spacy', 'IPython') if m in sys.modules]\n"
         "assert not bad, bad")


def test_pii_with_fake_engine_imports_neither_presidio_nor_spacy():
    _run("import sys\nfrom tests.policy import fake_pii\nimport dsa_kernel.pii as pii\n"
         "e = fake_pii.FakePII(); pii._engine = lambda: e\n"
         "assert pii.scan('Jane Roe', sample_rows=1) and pii.mask('Jane Roe') == '<PERSON>'\n"
         "bad = [m for m in ('presidio_analyzer', 'spacy') if m in sys.modules]\nassert not bad, bad")


def test_col_resolves_alias():
    df = pd.DataFrame({"city": ["a", "b"], "x": [1, 2]})
    alias = "col_" + hashlib.sha256(b"city").hexdigest()[:8]
    assert dsa_kernel.col(df, alias).tolist() == ["a", "b"]
    assert dsa_kernel.col(df, "x").tolist() == [1, 2]
    with pytest.raises(KeyError):
        dsa_kernel.col(df, "col_00000000")
    with pytest.raises(KeyError):
        dsa_kernel.col(df, "nope")


def test_redacted_chart_grouped_by_flagged_column_through_col(shown):
    limits(10)
    df = pd.DataFrame({"city": ["a"] * 12 + ["b"] * 11, "v": range(23)})
    alias = "col_" + hashlib.sha256(b"city").hexdigest()[:8]
    g = df.groupby(dsa_kernel.col(df, alias))["v"].agg(["mean", "size"]).reset_index()
    g.columns = ["g", "mean", "n"]
    ksh.show(g, title="by city")
    assert [r["n"] for r in shown[-1][MIME]["values"]] == [12, 11]


def test_pii_scan_no_values_and_mask(monkeypatch):
    import dsa_kernel.pii as pii

    fake_pii.install(monkeypatch)
    df = pd.DataFrame({"note": [f"mail {fake_pii.PLANTED_EMAIL}", f"call {fake_pii.PLANTED_PHONE}", None, "x"],
                       "who": [fake_pii.PLANTED_NAME, "z", "z", "z"], "num": [1, 2, 3, 4]})
    res = pii.scan(df, sample_rows=10)
    assert res == [{"column": "note", "entity_type": "EMAIL_ADDRESS", "count": 1},
                   {"column": "note", "entity_type": "PHONE_NUMBER", "count": 1},
                   {"column": "who", "entity_type": "PERSON", "count": 1}]
    blob = repr(res)
    assert fake_pii.PLANTED_EMAIL not in blob and fake_pii.PLANTED_NAME not in blob
    assert pii.scan(df["who"], sample_rows=1) == [{"column": "who", "entity_type": "PERSON", "count": 1}]
    assert pii.scan(df["who"], sample_rows=0) == []
    assert pii.scan(f"hi {fake_pii.PLANTED_NAME}", sample_rows=1) == [{"column": None, "entity_type": "PERSON", "count": 1}]
    assert pii.mask(f"{fake_pii.PLANTED_NAME} <{fake_pii.PLANTED_EMAIL}>") == "<PERSON> <<EMAIL_ADDRESS>>"
    assert pii.mask("clean") == "clean"
    assert pii.scan(f"hi {fake_pii.PLANTED_NAME}") == [{"column": None, "entity_type": "PERSON", "count": 1}]  # sample_rows=1
    dup = pd.DataFrame([[fake_pii.PLANTED_NAME, "z"]], columns=["who", "who"])
    assert pii.scan(dup, sample_rows=5) == [{"column": "who", "entity_type": "PERSON", "count": 1}]
    mixed = pd.DataFrame({1: [fake_pii.PLANTED_NAME], "1": ["z"]})
    assert pii.scan(mixed, sample_rows=5) == [{"column": "1", "entity_type": "PERSON", "count": 1}]


def test_pii_spans_and_mask_union_of_overlaps(monkeypatch):
    import dsa_kernel.pii as pii

    fake_pii.install(monkeypatch)
    text = f"hi {fake_pii.PLANTED_NAME} at {fake_pii.PLANTED_EMAIL}"
    assert pii.spans(text) == [(3, 11, "PERSON"), (15, 35, "EMAIL_ADDRESS")]
    assert pii.spans("clean") == []

    class Overlap:      # PHONE_NUMBER 5..17 and DATE_TIME 13..22 partly overlap; PERSON 0..2 sits apart
        def analyze(self, text):
            S = fake_pii.Span
            return [S("DATE_TIME", 13, 22), S("PHONE_NUMBER", 5, 17), S("PERSON", 0, 2)]

    monkeypatch.setattr(pii, "_engine", lambda: Overlap())
    assert pii.spans("x" * 30) == [(0, 2, "PERSON"), (5, 17, "PHONE_NUMBER"), (13, 22, "DATE_TIME")]
    assert pii.mask("call 555-010-7788 2024 now") == "<PERSON>ll <PHONE_NUMBER> now"


def test_show_column_names_colliding_after_the_cut_raise(shown):
    limits(0, 8, 50)
    with pytest.raises(TypeError, match="collide"):
        ksh.show(pd.DataFrame({"revenue_q1": [1], "revenue_q2": [2], "n": [3]}))
    assert shown == []
    with pytest.raises(TypeError, match="collide"):
        ksh.show(pd.DataFrame([[1.0, 2.0, 12]], columns=["revenue", "revenue", "n"]))
    assert shown == []


def test_sentinel_through_real_show_and_filter(shown):
    import json

    from ds_agents.policy.data_policy import DataPolicyFilter
    from tests.policy.test_data_policy import blk, header

    df = pd.read_csv(Path(__file__).parent / "sentinel.csv")
    limits(10, 64, 50)
    texts = []
    row = df.iloc[0]
    for bad in (lambda: ksh.show(row.to_dict()), lambda: ksh.show(row.to_dict(), n=3),
                lambda: ksh.show(row.to_dict(), n=1), lambda: (_ for _ in ()).throw(ValueError(str(row.tolist())))):
        with pytest.raises((TypeError, ValueError)) as e:
            bad()
        texts.append(f"{e.type.__name__}: {e.value}")
    ksh.show(df.groupby("tier").size().reset_index(name="n"), title="by tier")
    body = "\n".join([header(), *(blk("error", t) for t in texts), blk("display", json.dumps(shown[-1][MIME]), MIME, n=9)])
    for pol in ("redacted", "cloud_ok"):
        out = DataPolicyFilter().filter_text(body, data_policy=pol, source="sandbox.exec", show=dp.show_limits(pol, max_n=UNITS))
        assert pol != "redacted" or '"n":' in out                    # the by-tier table passed: the real path ran
        for tok in ("7319.8642", "7319", "8642", "ZQX-SENTINEL-41"):
            assert tok not in out, (pol, tok, out)


def test_real_engine_never_downloads(monkeypatch):
    import dsa_kernel.pii as pii

    monkeypatch.setattr(pii.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError, match="en_core_web_lg"):
        pii._engine.__wrapped__()


# --- M4a Revision 17: the unit bound, in both copies (the security auditor's red-team cases, B9 r3's shapes) -------------------

RED = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50}
OFFSET_TABLE = {"n": None, "title": "x (n offset by 100)", "values": [{"item": "sumA", "n": 115}, {"item": "sumC", "n": 100}]}
ROWSUMS = {"n": None, "title": "rowsums+100", "values": [{"item": f"rows{i}", "n": 105} for i in range(6)]}
ARM_TOTALS = {"n": 15, "title": "", "values": {"a_total": 0, "b_total": 4}}       # count_zero_arm_unequal: arm a has 5 units
BITS = {"n": 100, "title": "", "values": {"const": 0, "mde_ok": 0}}                # paired_n4_skew_gate: 4 pairs
MARKERS = {"n": None, "title": "arms", "values": ["<10", "<10"]}


def _rev17_cases():
    """(payload, limits, expected) for both copies: every case of the auditor's table."""
    big = {**RED, "max_n": 200}
    cases = [(payload, {**RED, "max_n": 0}, False) for payload in (OFFSET_TABLE, ROWSUMS, ARM_TOTALS, BITS, MARKERS)]
    cases += [
        ({"n": 201, "title": "", "values": {"p": 0.5}}, big, False),
        ({"n": None, "title": "", "values": [{"g": "a", "n": 201, "m": 1.0}]}, big, False),
        ({"n": 200, "title": "", "values": {"p": 0.5}}, big, True),
        ({"n": None, "title": "", "values": [{"g": "a", "n": 200, "m": 1.0}]}, big, True),
        ({"n": None, "title": "", "values": ["<10", {"g": "a", "n": 12}]}, big, True),         # markers pass when not blind
        ({"n": 201, "title": "", "values": [{"g": "a", "n": 12}]}, big, False),                # a table's own n is bounded too
        ({"n": 50, "title": "", "values": {"p": 0.5}}, {**RED, "max_n": None}, False),         # fail closed: no bound
        ({"n": 50, "title": "", "values": {"p": 0.5}}, RED, False),                            # max_n absent
        ({"n": 50, "title": "", "values": {"p": 0.5}}, {**RED, "max_n": 9}, False),            # below small_cell_n: blind
        (BITS, {"small_cell_n": 0, "cell_chars": 64, "max_rows": 50, "max_n": None}, True),  # cloud_ok: unchanged
        (OFFSET_TABLE, {"small_cell_n": 0, "cell_chars": 64, "max_rows": 50, "max_n": 0}, True),   # small_cell_n 0 ignores max_n
    ]
    return cases


@pytest.mark.parametrize(("payload", "lim", "expect"), _rev17_cases())
@pytest.mark.parametrize("copy", ["filter", "kernel"])
def test_aggregate_ok_unit_bound_in_both_copies(payload, lim, expect, copy):
    ok = dp.aggregate_ok if copy == "filter" else ksh.aggregate_ok
    assert ok(payload, lim) is expect
    if "max_n" in lim and (lim["max_n"] is not None or lim["small_cell_n"] == 0):
        assert dp.aggregate_ok(payload, ShowLimits(**lim)) is expect                         # the model, as the filter gets it


def test_show_is_blind_below_small_cell_n_and_refuses_an_n_above_max_n(shown):
    limits(10, max_n=0)
    for args, kwargs in [(({"p": 0.5},), {"n": 10}), ((pd.DataFrame({"n": [12]}),), {}), ((MARKERS["values"][:0],), {})]:
        with pytest.raises(TypeError) as e:
            ksh.show(*args, **kwargs)
        assert str(e.value) == ksh.BLIND == ("show: under redacted this step's data has fewer than small_cell_n units; "
                                             "nothing is shown")
    limits(10, max_n=12)
    with pytest.raises(TypeError, match=r"^show: n exceeds the data's rows$"):
        ksh.show({"m": 1.0}, n=13)
    with pytest.raises(TypeError, match=r"^show: n exceeds the data's rows$"):
        ksh.show(pd.DataFrame({"g": ["a"], "n": [13]}))                   # a row above max_n raises, never becomes a marker
    assert shown == []
    ksh.show({"m": 1.0}, n=12)
    ksh.show(pd.DataFrame({"g": ["a", "b"], "n": [12, 3]}))
    assert shown[-1][MIME]["values"] == [{"g": "a", "n": 12}, "<10"] and shown[0][MIME]["n"] == 12
    limits(0)                                                             # cloud_ok: max_n null, nothing bounded
    ksh.show({"m": 1.0}, n=10**9)
    assert shown[-1][MIME]["n"] == 10**9


def test_a_cells_own_set_limits_changes_show_only_never_the_check(shown):
    """show is advisory: a cell may reset its limits, but the agent's and the filter's checks use the step's own (M4a §4.3)."""
    ksh.set_limits(small_cell_n=10, cell_chars=64, max_rows=50, max_n=10**6)
    ksh.show({"v": 15}, title="x", n=115)
    payload = shown[-1][MIME]
    assert payload == {"title": "x", "values": {"v": 15}, "n": 115}
    step = {**RED, "max_n": 6}
    assert ksh.aggregate_ok(payload, step) is False and dp.aggregate_ok(payload, ShowLimits(**step)) is False


# --- M4a Revision 17: U_min from the profiler's own unit counts (complete pairs; a one-sample outcome's non-null values) -------

def _real_profile(frame, args):
    from dsa_kernel import design

    outcome, arms = design.outcome_and_arms(frame, args)
    cols = [{"name": str(c), "dtype": "float", "role": "numeric", "n_non_null": int(frame[c].notna().sum()),
             "n_null": int(frame[c].isna().sum()), "n_unique": None, "numeric": None} for c in frame.columns]
    p = {"input": "data", "sha256": "a" * 64, "media_type": "text/csv", "n_rows": len(frame), "columns": cols,
         "outcome": outcome, "arms": arms, "profiler": "dsa_kernel.profile 1.0.0", "image_digest": "sha256:" + "b" * 64}
    dp.validate_profile(p)
    return p


@pytest.mark.parametrize(("frame", "args"), [
    (pd.DataFrame({"A": [1.0] * 4 + [2.0] * 8 + [None] * 8, "B": [1.5] * 4 + [None] * 8 + [3.0] * 8}),     # wide: 12+12, 4 pairs
     {"value_columns": ["A", "B"], "paired": True}),
    (pd.DataFrame({"u": [*range(4), *range(100, 108), *range(4), *range(200, 208)], "arm": ["pre"] * 12 + ["post"] * 12,
                   "y": [float(i) for i in range(24)]}),                                                 # long: 12 + 12, 4 pairs
     {"outcome_column": "y", "arm_column": "arm", "unit_column": "u", "paired": True}),
    (pd.DataFrame({"y": [1.0, 2.0, 3.0, 4.0] + [None] * 96}), {"outcome_column": "y"}),                 # one-sample: 4 of 100
])
def test_paired_and_one_sample_data_with_four_units_is_blind(frame, args):
    """Review r1 of Revision 17: counts per arm (12) or n_rows (100) hid the 4 units the analysis has; a re-declared n leaked."""
    p = _real_profile(frame, args)
    staged = [("dataset.tabular", "a" * 64)]
    assert dp.unit_bound([p], staged) == 0 and dp.blind_cause([p], staged) == "small_data"
    claim = {"title": "paired diff", "values": {"mean_diff": 0.5, "t": 1.1}, "n": 12}
    show = dp.show_limits("redacted", max_n=dp.unit_bound([p], staged))
    assert not dp.aggregate_ok(claim, show) and not ksh.aggregate_ok(claim, show.model_dump())
