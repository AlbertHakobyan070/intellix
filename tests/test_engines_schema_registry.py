import json

import pytest
from pydantic import ValidationError

from ds_agents.engines import registry, roles
from ds_agents.engines.registry import EngineConfigError
from ds_agents.engines.schema import EnginesConfig, ProviderSpec, RoleBinding

from .conftest import SHIPPED, TEST_CONFIG


def test_role_tables_are_consistent():
    assert set(roles.ROLE_TIERS) == set(roles.ROLES)
    assert roles.JSON_ROLES <= set(roles.ROLES)
    assert set(roles.DEGRADABLE_ROLES) <= set(roles.ROLES)
    assert roles.SKIPPABLE_ROLES <= set(roles.ROLES)
    assert roles.MUST_RAISE_ROLES <= set(roles.ROLES)


@pytest.mark.parametrize("role, policy, ok", [
    ("plan.draft", "degrade", False),          # must raise
    ("review.grounding", "skip_item", True),   # skippable
    ("intake.classify", "skip_item", False),   # degradable, not skippable
    ("intake.classify", "degrade", True),
    ("no.such.role", "raise", False),
])
def test_policy_validation(role, policy, ok):
    spec = {"primary": {"provider": "p1", "model": "m1"}, "on_exhausted": policy}
    data = json.loads(json.dumps(TEST_CONFIG))
    data["profiles"]["test"]["roles"] = {role: spec}
    if ok:
        EnginesConfig.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            EnginesConfig.model_validate(data)


def test_grounding_must_name_a_noetrix_provider():
    data = json.loads(json.dumps(TEST_CONFIG))
    data["profiles"]["test"]["roles"]["knowledge.synthesize"]["grounding"]["provider"] = "p1"
    with pytest.raises(ValidationError, match="kind 'noetrix'"):
        EnginesConfig.model_validate(data)


def test_noetrix_provider_has_no_models_endpoint():
    with pytest.raises(ValidationError, match="models_endpoint"):
        ProviderSpec(name="nx", kind="noetrix", base_url="http://x")


def test_profile_needs_every_tier():
    data = json.loads(json.dumps(TEST_CONFIG))
    del data["profiles"]["test"]["tiers"]["frontier"]
    with pytest.raises(ValidationError, match="frontier"):
        EnginesConfig.model_validate(data)


def test_the_shipped_engines_file_validates_without_network():
    cfg = registry.load_config_sync([SHIPPED])
    registry.validate_schema(cfg)
    assert cfg.active_profile == "haiku+noetrix"
    assert {p.kind for p in cfg.providers.values()} == {"openai_compatible", "anthropic", "noetrix"}
    for name in ("free-proxy", "claude-max", "claude-fable", "hybrid", "hybrid+noetrix", "haiku+noetrix", "local-ollama"):
        assert name in cfg.profiles


def test_static_problems_name_missing_keys(monkeypatch):
    cfg = registry.load_config_sync([SHIPPED])
    problems = registry.static_problems(cfg)
    assert any("ANTHROPIC_API_KEY is not set" in p for p in problems)
    assert any("GEMINI_API_KEY is not set" in p for p in problems)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert registry.static_problems(cfg) == []


async def test_claude_max_resolves_offline_with_a_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "x")
    monkeypatch.setattr(registry, "_get_json", lambda url, headers: {"data": [{"id": "auto"}]})
    cfg = registry.load_config_sync([SHIPPED])
    snap = await registry.resolve_snapshot(cfg, "claude-max")
    assert snap.roles["plan.draft"].primary.model == "claude-opus-5-5"
    assert snap.roles["plan.draft"].primary.effort == "high"
    assert snap.roles["util.title"].primary.model == "claude-haiku-5-5"
    assert snap.roles["intake.classify"].fallbacks[0].model == "auto"     # resolved from the live list
    # class default policies apply without per-profile declarations
    assert snap.roles["util.title"].on_exhausted == "degrade"
    assert snap.roles["review.grounding"].on_exhausted == "skip_item"
    assert snap.roles["code.write"].on_exhausted == "raise"


async def test_a_keyless_primary_names_role_and_provider():
    cfg = registry.load_config_sync([SHIPPED])
    with pytest.raises(EngineConfigError, match=r"role .*: provider anthropic: ANTHROPIC_API_KEY is not set"):
        await registry.resolve_snapshot(cfg, "claude-max")


