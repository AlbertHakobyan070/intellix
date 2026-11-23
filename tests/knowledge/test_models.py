"""The M6 freeze package's models and seams (docs/contracts/M6.md §2.1, §3.1, §3.5, §8.1, §9.2, §10.2, §13 W0k-a).

Hermetic. Part 1: the eight JSON Schemas and goldens (`contracts/schemas/<name>.v1.json`, `contracts/golden/<name>.v1.json`,
serialised as M1.md §2.7 has it; `DSA_WRITE_SCHEMAS=1` rewrites them). Part 2: every validator of `EvidenceItem` and
`EvidenceBundle` has a refusing case. Part 3: `WarningCode` and `BANNERS` against §9.2. Part 4: `Episode`, `PinMemory`, the route
models. Part 5: `knowledge.setup`. Part 6: the engines edits (`retrieval_locality`, the quoted chunk id, `timeout_s`). Part 7: the
`knowledge.navigator` pack."""
from __future__ import annotations

import copy
import dataclasses
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import httpx
import pytest
from pydantic import ValidationError

from ds_agents import knowledge
from ds_agents.agents import researcher
from ds_agents.engines.noetrix_client import NoetrixClient, NoetrixError
from ds_agents.engines.schema import ProviderSpec
from ds_agents.knowledge import argus_client, commands, credibility, evidence, noetrix, router
from ds_agents.knowledge.commands import ResolveConflict
from ds_agents.knowledge.evidence import BANNERS, EvidenceBundle, EvidenceItem, WarningCode, bundle_id, citable
from ds_agents.knowledge.router import ROUTE_TABLE, RouteDecision, RouteRule, SubQuestion
from ds_agents.plan.content import ContentError
from ds_agents.plan.ir import Conflict, Credibility
from ds_agents.plan.skills import load_pack
from ds_agents.services import librarian
from ds_agents.services.librarian import Episode, PinMemory
from ds_agents.tools import data_tools
from ds_agents.tools import registry as tool_registry

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
SHA = "a" * 64
RUN = "run_01JC000000000000000000000A"
STEP = "research.knowledge"
WHEN = "2026-11-22T12:00:00Z"


# --- fixtures: one valid instance of each model ---------------------------------------------------------------------

def cred(base: float = 0.85) -> dict:
    return {"base": base, "freshness": 1.0, "corroboration": 1.0, "verdict": 1.0, "cap": None, "score": base}


def doc(**over) -> dict:
    """A valid `noetrix_chunk` item as JSON; `over` replaces keys."""
    item = {"id": "nx001", "source_kind": "noetrix_chunk", "provenance": "source", "authority": "book_paper",
            "locator": {"id": "c1", "origin_id": "o1", "source_file": "stats/anova.md", "pages": [3], "heading": "ANOVA",
                        "vault": "DS_AUA_Toolkit"},
            "quote": "the F test compares between and within group variance", "quote_verified": True, "credibility": cred(),
            "retrieved_at": WHEN, "content_sha256": SHA, "flags": []}
    return {**item, **over}


def web(**over) -> dict:
    page = {"id": "wb001", "source_kind": "web_page", "provenance": "web", "authority": "official",
            "locator": {"url": "https://docs.python.org/3/", "final_url": "https://docs.python.org/3/",
                        "canonical_url": "https://docs.python.org/3/", "title": "Python", "published": None},
            "quote": "Python 3.12 is current", "quote_verified": True, "credibility": cred(), "retrieved_at": WHEN,
            "content_sha256": SHA, "flags": []}
    return {**page, **over}


def artifact(**over) -> dict:
    item = {"id": "af001", "source_kind": "artifact", "provenance": "computed", "authority": None,
            "locator": {"alias": "art://demo/" + RUN + "/eda.profile/profile", "sha256": SHA, "pointer": "/n", "cell_id": None},
            "quote": None, "quote_verified": False, "credibility": cred(1.0), "retrieved_at": None, "content_sha256": SHA,
            "flags": []}
    return {**item, **over}


def owner(**over) -> dict:
    item = {"id": "ow001", "source_kind": "owner", "provenance": "owner", "authority": None,
            "locator": {"question_id": "q1", "answered_by": "owner:7"}, "quote": "use Welch", "quote_verified": True,
            "credibility": cred(0.9), "retrieved_at": None, "content_sha256": SHA, "flags": []}
    return {**item, **over}


def model_item(**over) -> dict:
    item = {"id": "mk001", "source_kind": "model", "provenance": "model", "authority": None,
            "locator": {"role": "knowledge.synthesize", "call_seq": 4}, "quote": "an answer", "quote_verified": False,
            "credibility": cred(0.3), "retrieved_at": None, "content_sha256": SHA, "flags": []}
    return {**item, **over}


