"""Engines configuration schema — models and validators, no behaviour.

Ported from ARGUS ``engines/schema.py`` (v4 spec §2.2). Changes for DS Agents:

- ``ProviderSpec.kind`` selects the driver: ``openai_compatible`` (FreeLLMAPI,
  OpenRouter, Groq, Gemini's compat layer, OpenAI, Ollama, LM Studio, …),
  ``anthropic`` (the official ``anthropic`` SDK, native Messages API) and
  ``noetrix`` (grounded, cited generation through the Noetrix query API).
- ``ProviderSpec.api_key_optional``: a provider whose key may be blank
  (Noetrix's ``RAG_API_TOKEN``).
- ``EngineSpec.effort``: Claude's ``output_config.effort`` (ignored by other kinds).
- ``RoleBinding.grounding``: optional Noetrix retrieval injected before the call.
- ``PricingConfig.models``: dated per-model token prices for the cost ledger.
- The media transcriber block is not ported.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field, model_validator

from .roles import DEGRADABLE_ROLES, MUST_RAISE_ROLES, ROLES, SKIPPABLE_ROLES, Tier

ProviderKind = Literal["openai_compatible", "anthropic", "noetrix"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
Locality = Literal["local", "cloud"]
DataPolicy = Literal["cloud_ok", "redacted", "local_only"]


def _check_policy(role: str, on_exhausted: str) -> None:
    """Unknown role → ValueError; ``on_exhausted`` must fit the role's class."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    if on_exhausted not in ("raise", "skip_item", "degrade"):
        raise ValueError(f"role {role}: unknown on_exhausted {on_exhausted!r}")
    if role in MUST_RAISE_ROLES and on_exhausted != "raise":
        raise ValueError(f"role {role}: on_exhausted must be 'raise' (got {on_exhausted!r})")
    if on_exhausted == "skip_item" and role not in SKIPPABLE_ROLES:
        raise ValueError(f"role {role}: on_exhausted 'skip_item' is only allowed for skippable roles")
    if on_exhausted == "degrade" and role not in DEGRADABLE_ROLES:
        raise ValueError(f"role {role}: on_exhausted 'degrade' is only allowed for degradable roles")


class ProviderSpec(BaseModel):
    name: str
    kind: ProviderKind = "openai_compatible"
    locality: Locality = "cloud"                                     # where prompts end up: "local" only for models on this machine/LAN
    retrieval_locality: Locality | None = None                       # where a retrieval request (not a prompt) ends up; None: `locality`
                                                                     # (M6 §10.2, fails closed); only the owner's engines file sets it
    base_url: str                                                    # may be overridden by base_url_env
    base_url_env: str | None = None
    api_key_env: str | None = None                                   # env var NAME; None for keyless local servers
    trains_on_prompts: bool = False                                  # the provider may train on prompts: refused under redacted (L-50)
    api_key_optional: bool = False                                   # a blank key is allowed (sent as no auth)
    headers: dict[str, str] = {}                                     # e.g. OpenRouter HTTP-Referer / X-Title
    extra_body: dict = {}                                            # provider-level request fields; EngineSpec.extra_body merges over it
    supports_json_mode: bool = False                                 # send response_format={"type":"json_object"} (openai_compatible only)
    supports_temperature: bool = True                                # provider default; EngineSpec may override per model
    token_param: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    models_endpoint: bool = True                                     # GET {base_url}/models works with Bearer auth
    known_models: list[str] = []                                     # static list when models_endpoint is False (only VERIFIED ids)
    model_preferences: dict[str, list[str]] = {}                     # tier -> ordered candidate ids; "auto" allowed last
    default_max_tokens: int | None = None                            # used when neither the call nor the engine sets one
    rpm_limit: int | None = None                                     # client-side request bucket; None = unlimited
    timeout_s: float = 60.0
    timeout_retry_max: int = 1                                       # a timed-out request is retried at most once
    retry_after_cap_s: float = 30.0                                  # Retry-After is honoured up to this bound
    quota_wait_s: float = 0.0                                        # after the quick tries, a 429 keeps waiting up to this total
    min_max_tokens: int | None = None                                # floor under every requested max_tokens (reasoning headroom)
    notes: str = ""                                                  # caveats shown in /engines and the console
    native_tools: bool = False                                       # turn roles travel as native tool use (anthropic only, ADR-0014)

    @model_validator(mode="after")
    def _preference_keys_are_tiers(self) -> ProviderSpec:
        bad = sorted(set(self.model_preferences) - set(get_args(Tier)))
        if bad:
            raise ValueError(f"provider {self.name}: model_preferences keys must be tiers "
                             f"{get_args(Tier)}, got {bad}")
        return self

    @model_validator(mode="after")
    def _kind_constraints(self) -> ProviderSpec:
        if self.kind != "openai_compatible" and self.supports_json_mode:
            raise ValueError(f"provider {self.name}: supports_json_mode is an openai_compatible feature")
        if self.native_tools and self.kind != "anthropic":
            raise ValueError(f"provider {self.name}: native_tools is an anthropic feature (ADR-0014)")
        if self.kind == "noetrix" and self.models_endpoint:
            raise ValueError(f"provider {self.name}: a noetrix provider lists its aliases in known_models "
                             f"(models_endpoint must be false)")
        return self