async def test_a_keyless_fallback_is_dropped_with_a_warning(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    cfg = registry.load_config_sync([SHIPPED])
    snap = await registry.resolve_snapshot(cfg, "claude-max")
    assert snap.roles["intake.classify"].fallbacks == []
    assert any("intake.classify: fallback 1 (freellmapi) dropped" in w for w in snap.warnings)


async def test_optional_noetrix_token_is_not_required(snapshot):
    assert snapshot.roles["knowledge.synthesize"].grounding.provider == "nx"


def test_policy_only_declaration_follows_the_tier(test_config):
    data = json.loads(json.dumps(TEST_CONFIG))
    data["profiles"]["test"]["roles"]["intake.classify"] = {"primary": {"provider": "p1", "model": "m1"},
                                                            "on_exhausted": "degrade"}
    data["overrides"] = {"test": {"tiers": {"cheap": {"provider": "p2", "model": "m2"}}}}
    cfg = EnginesConfig.model_validate(data)
    tier, b = registry.bindings(cfg, "test")["intake.classify"]
    assert tier == "cheap" and b.primary.provider == "p2" and b.on_exhausted == "degrade"


def test_local_file_merges_and_replaces_engine_specs(tmp_path, test_config):
    base = tmp_path / "engines.json"
    local = tmp_path / "engines.local.json"
    local.write_text(json.dumps({"profiles": {"test": {"tiers": {"judge": {"provider": "p1", "model": "m1b"}}}}}))
    cfg = registry.load_config_sync([base, local])
    assert cfg.profiles["test"].tiers["judge"].model == "m1b"
    assert cfg.profiles["test"].tiers["cheap"].model == "m1"


def test_bad_files_raise_engine_config_errors(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(EngineConfigError, match="invalid JSON"):
        registry.load_config_sync([bad])
    with pytest.raises(EngineConfigError, match="not found"):
        registry.load_config_sync([tmp_path / "nope.json"])


def test_a_listing_error_never_leaks_the_key(monkeypatch):
    prov = ProviderSpec(name="leaky", base_url="http://leaky.invalid/v1", api_key_env="LEAKY_KEY")
    monkeypatch.setenv("LEAKY_KEY", "sk-secret-123")

    def boom(url, headers):
        raise ValueError(f"bad answer for {headers['Authorization']}")
    monkeypatch.setattr(registry, "_get_json", boom)
    with pytest.raises(EngineConfigError) as e:
        registry._models_for(prov)
    assert "sk-secret-123" not in str(e.value) and e.value.__cause__ is None


@pytest.mark.parametrize("model, fam", [("claude-opus-5-5", "anthropic"), ("google/gemini-3-pro", "google"),
                                        ("gpt-oss-120b", "openai"), ("qwen3-32b", "qwen"), ("auto", "auto")])
def test_family(model, fam):
    assert registry.family(model) == fam


def test_summarize_calls_counts_usd_and_family_overlap():
    calls = [
        {"role": "report.section", "ok": True, "served_model": "claude-sonnet-5-5", "requested_model": "claude-sonnet-5-5",
         "usd": 0.01, "latency_ms": 100},
        {"role": "review.critique", "ok": False, "served_model": "", "requested_model": "m", "latency_ms": 5},
        {"role": "review.critique", "ok": True, "served_model": "claude-opus-5-5", "requested_model": "claude-opus-5-5",
         "fallback_rank": 1, "usd": 0.02, "latency_ms": 200},
    ]
    s = registry.summarize_calls(calls, ["role util.title: every engine failed after 2 attempts (last: x)",
                                         "degrade: util.title → timestamp_title"])
    assert s["usd"] == pytest.approx(0.03)
    assert s["by_role"]["review.critique"]["fallbacks"] == 1
    assert s["by_role"]["util.title"]["exhausted"] == 1 and s["by_role"]["util.title"]["degraded"] == 1
    assert s["judge_writer_same_family"] is True and s["warnings"]


def test_default_policy_classes():
    assert registry.default_policy("util.title") == "degrade"
    assert registry.default_policy("report.section") == "skip_item"
    assert registry.default_policy("plan.draft") == "raise"
    assert RoleBinding(primary={"provider": "p1"}).on_exhausted == "raise"


def test_final_catalogue_matches_consensus():
    assert len(roles.ROLES) == 24
    for role in ("knowledge.digest", "design.schema", "util.digest_output", "memory.episode", "eval.judge"):
        assert role in roles.ROLES
    assert roles.DEGRADABLE_ROLES["method.select"] == "owner_choice_gate"
    assert roles.ALL_SKIPPED_RAISES == {"report.section", "knowledge.digest"}
    assert "design.schema" in roles.MUST_RAISE_ROLES and "design.schema" in roles.JSON_ROLES
    assert registry.default_policy("method.select") == "degrade"
    assert "eval.judge" in registry.JUDGE_ROLES and "design.schema" in registry.WRITER_ROLES


# --- M3-4c (L-50, M3b-D16): redacted refuses a provider that trains on prompts ---------------------------------

def test_trains_on_prompts_is_an_optional_flag_off_by_default():
    assert ProviderSpec(name="x", base_url="http://x").trains_on_prompts is False
    assert ProviderSpec(name="x", base_url="http://x", trains_on_prompts=True).trains_on_prompts is True


def test_the_shipped_file_flags_the_free_tier_providers():
    cfg = registry.load_config_sync([SHIPPED])
    assert {n for n, p in cfg.providers.items() if p.trains_on_prompts} == {"freellmapi", "openrouter"}
    assert not cfg.providers["anthropic"].trains_on_prompts and not cfg.providers["ollama"].trains_on_prompts
    # 2026-11-10: the owner confirmed GEMINI_API_KEY's Cloud project is linked to an active billing account (paid tier)
    assert not cfg.providers["gemini"].trains_on_prompts


def test_the_shipped_file_still_loads_with_the_engines_schema_at_head():
    """The running orchestrator mounts the file with the old parser: the new key must be one it ignores (no extra=forbid)."""
    assert ProviderSpec.model_config.get("extra") != "forbid"
    old = {k: v for k, v in json.loads(SHIPPED.read_text(encoding="utf-8"))["providers"]["freellmapi"].items()
           if k != "trains_on_prompts"}
    assert ProviderSpec.model_validate(old).trains_on_prompts is False


class _Rec:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(self, engine, provider, messages, *, temperature, max_tokens, json_mode):
        from ds_agents.engines.drivers.base import DriverResponse, usage
        self.calls.append(provider.name)
        return DriverResponse(text="ok", served_model=engine.model, routed_via="", finish_reason="stop", usage=usage(1, 1),
                              headers={}, raw=None)


MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


@pytest.mark.parametrize(("policy", "strict"), [("redacted", False), ("cloud_ok", True)])
async def test_a_training_provider_is_refused_as_a_recorded_attempt(snapshot, test_config, monkeypatch, policy, strict):
    from ds_agents import llm
    rec = _Rec()
    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", rec)
    for name in ("p1", "p2"):                                        # chat.answer falls back from p1 to p2
        test_config.providers[name] = test_config.providers[name].model_copy(update={"trains_on_prompts": True})
    seen = []
    with pytest.raises(llm.EngineError) as e:
        llm.complete("chat.answer", MSGS, engines=snapshot, data_policy=policy, strict=strict, observer=seen.append)
    assert rec.calls == []                                           # no request left
    cause = "strict" if strict else policy
    assert seen and all(not r.ok and f"refused by data policy {cause}" in r.error and "trains on prompts" in r.error
                        for r in seen)
    assert e.value.attempts == seen
    assert llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok").text == "ok"   # the policy refuses


async def test_acomplete_passes_strict_and_a_non_training_provider_is_served_under_strict(snapshot, monkeypatch):
    from ds_agents import llm
    rec = _Rec()
    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", rec)
    assert (await llm.acomplete("chat.answer", MSGS, engines=snapshot, data_policy="cloud_ok", strict=True)).text == "ok"


def test_strict_refuses_grounding_through_a_training_provider(test_config):
    from ds_agents import llm
    test_config.providers["nx"] = test_config.providers["nx"].model_copy(update={"trains_on_prompts": True})
    assert "strict" in llm.grounding_refusal("nx", "cloud_ok", strict=True)
    assert llm.grounding_refusal("nx", "cloud_ok") is None


def test_strict_is_not_a_data_policy_value_yet():
    """L-50: strict is a project setting beside data_policy, not a fourth value of it (the frozen literal has three)."""
    from ds_agents import llm
    from ds_agents.engines import schema
    from ds_agents.plan import ir
    assert schema.DataPolicy.__args__ == ir.DataPolicy.__args__
    assert llm._NO_TRAINING_POLICIES == ("redacted",)
    with pytest.raises(ValueError, match="unknown data policy"):
        llm.complete("chat.answer", MSGS, engines=None, data_policy="strict")  # type: ignore[arg-type]


async def test_a_non_training_provider_is_served_under_redacted(snapshot, monkeypatch):
    from ds_agents import llm
    rec = _Rec()
    monkeypatch.setitem(llm._DRIVERS, "openai_compatible", rec)
    assert llm.complete("chat.answer", MSGS, engines=snapshot, data_policy="redacted").text == "ok"
    assert rec.calls


def test_grounding_through_a_training_provider_is_refused_under_redacted(test_config):
    from ds_agents import llm
    assert llm.grounding_refusal("nx", "redacted") is None
    test_config.providers["nx"] = test_config.providers["nx"].model_copy(update={"trains_on_prompts": True})
    assert "trains on prompts" in llm.grounding_refusal("nx", "redacted")
    assert llm.grounding_refusal("nx", "cloud_ok") is None


# --- ADR-0014: native_tools and the pinned carriage ------------------------------------------------------------------------

def test_native_tools_is_allowed_only_for_the_anthropic_kind():
    ProviderSpec(name="a", kind="anthropic", base_url="http://x", models_endpoint=False, native_tools=True)
    for kind, extra in (("openai_compatible", {}), ("noetrix", {"models_endpoint": False})):
        with pytest.raises(ValidationError, match="native_tools is an anthropic feature"):
            ProviderSpec(name="n", kind=kind, base_url="http://x", native_tools=True, **{"models_endpoint": False, **extra})
    assert ProviderSpec(name="n", base_url="http://x").native_tools is False


def test_turn_roles_are_a_subset_of_the_must_raise_roles():
    assert roles.TURN_ROLES == {"specialist.reason", "code.write", "code.repair"}
    assert roles.TURN_ROLES <= roles.MUST_RAISE_ROLES


def _native_config(native: bool, *, fallback: str | None = None) -> dict:
    data = json.loads(json.dumps(TEST_CONFIG))
    data["providers"]["cl"] = {"name": "cl", "kind": "anthropic", "base_url": "http://cl.invalid", "models_endpoint": False,
                               "known_models": ["c1"], "native_tools": native}
    fb = [{"provider": fallback, "model": "m1" if fallback == "p1" else "c1"}] if fallback else []
    data["profiles"]["test"]["roles"]["code.write"] = {"primary": {"provider": "cl", "model": "c1"}, "fallbacks": fb}
    return data


def _snap(tmp_path, data):
    path = tmp_path / "e.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return registry.resolve_snapshot(registry.load_config_sync([path]), "test")


async def test_carriage_is_native_for_a_turn_role_on_native_tools_providers_and_json_otherwise(tmp_path, monkeypatch):
    monkeypatch.setenv("P1_KEY", "k")
    snap = await _snap(tmp_path, _native_config(True))
    assert snap.roles["code.write"].carriage == "native"
    assert snap.roles["specialist.reason"].carriage == "json"      # on p1, not a native-tools provider
    assert snap.roles["chat.answer"].carriage == "json"            # not a turn role
    snap = await _snap(tmp_path, _native_config(True, fallback="cl"))
    assert snap.roles["code.write"].carriage == "native"
    snap = await _snap(tmp_path, _native_config(False))             # the kill switch
    assert snap.roles["code.write"].carriage == "json"


async def test_a_mixed_chain_on_a_turn_role_is_an_engine_config_error(tmp_path, monkeypatch):
    monkeypatch.setenv("P1_KEY", "k")
    msg = r"role code\.write: a turn role's engines must all be native-tools providers or none"
    with pytest.raises(EngineConfigError, match=msg):
        await _snap(tmp_path, _native_config(True, fallback="p1"))


async def test_a_json_bindings_engines_pin_is_unchanged_by_the_new_fields(snapshot):
    from ds_agents.plan.validator import engines_pin
    dumped = snapshot.model_dump(mode="json", exclude={"resolved_at"}, exclude_defaults=True)
    assert all("carriage" not in b for b in dumped["roles"].values())
    assert engines_pin(snapshot) == GOLDEN_JSON_PIN


async def test_a_blob_without_carriage_reads_as_json(snapshot):
    from ds_agents.engines.schema import EnginesSnapshot
    blob = snapshot.model_dump(mode="json")
    for b in blob["roles"].values():
        b.pop("carriage")
    assert all(b.carriage == "json" for b in EnginesSnapshot.model_validate(blob).roles.values())


async def test_the_shipped_anthropic_provider_has_native_tools_and_turn_roles_resolve_native(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    cfg = registry.load_config_sync([SHIPPED])
    assert cfg.providers["anthropic"].native_tools is True
    snap = await registry.resolve_snapshot(cfg, "claude-max")
    assert {r: snap.roles[r].carriage for r in roles.TURN_ROLES} == dict.fromkeys(roles.TURN_ROLES, "native")
# all-json test config; carriage is dropped as a default
GOLDEN_JSON_PIN = "c975842afde4fb812eaf41ceb1cbb51ee73c174cf23d74edfffd2aa89473c41b"