def decision(**over) -> dict:
    return {"sub_question": "q1", "kind": "method", "route": "noetrix", "reason": "the vault covers methods",
            "classified_by": "declared", "attempt_index": 0, **over}


def bundle(**over) -> dict:
    base = {"schema_v": 1, "id": bundle_id(RUN, STEP, "q1"), "run_id": RUN, "step_id": STEP, "sub_question": "Which test?",
            "kind": "method", "route": "noetrix", "route_reason": "vault", "routes_tried": [decision()], "coverage": "covered",
            "confidence": "high", "items": [doc(), web()], "conflicts": [], "warnings": [], "dropped_generated": 0,
            "vault": "DS_AUA_Toolkit", "cost": {"noetrix_queries": 1.0}}
    return {**base, **over}


def episode(**over) -> dict:
    base = {"schema_v": 1, "id": librarian.episode_id("demo", RUN, "run_summary", "summary"), "project_id": "demo", "run_id": RUN,
            "kind": "run_summary", "key": "summary", "title": "AB test", "facts": {"status": "completed", "outputs": ["report"]},
            "summary": None, "summary_status": "skipped", "refs": [], "data_policy": "cloud_ok", "created_at": WHEN}
    return {**base, **over}


GOLDEN_INSTANCES = {
    "route_rule": (RouteRule, ROUTE_TABLE["current_fact"].model_dump(mode="json")),
    "sub_question": (SubQuestion, {"id": "q1", "text": "Which test fits two skewed groups?", "kind": None, "scope_words": "stats",
                                   "decision_critical": False, "default": None}),
    "route_decision": (RouteDecision, decision()),
    "evidence_item": (EvidenceItem, doc()),
    "evidence_bundle": (EvidenceBundle, bundle()),
    "episode": (Episode, episode()),
    "pin_memory": (PinMemory, {"project": "demo", "ref": "art://demo/" + RUN + "/report/report", "note": "keep"}),
    "resolve_conflict": (ResolveConflict, {"run_id": RUN, "bundle_sha256": SHA, "conflict_id": "c1", "winner": "nx001"}),
}


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected          # git on Windows may check out CRLF


# --- 1. schemas and goldens -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_schema_file_is_the_generated_one(name):
    check_file(SCHEMAS / f"{name}.v1.json", serialise(GOLDEN_INSTANCES[name][0].model_json_schema()))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_the_golden_instance_validates_and_regenerates_byte_equal(name):
    model, instance = GOLDEN_INSTANCES[name]
    built = model.model_validate(instance)
    check_file(GOLDEN / f"{name}.v1.json", serialise(built.model_dump(mode="json")))
    again = model.model_validate_json((GOLDEN / f"{name}.v1.json").read_bytes())
    assert again == built and serialise(again.model_dump(mode="json")) == serialise(built.model_dump(mode="json"))


@pytest.mark.parametrize("name", GOLDEN_INSTANCES)
def test_a_schema_holds_no_non_ascii_text_and_every_model_is_closed(name):
    text = (SCHEMAS / f"{name}.v1.json").read_bytes()
    assert text.isascii() and text.endswith(b"\n") and not text.endswith(b"\n\n")
    assert json.loads(text)["additionalProperties"] is False


# --- 2. EvidenceItem ------------------------------------------------------------------------------------------------


def refused(model, document, fragment: str) -> None:
    with pytest.raises(ValidationError, match=fragment):
        model.model_validate(document)


@pytest.mark.parametrize("item", [doc(), doc(provenance="authored", authority="owner"), web(), artifact(), owner(), model_item(),
                                  doc(id="ar001", source_kind="argus_finding", provenance="web", authority="blog",
                                      locator={"argus_run_id": "r1", "finding_ids": ["f1"], "source_id": "s1",
                                               "url": "https://a.example/x", "canonical_url": None, "title": "T",
                                               "published": None})],
                         ids=lambda i: i["source_kind"])
def test_a_valid_item_of_every_source_kind_validates(item):
    EvidenceItem.model_validate(item)


def test_an_item_is_frozen_and_refuses_an_extra_key():
    item = EvidenceItem.model_validate(doc())
    with pytest.raises(ValidationError):
        item.quote = "x"
    refused(EvidenceItem, doc(extra=1), "extra")


@pytest.mark.parametrize("bad", ["nx1", "nx0001", "xx001", "NX001", "nx00a", ""])
def test_an_id_outside_the_grammar_is_refused(bad):
    refused(EvidenceItem, doc(id=bad), "id|String should match")