class EngineSpec(BaseModel):
    provider: str
    model: str | None = None                                         # concrete id, or None → see model_from_preferences
    model_from_preferences: str | None = None                        # tier name resolved against provider.model_preferences + live list
    temperature: float | None = None                                 # never sent to anthropic (rejected from API 2026-10-21)
    max_tokens: int | None = None
    effort: Effort | None = None                                     # anthropic: output_config.effort; ignored elsewhere
    json_mode: bool | None = None                                    # None → role default (JSON_ROLES and provider.supports_json_mode)
    extra_body: dict = {}                                            # per-model request fields, merged over the provider's
    supports_temperature: bool | None = None                         # None → provider value

    @model_validator(mode="after")
    def _one_model_source(self) -> EngineSpec:
        if self.model is not None and self.model_from_preferences is not None:
            raise ValueError(f"provider {self.provider}: set model or model_from_preferences, not both "
                             f"(got {self.model!r} and {self.model_from_preferences!r})")
        return self


class GroundingSpec(BaseModel):
    """Optional retrieval before a call: Noetrix ``/search`` (or
    ``/evidence_pack`` with sub-questions) runs on the call's query and the
    evidence is added to the system prompt as numbered excerpts. ``required``
    makes a Noetrix failure fail the call; otherwise the call runs ungrounded
    and the record says so (``extra["grounding"]["status"] == "unavailable"``)."""
    provider: str = "noetrix"                                        # a provider of kind "noetrix" (base URL + token)
    mode: Literal["search", "evidence_pack"] = "search"
    preset: str | None = None                                        # Noetrix preset: code | concept | synthesis | None
    top_k: int = Field(default=6, ge=1, le=50)
    include_text: int = Field(default=700, ge=0, le=6000)
    max_sources: int | None = Field(default=6, ge=1, le=50)
    min_score: float | None = None                                   # drop evidence below this rerank score
    required: bool = False


class RoleBinding(BaseModel):
    primary: EngineSpec
    fallbacks: list[EngineSpec] = []                                 # explicit, ordered; empty = none
    on_exhausted: Literal["raise", "skip_item", "degrade"] = "raise"
    retry_on_truncation: bool = True                                 # finish_reason=="length" on a JSON role → one retry with 2× max_tokens (cap)
    grounding: GroundingSpec | None = None


def _check_roles(roles: dict[str, RoleBinding]) -> None:
    for role, binding in roles.items():
        _check_policy(role, binding.on_exhausted)


class Profile(BaseModel):
    name: str
    description: str = ""
    tiers: dict[Tier, EngineSpec]                                    # the validator requires every tier
    roles: dict[str, RoleBinding] = {}                               # overrides by role id

    @model_validator(mode="after")
    def _all_tiers(self) -> Profile:
        missing = [t for t in get_args(Tier) if t not in self.tiers]
        if missing:
            raise ValueError(f"profile {self.name}: tiers must hold exactly {get_args(Tier)} (missing {missing})")
        return self

    @model_validator(mode="after")
    def _roles_valid(self) -> Profile:
        _check_roles(self.roles)
        return self