def test_the_ids_prefix_must_match_the_source_kind():
    refused(EvidenceItem, doc(id="wb001"), "prefix")
    refused(EvidenceItem, web(id="nx001"), "prefix")


@pytest.mark.parametrize("document", [doc(provenance="web"), web(provenance="source"), artifact(provenance="source"),
                                      owner(provenance="source"), model_item(provenance="owner")])
def test_a_source_kind_and_provenance_pair_outside_the_table_is_refused(document):
    refused(EvidenceItem, document, "provenance")


def test_the_string_generated_is_not_constructible():
    refused(EvidenceItem, doc(provenance="generated"), "provenance")
    assert "generated" not in get_args(evidence.Provenance)
    assert "generated" not in json.loads((SCHEMAS / "evidence_item.v1.json").read_text(encoding="ascii"))["properties"][
        "provenance"]["enum"]


def test_a_computed_item_has_no_quote_and_an_owner_or_model_item_needs_one():
    refused(EvidenceItem, artifact(quote="the mean is 4"), "no quote")
    refused(EvidenceItem, artifact(id="cp001", source_kind="computation", quote="x"), "no quote")
    refused(EvidenceItem, owner(quote=None, quote_verified=False), "needs its quote")
    refused(EvidenceItem, model_item(quote=None), "needs its quote")
    refused(EvidenceItem, doc(quote=""), "at least 1")
    refused(EvidenceItem, doc(quote="x" * 1201), "at most 1200")


def test_quote_verified_needs_a_quote_and_is_fixed_for_model_computed_and_owner_items():
    refused(EvidenceItem, doc(quote=None, quote_verified=True), "needs a quote")
    refused(EvidenceItem, model_item(quote_verified=True), "never quote_verified")
    refused(EvidenceItem, artifact(quote_verified=True), "needs a quote")
    refused(EvidenceItem, owner(quote_verified=False), "always quote_verified")
    EvidenceItem.model_validate(doc(quote_verified=False))                 # a kept, unverified chunk is allowed


def test_retrieved_at_is_required_for_the_three_document_kinds_and_a_naive_datetime_is_refused():
    for document in (doc(retrieved_at=None), web(retrieved_at=None)):
        refused(EvidenceItem, document, "needs retrieved_at")
    refused(EvidenceItem, doc(retrieved_at="2026-11-22T12:00:00"), "timezone")
    refused(EvidenceItem, doc(retrieved_at=datetime(2026, 11, 22, 12, 0)), "timezone")
    assert EvidenceItem.model_validate(doc(retrieved_at=datetime(2026, 11, 22, tzinfo=UTC))).retrieved_at.tzinfo is not None
    EvidenceItem.model_validate(owner(retrieved_at=WHEN))                  # optional elsewhere


def test_authority_is_set_exactly_for_the_document_kinds():
    refused(EvidenceItem, doc(authority=None), "authority")
    refused(EvidenceItem, web(authority=None), "authority")
    refused(EvidenceItem, owner(authority="owner"), "authority")
    refused(EvidenceItem, artifact(authority="official"), "authority")
    refused(EvidenceItem, doc(authority="wiki"), "authority")


def test_flags_are_sorted_and_unique_and_closed():
    EvidenceItem.model_validate(doc(flags=["conflict", "stale"]))
    refused(EvidenceItem, doc(flags=["stale", "conflict"]), "sorted and unique")
    refused(EvidenceItem, doc(flags=["stale", "stale"]), "sorted and unique")
    refused(EvidenceItem, doc(flags=["fresh"]), "flags")


def test_the_locator_has_exactly_its_kinds_keys():
    for document in (doc(locator={"id": "c1"}), web(locator={**web()["locator"], "extra": 1}),
                     owner(locator={"question_id": "q1"}), model_item(locator={"role": "r", "call_seq": 1, "x": 1}),
                     artifact(locator={"alias": "a", "sha256": SHA, "pointer": ""})):
        refused(EvidenceItem, document, "exactly the keys")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "ftp://a.example/x", "https://", "https://a b",
                                 "http://" + "a" * 2041, "//a.example/x", 5])
def test_a_locator_url_that_is_not_http_is_refused(url):
    for key in ("url", "final_url", "canonical_url"):
        refused(EvidenceItem, web(locator={**web()["locator"], key: url}), "http\\(s\\) URL")
    refused(EvidenceItem, doc(id="ar001", source_kind="argus_finding", provenance="web", authority="blog",
                              locator={"argus_run_id": "r", "finding_ids": [], "source_id": "s", "url": url,
                                       "canonical_url": None, "title": None, "published": None}), "http\\(s\\) URL")


def test_a_javascript_locator_url_fails_through_the_json_path_too():
    page = web()
    page["locator"]["url"] = "javascript:alert(1)"
    with pytest.raises(ValidationError):
        EvidenceItem.model_validate_json(json.dumps(page))


def test_a_locator_url_may_be_null_where_the_source_gives_none_and_a_title_is_cut_at_300():
    EvidenceItem.model_validate(web(locator={**web()["locator"], "canonical_url": None, "final_url": None}))
    EvidenceItem.model_validate(web(locator={**web()["locator"], "title": "t" * 300}))
    refused(EvidenceItem, web(locator={**web()["locator"], "title": "t" * 301}), "title")


def test_content_sha256_is_64_lowercase_hex_and_credibility_is_m1s_own_model():
    refused(EvidenceItem, doc(content_sha256="A" * 64), "content_sha256|String should match")
    refused(EvidenceItem, doc(credibility={**cred(), "score": 0.2}), "score")
    assert isinstance(EvidenceItem.model_validate(doc()).credibility, Credibility)


def test_only_a_verified_quote_is_citable():
    assert citable(EvidenceItem.model_validate(doc()))
    assert not citable(EvidenceItem.model_validate(doc(quote_verified=False)))
    assert not citable(EvidenceItem.model_validate(model_item()))
    assert not citable(EvidenceItem.model_validate(artifact()))


# --- 2b. EvidenceBundle ---------------------------------------------------------------------------------------------


def conflict(**over) -> dict:
    return {"id": "c1", "items": ["nx001", "wb001"], "rule": "method", "status": "open", "winner": None, "default": "nx001",
            "resolution": "", "note": "", **over}


def test_a_valid_bundle_validates_and_round_trips_through_its_canonical_json():
    built = EvidenceBundle.model_validate(bundle(conflicts=[conflict()], warnings=["items_truncated", "quote_unverified"]))
    assert built.items[0].id == "nx001" and isinstance(built.conflicts[0], Conflict)
    assert evidence.bundle_sha256(built) == evidence.bundle_sha256(EvidenceBundle.model_validate_json(built.model_dump_json()))
    assert len(evidence.bundle_sha256(built)) == 64


def test_the_bundle_id_is_eb_and_26_hex_of_the_jcs_digest():
    assert bundle_id(RUN, STEP, "q1") == bundle_id(RUN, STEP, "q1") != bundle_id(RUN, STEP, "q2")
    assert len(bundle_id(RUN, STEP, "q1")) == 29
    refused(EvidenceBundle, bundle(id="eb_" + "a" * 25), "id|String should match")
    refused(EvidenceBundle, bundle(id="xx_" + "a" * 26), "id|String should match")


def test_a_bundle_needs_at_least_one_route_tried_and_at_most_20_items():
    refused(EvidenceBundle, bundle(routes_tried=[]), "routes_tried|at least 1")
    many = [doc(id=f"nx{i:03d}") for i in range(1, 22)]
    refused(EvidenceBundle, bundle(items=many), "items|at most 20")
    EvidenceBundle.model_validate(bundle(items=many[:20]))


def test_item_ids_and_conflict_ids_are_unique_and_a_conflict_names_only_items_of_the_bundle():
    refused(EvidenceBundle, bundle(items=[doc(), doc()]), "item ids are unique")
    refused(EvidenceBundle, bundle(conflicts=[conflict(), conflict()]), "conflict ids are unique")
    refused(EvidenceBundle, bundle(conflicts=[conflict(items=["nx001", "nx009"])]), "nx009 is not an item")


def test_warnings_are_sorted_unique_and_a_closed_literal():
    refused(EvidenceBundle, bundle(warnings=["quote_unverified", "items_truncated"]), "sorted and unique")
    refused(EvidenceBundle, bundle(warnings=["items_truncated", "items_truncated"]), "sorted and unique")
    refused(EvidenceBundle, bundle(warnings=["made_up"]), "warnings")
    refused(EvidenceBundle, bundle(warnings=["route_needs_step:compute"]), "warnings")


def test_a_bundle_refuses_an_unknown_kind_route_coverage_confidence_and_a_negative_cost():
    for over in ({"kind": "opinion"}, {"route": "oracle"}, {"coverage": "full"}, {"confidence": "certain"}, {"schema_v": 2},
                 {"dropped_generated": -1}, {"cost": {"argus_usd": -0.1}}, {"sub_question": "x" * 401},
                 {"route_reason": "x" * 201}):
        with pytest.raises(ValidationError):
            EvidenceBundle.model_validate(bundle(**over))


def test_a_bundle_holds_an_item_that_fails_validation_nowhere():
    refused(EvidenceBundle, bundle(items=[doc(provenance="generated")]), "provenance")