class ProfileOverrides(BaseModel):                                   # persisted per profile (library key engines.overrides)
    tiers: dict[Tier, EngineSpec] = {}
    roles: dict[str, RoleBinding] = {}

    @model_validator(mode="after")
    def _roles_valid(self) -> ProfileOverrides:
        _check_roles(self.roles)
        return self


def _engine_specs(label: str, tiers: dict, roles: dict[str, RoleBinding]) -> Iterator[tuple[str, EngineSpec]]:
    for tier, spec in tiers.items():
        yield f"{label} tier {tier}", spec
    for role, binding in roles.items():
        for spec in (binding.primary, *binding.fallbacks):
            yield f"{label} role {role}", spec


def _groundings(label: str, roles: dict[str, RoleBinding]) -> Iterator[tuple[str, GroundingSpec]]:
    for role, binding in roles.items():
        if binding.grounding is not None:
            yield f"{label} role {role}", binding.grounding


class ModelPrice(BaseModel):
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float | None = None                         # None → input price × 0.1
    cache_write_per_mtok: float | None = None                        # None → input price × 1.25
    prices_as_of: str
    notes: str = ""


class PricingConfig(BaseModel):                                      # dated data, lives in the engines file
    models: dict[str, ModelPrice] = {}                               # key: "<provider>/<model>" or "<model>"


class EnginesConfig(BaseModel):
    version: int = 1
    providers: dict[str, ProviderSpec]
    profiles: dict[str, Profile]
    active_profile: str
    overrides: dict[str, ProfileOverrides] = {}                      # merged from library setting `engines.overrides` at load
    pricing: PricingConfig = PricingConfig()

    @model_validator(mode="after")
    def _references_resolve(self) -> EnginesConfig:
        if self.active_profile not in self.profiles:
            raise ValueError(f"active_profile {self.active_profile!r} is not a defined profile")
        unknown = sorted(set(self.overrides) - set(self.profiles))
        if unknown:
            raise ValueError(f"overrides for unknown profile(s) {unknown}")
        specs = [s for name, p in self.profiles.items() for s in _engine_specs(f"profile {name}", p.tiers, p.roles)]
        specs += [s for name, o in self.overrides.items() for s in _engine_specs(f"overrides {name}", o.tiers, o.roles)]
        for where, spec in specs:
            if spec.provider not in self.providers:
                raise ValueError(f"{where}: unknown provider {spec.provider!r}")
        grounds = [g for name, p in self.profiles.items() for g in _groundings(f"profile {name}", p.roles)]
        grounds += [g for name, o in self.overrides.items() for g in _groundings(f"overrides {name}", o.roles)]
        for where, g in grounds:
            prov = self.providers.get(g.provider)
            if prov is None or prov.kind != "noetrix":
                raise ValueError(f"{where}: grounding provider {g.provider!r} must be a provider of kind 'noetrix'")
        return self


class ResolvedBinding(BaseModel):                                    # concrete, after model resolution
    role: str
    tier: str
    primary: EngineSpec
    fallbacks: list[EngineSpec]
    on_exhausted: str
    retry_on_truncation: bool
    grounding: GroundingSpec | None = None
    carriage: Literal["json", "native"] = "json"                     # how a step turn travels (ADR-0014); default is dropped from pins

    @model_validator(mode="after")
    def _role_and_policy(self) -> ResolvedBinding:
        _check_policy(self.role, self.on_exhausted)
        return self


class EnginesSnapshot(BaseModel):                                    # stored in the run's checkpointed config → resumes reproduce
    profile: str
    resolved_at: str                                                 # ISO
    roles: dict[str, ResolvedBinding]
    warnings: list[str] = []                                         # dropped/unresolved fallbacks etc.

    @model_validator(mode="after")
    def _keys_are_binding_roles(self) -> EnginesSnapshot:
        for key, binding in self.roles.items():
            if key != binding.role:
                raise ValueError(f"snapshot key {key!r} holds the binding for role {binding.role!r}")
        return self


def as_dict(model: BaseModel) -> dict[str, Any]:
    """JSON-safe dump (for the event log / metadata)."""
    return model.model_dump(mode="json")