# --- 3. WarningCode and BANNERS -------------------------------------------------------------------------------------

CONTRACT_CODES = {
    "rules_routing", "coverage_unjudged", "conflicts_unjudged", "needs_compute", "route_needs_step:light_web",
    "route_needs_step:argus", "route_needs_step:ask_owner", "route_needs_step:model", "not_in_vault", "model_knowledge",
    "noetrix_unavailable", "noetrix_loading", "noetrix_timeout", "noetrix_host_refused", "noetrix_refused_policy",
    "noetrix_pre_033", "quote_unverified", "web_source_skipped", "web_parse_limit", "url_not_from_results", "source_url_refused",
    "items_truncated", "web_refused_policy", "argus_refused_policy", "query_blocked", "argus_off", "argus_down",
    "argus_busy_timeout", "argus_quota", "argus_failed", "argus_degraded", "argus_unjudged", "argus_relay_mode",
    "owner_defaulted", "memory_structured_only"}


def test_the_warning_codes_are_the_names_of_the_contracts_table_and_every_one_has_a_banner_entry():
    assert set(get_args(WarningCode)) == CONTRACT_CODES and len(get_args(WarningCode)) == len(CONTRACT_CODES)
    assert set(BANNERS) == CONTRACT_CODES


def test_banners_are_text_except_memory_structured_only_which_has_none_and_the_mapping_is_frozen():
    assert [code for code, text in BANNERS.items() if text is None] == ["memory_structured_only"]
    assert all(isinstance(text, str) and text for code, text in BANNERS.items() if code != "memory_structured_only")
    with pytest.raises(TypeError):
        BANNERS["not_in_vault"] = "x"
    assert BANNERS["not_in_vault"] == "Not in the vault"
    assert BANNERS["model_knowledge"] == "From model knowledge, not from a source"
    assert BANNERS["argus_off"] == BANNERS["argus_down"] == "ARGUS could not run; lighter sources were used"


def test_every_banner_is_the_contracts_text():
    contract = (ROOT / "docs" / "contracts" / "M6.md").read_text(encoding="utf-8")
    section = contract[contract.index("### 9.2 Named degradations"):contract.index("## 10. Data policy")]
    for text in {t for t in BANNERS.values() if t}:
        assert f"| {text} |" in section, text


# --- 4. Episode, PinMemory, the route models ------------------------------------------------------------------------


def test_an_episode_validates_and_its_id_is_the_digest_of_its_identity():
    built = Episode.model_validate(episode())
    assert built.id == librarian.episode_id("demo", RUN, "run_summary", "summary") and len(built.id) == 29
    assert librarian.pin_key("art://x") == __import__("hashlib").sha256(b"art://x").hexdigest()
    assert Episode.model_validate(episode(run_id=None, kind="pin", key=SHA)).run_id is None


def test_an_episode_refuses_an_unknown_kind_a_bad_id_a_summary_that_disagrees_with_its_status_and_a_naive_time():
    for over, fragment in (({"kind": "note"}, "kind"), ({"id": "ep_" + "A" * 26}, "id|String should match"),
                           ({"summary": "text", "summary_status": "skipped"}, "summary is null"),
                           ({"summary": None, "summary_status": "ok"}, "summary is null"),
                           ({"data_policy": "public"}, "data_policy"), ({"created_at": "2026-11-22T12:00:00"}, "timezone"),
                           ({"title": ""}, "title"), ({"title": "t" * 121}, "title"), ({"key": "k" * 129}, "key"),
                           ({"summary": "s" * 1201, "summary_status": "ok"}, "summary"), ({"facts": None}, "facts")):
        refused(Episode, episode(**over), fragment)
    Episode.model_validate(episode(summary="why", summary_status="ok"))


def test_a_pin_names_a_project_a_ref_of_at_most_512_and_a_note_of_at_most_400():
    PinMemory.model_validate({"project": "demo", "ref": "r" * 512, "note": "n" * 400})
    for over in ({"ref": "r" * 513}, {"note": "n" * 401}, {"project": "Demo"}, {"extra": 1}):
        with pytest.raises(ValidationError):
            PinMemory.model_validate({"project": "demo", "ref": "r", **over})


def test_the_route_table_is_the_trds_nine_rows_as_data():
    assert list(ROUTE_TABLE) == list(get_args(router.QuestionKind)) and len(ROUTE_TABLE) == 9
    assert {k: (r.primary, r.then) for k, r in ROUTE_TABLE.items()} == {
        "empirical": ("compute", ()), "method": ("noetrix", ("model",)), "procedure": ("noetrix", ("light_web",)),
        "definition": ("noetrix", ("model",)), "current_fact": ("light_web", ("argus",)), "literature": ("argus", ("noetrix",)),
        "owner_context": ("ask_owner", ("memory",)), "derivation": ("compute", ("noetrix",)),
        "tooling": ("light_web", ("noetrix",))}
    assert ROUTE_TABLE["empirical"].never == ("model", "noetrix", "light_web", "argus")
    assert ROUTE_TABLE["current_fact"].then_when == "decision_critical" and ROUTE_TABLE["current_fact"].never == ("model",)
    assert all("model" in ROUTE_TABLE[k].never for k in ("current_fact", "owner_context", "derivation", "empirical"))
    assert router.ARGUS_FALLBACK == ("light_web", "noetrix", "model")


def test_a_sub_question_is_bounded_and_its_evidence_output_name_is_a_valid_name():
    SubQuestion.model_validate({"id": "a" * 40, "text": "abc"})
    for over in ({"id": "a" * 41}, {"id": "A"}, {"text": "ab"}, {"text": "x" * 401}, {"scope_words": "s" * 121},
                 {"kind": "opinion"}):
        with pytest.raises(ValidationError):
            SubQuestion.model_validate({"id": "q1", "text": "abc", **over})


def test_a_route_decision_refuses_a_negative_attempt_index_and_an_unknown_classifier():
    for over in ({"attempt_index": -1}, {"classified_by": "guess"}, {"route": "oracle"}, {"reason": "r" * 201}):
        with pytest.raises(ValidationError):
            RouteDecision.model_validate(decision(**over))


def test_resolve_conflict_names_a_run_a_bundle_hash_a_conflict_and_an_item():
    good = {"run_id": RUN, "bundle_sha256": SHA, "conflict_id": "c1", "winner": "nx001"}
    ResolveConflict.model_validate(good)
    for over in ({"run_id": "r"}, {"bundle_sha256": "x"}, {"conflict_id": ""}, {"winner": "zz001"}):
        with pytest.raises(ValidationError):
            ResolveConflict.model_validate({**good, **over})


# --- 5. knowledge.setup ---------------------------------------------------------------------------------------------

MODULES = (noetrix, data_tools, argus_client, evidence, router, librarian)
M6_TOOLS = {"noetrix.search", "noetrix.evidence_pack", "noetrix.chunk", "web.search", "web.fetch", "argus.research",
            "evidence.write", "evidence.lookup", "knowledge.ask", "memory.search"}


@dataclasses.dataclass(frozen=True)
class FakeDeps:
    ground: object = None
    other: int = 1


class Spy:
    """Stands in for every module's `register`, and registers a fake tool per name of the module's TOOLS."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, object, object]] = []
        self.commands: list[tuple[str, object]] = []
        self.registered: dict[str, object] = {}
        for module in MODULES:
            monkeypatch.setattr(module, "register", self._register(module))
        monkeypatch.setattr(commands, "register", lambda *, pool: self.commands.append(("commands", pool)))
        monkeypatch.setattr(librarian, "register_commands", lambda *, pool: self.commands.append(("librarian", pool)))
        monkeypatch.setattr(tool_registry, "implementation", lambda name: self.registered.get(name))

    def _register(self, module):
        def register(*, gate, pool):
            self.calls.append((module.__name__, gate, pool))
            for name in module.TOOLS:
                self.registered.setdefault(name, object())
        return register


def test_every_m6_tool_is_named_by_one_module_and_the_names_are_declared_tools():
    names = [name for module in MODULES for name in module.TOOLS]
    assert sorted(names) == sorted(M6_TOOLS)
    assert all(tool_registry.declaration(name) is not None for name in names)


def test_setup_registers_every_module_once_and_returns_the_deps_with_the_gates_ground(monkeypatch):
    spy = Spy(monkeypatch)
    pool = object()
    out = knowledge.setup(FakeDeps(), pool=pool)
    assert [name for name, _, _ in spy.calls] == [m.__name__ for m in MODULES]
    gates = {id(gate) for _, gate, _ in spy.calls}
    assert len(gates) == 1 and all(p is pool for _, _, p in spy.calls)
    assert isinstance(out, FakeDeps) and out.other == 1 and out.ground.__self__ is spy.calls[0][1]
    assert spy.commands == [("commands", pool), ("librarian", pool)]


def test_setup_registers_a_tool_only_when_it_is_missing_so_a_second_call_doubles_nothing(monkeypatch):
    spy = Spy(monkeypatch)
    knowledge.setup(FakeDeps(), pool=object())
    spy.calls.clear()
    knowledge.setup(FakeDeps(), pool=object())
    assert spy.calls == [] and set(spy.registered) == M6_TOOLS


def test_setup_skips_a_module_whose_tools_are_all_registered_and_calls_one_with_a_tool_missing(monkeypatch):
    spy = Spy(monkeypatch)
    spy.registered.update({"noetrix.search": 1, "noetrix.evidence_pack": 1, "noetrix.chunk": 1, "memory.search": 1})
    knowledge.setup(FakeDeps(), pool=None)
    assert [name for name, _, _ in spy.calls] == [m.__name__ for m in MODULES if m not in (noetrix, librarian)]


def test_a_replay_has_no_pool_so_it_registers_no_command_handler_and_a_thunk_that_needs_one_raises_setup_error(monkeypatch):
    spy = Spy(monkeypatch)
    out = knowledge.setup(FakeDeps(), pool=None)
    assert spy.commands == [] and all(pool is None for _, _, pool in spy.calls) and out.ground is not None
    with pytest.raises(knowledge.SetupError, match="pool=None"):
        knowledge.require_pool(None)
    pool = object()
    assert knowledge.require_pool(pool) is pool
    assert issubclass(knowledge.SetupError, RuntimeError)


def test_the_stub_modules_register_no_tool_so_setup_changes_no_registry_entry(monkeypatch):
    monkeypatch.setattr(tool_registry, "_IMPLS", dict(tool_registry._IMPLS))     # M6-3 registers the noetrix tools: private table
    stubs = M6_TOOLS - set(noetrix.TOOLS) - set(data_tools.TOOLS)                   # M6-3 and M6-4 are built
    before = {n: tool_registry.implementation(n) for n in stubs}
    knowledge.setup(FakeDeps(), pool=None)
    assert {n: tool_registry.implementation(n) for n in stubs} == before


def test_the_stubs_raise_a_typed_not_implemented_error_naming_their_package():
    calls = [(router.data_guard, ("x",), {"input_names": (), "column_names": ()}),
             (router.next_routes, ("method", ()), {"decision_critical": False}),
             (credibility.credibility, ({}, "method"), {}), (evidence.quote_verified, ("q", None), {}),
             (evidence.resolve, (None, ()), {}), (evidence.QuoteIndex, ("t",), {})]
    for fn, args, kwargs in calls:
        with pytest.raises(knowledge.NotBuilt) as error:
            fn(*args, **kwargs)
        assert isinstance(error.value, NotImplementedError) and error.value.package.startswith("M6-")
    import asyncio
    for coro in (librarian.sweep_loop(None),                                          # _extract: M6-4 built it
                 researcher.Researcher().run(ctx=None, calls=None)):
        with pytest.raises(NotImplementedError):
            asyncio.run(coro)


def test_the_gates_ground_runs_the_engines_grounding_unchanged(monkeypatch):
    import asyncio

    from ds_agents.engines import grounding

    seen = {}

    def fake(messages, spec, *, data_policy, query):
        seen.update(spec=spec, data_policy=data_policy, query=query)
        return [{"role": "system", "content": "block"}, *messages], {"status": "ok", "labels": ["x"], "n": 2}

    monkeypatch.setattr(grounding, "ground", fake)
    spec = SimpleNamespace(provider="noetrix")
    out = asyncio.run(noetrix.NoetrixGate().ground(spec=spec, query="goal", data_policy="cloud_ok"))
    assert out == {"status": "ok", "text": "block", "info": {"status": "ok", "n": 2}}
    assert seen == {"spec": spec, "data_policy": "cloud_ok", "query": "goal"}


# --- 6. the engines edits (§5.5, §10.2) -----------------------------------------------------------------------------


def provider(**over) -> ProviderSpec:
    return ProviderSpec(name="nx", kind="noetrix", base_url="http://noetrix.invalid", models_endpoint=False,
                        known_models=["default"], **over)


def test_retrieval_locality_defaults_to_none_and_the_schema_takes_local_or_cloud_only():
    assert provider().retrieval_locality is None
    assert provider(retrieval_locality="local").retrieval_locality == "local"
    with pytest.raises(ValidationError):
        provider(retrieval_locality="lan")


def test_a_null_retrieval_locality_leaves_every_local_only_decision_as_it_was():
    for purpose in ("generation", "retrieval"):
        with pytest.raises(NoetrixError, match="local_only"):
            NoetrixClient.from_provider(provider(), data_policy="local_only", purpose=purpose)
    with pytest.raises(NoetrixError, match="local_only"):                       # the default purpose is today's
        NoetrixClient.from_provider(provider(), data_policy="local_only")
    NoetrixClient.from_provider(provider(locality="local"), data_policy="local_only")
    NoetrixClient.from_provider(provider(locality="local"), data_policy="local_only", purpose="retrieval")


def test_a_local_retrieval_locality_passes_for_retrieval_only_and_never_for_generation():
    local = provider(retrieval_locality="local")
    assert NoetrixClient.from_provider(local, data_policy="local_only", purpose="retrieval").base_url == "http://noetrix.invalid"
    with pytest.raises(NoetrixError, match="local_only"):
        NoetrixClient.from_provider(local, data_policy="local_only")
    with pytest.raises(NoetrixError, match="local_only"):
        NoetrixClient.from_provider(local, data_policy="local_only", purpose="generation")


def test_a_cloud_retrieval_locality_refuses_even_a_local_provider_for_retrieval():
    cloud = provider(locality="local", retrieval_locality="cloud")
    with pytest.raises(NoetrixError, match="local_only"):
        NoetrixClient.from_provider(cloud, data_policy="local_only", purpose="retrieval")
    NoetrixClient.from_provider(cloud, data_policy="local_only", purpose="generation")


def test_redacted_still_refuses_a_provider_that_trains_on_prompts_for_either_purpose():
    for purpose in ("generation", "retrieval"):
        with pytest.raises(NoetrixError, match="redacted"):
            NoetrixClient.from_provider(provider(trains_on_prompts=True), data_policy="redacted", purpose=purpose)


def test_from_provider_takes_a_per_call_timeout_and_null_keeps_the_providers():
    assert NoetrixClient.from_provider(provider(timeout_s=33), data_policy="cloud_ok")._timeout_s == 33
    assert NoetrixClient.from_provider(provider(timeout_s=33), data_policy="cloud_ok", timeout_s=15)._timeout_s == 15
    assert NoetrixClient.from_provider(provider(), data_policy="cloud_ok", purpose="retrieval", timeout_s=5)._timeout_s == 5


@pytest.mark.parametrize("chunk_id", ["", ".", ".."])
def test_a_dot_segment_chunk_id_is_refused_before_any_request(chunk_id):
    def handler(request: httpx.Request) -> httpx.Response:                      # pragma: no cover - must not be reached
        raise AssertionError("a request was sent")

    with pytest.raises(NoetrixError, match="bad chunk id"):
        NoetrixClient("http://noetrix.invalid", transport=httpx.MockTransport(handler)).chunk(chunk_id)


@pytest.mark.parametrize("chunk_id, raw_path", [("../stats", "/chunks/..%2Fstats"), ("a/b", "/chunks/a%2Fb"),
                                                ("c1:2", "/chunks/c1%3A2"), ("plain-id_1.x", "/chunks/plain-id_1.x"),
                                                ("%2e%2e", "/chunks/%252e%252e"), ("a?b#c", "/chunks/a%3Fb%23c")])
def test_a_chunk_id_is_quoted_into_one_path_segment(chunk_id, raw_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={"id": chunk_id, "text": "t"})

    NoetrixClient("http://noetrix.invalid", transport=httpx.MockTransport(handler)).chunk(chunk_id)
    assert seen == [raw_path]


# --- 7. the knowledge.navigator pack --------------------------------------------------------------------------------


def test_the_knowledge_navigator_pack_loads_with_no_issue_and_ships_its_two_tables():
    try:
        pack = load_pack(ROOT / "skills" / "knowledge.navigator", root=ROOT)
    except ContentError as error:                                                # pragma: no cover - the failure message
        pytest.fail("; ".join(f"{i.code} {i.path}: {i.message}" for i in error.issues))
    assert pack.spec.name == "knowledge.navigator" and pack.tables == ("rules_routing.csv", "web_authority.csv")
    assert pack.rubrics and pack.checks == ()


@pytest.mark.parametrize("table, expect", [("rules_routing", {"kind": "method"}),
                                           ("web_authority", {"authority": "forum", "base": "0.35"})])
def test_each_table_stub_is_a_header_and_its_default_row(table, expect):
    from ds_agents.plan.tables import evaluate_table, load_table

    path = ROOT / "skills" / "knowledge.navigator" / "tables" / f"{table}.csv"
    loaded = load_table(path, root=ROOT, pack="knowledge.navigator")
    assert len(loaded.rows) == 1 and loaded.rows[0]["rule_id"] == "default"
    record = evaluate_table(loaded, {})
    assert record["rule_id"] == "default" and all(record["selected"][k] == v for k, v in expect.items())


def test_the_golden_instances_are_untouched_copies():                                 # a guard on the fixtures themselves
    before = copy.deepcopy(GOLDEN_INSTANCES["evidence_bundle"][1])
    EvidenceBundle.model_validate(GOLDEN_INSTANCES["evidence_bundle"][1])
    assert GOLDEN_INSTANCES["evidence_bundle"][1] == before
