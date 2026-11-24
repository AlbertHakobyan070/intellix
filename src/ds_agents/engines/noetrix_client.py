"""A small client for the Noetrix query API (``:8051``) — the owner's RAG
over their DS course vault (``AlbertHakobyan070/Advanced-Obsidian-RAG``).

Used three ways:
1. grounding: ``search`` / ``evidence_pack`` before any role's call
   (``RoleBinding.grounding``, see ``grounding.py``);
2. the ``noetrix`` provider kind: ``query`` = a grounded, cited answer written
   by Noetrix's own generator (``drivers/noetrix.py``);
3. the knowledge router (docs/TRD.md §Knowledge routing): ``ladder_search``
   climbs the cheapest-first escalation ladder of Noetrix's agent guide once.

Facts this client relies on (``docs/api.md`` and ``serve_api.py`` of Noetrix):
- ``POST /search`` → ``{"results": [Source…], "retrieval": {…}}``; a bad knob or
  a failed rerank is HTTP 200 with ``"error"`` and empty results; route mode
  unavailable is 409; a loading or failed service answers 503.
- ``POST /query`` → ``{"answer", "confidence", "citations", "sources",
  "retrieval", "generation", "audit"}``; ``confidence == "ERROR"`` is a failed answer
  (its sources are kept); ``LOW`` is a real answer, not an error. ``audit`` (0.33) is
  the citation audit (``flagged``, ``reasons``, …), null when none ran: a signal, never proof.
- 0.33's knobs pass through ``**knobs``: ``profile`` (fast | balanced | strict),
  ``rerank_pool`` (how many fused candidates reach the reranker; 0 = all) and, on
  ``/query``, ``audit_mode``.
- ``POST /evidence_pack`` → ``{"evidence", "coverage", "gaps", "generated_only",
  "provenance_mix", …}``; a bad request is 400; failures are 200 with ``error``.
- A Source: ``id``, ``origin_id``, ``lookup_available``, ``n``, ``label``,
  ``cited``, ``live``, ``score``, ``text``, ``provenance`` (authored | source |
  generated), ``found_via``. Generated text is never evidence.
- Auth: optional ``Authorization: Bearer $RAG_API_TOKEN``; the services check
  ``Host`` / ``Origin``, so call them by the configured host name.

Never give sandboxed (agent-written) code this client or the token: only the
harness talks to Noetrix (the management API ``:8052`` stays out of reach).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote

import httpx

from .schema import DataPolicy, ProviderSpec

DEFAULT_TIMEOUT_S = 60.0


class NoetrixError(RuntimeError):
    """``kind`` follows ``DriverError`` kinds: timeout | connection | status | body | config."""

    def __init__(self, message: str, *, kind: str = "body", code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.code = code

    @property
    def transient(self) -> bool:
        return self.kind == "connection" or (self.code is not None and (self.code == 429 or self.code >= 500))


@dataclass
class Evidence:
    id: str
    label: str
    text: str = ""
    score: float | None = None
    provenance: str | None = None
    origin_id: str = ""
    lookup_available: bool = True
    n: int | None = None
    source_file: str | None = None
    pages: list[int] | None = None
    heading: str | None = None
    found_via: list[dict] = field(default_factory=list)
    sub_questions: list[str] = field(default_factory=list)

    @classmethod
    def from_json(cls, d: dict) -> Evidence:
        return cls(id=str(d.get("id") or ""), label=str(d.get("label") or d.get("source") or d.get("id") or ""),
                   text=str(d.get("text") or ""), score=d.get("score"), provenance=d.get("provenance"),
                   origin_id=str(d.get("origin_id") or d.get("id") or ""),
                   lookup_available=bool(d.get("lookup_available", True)), n=d.get("n"),
                   source_file=d.get("source_file"), pages=d.get("pages"), heading=d.get("heading"),
                   found_via=list(d.get("found_via") or []), sub_questions=list(d.get("sub_questions") or []))

    @property
    def is_evidence(self) -> bool:
        """Generated chunks (maps, summaries, agent files) never ground a claim."""
        return self.provenance != "generated"


@dataclass
class SearchResult:
    evidence: list[Evidence]
    retrieval: dict
    rung: int = 0                       # the escalation-ladder rung that produced it (ladder_search)


@dataclass
class PackResult:
    evidence: list[Evidence]
    coverage: dict
    gaps: list[str]
    generated_only: list[str]
    provenance_mix: dict
    retrieval: Any


@dataclass
class QueryResult:
    answer: str
    confidence: str
    citations: list[dict]
    sources: list[Evidence]
    retrieval: dict
    generation: dict
    audit: dict | None = None           # 0.33's citation audit; None when no audit ran or the server predates it


class NoetrixClient:
    """Synchronous client (the engines facade is synchronous; async callers
    wrap calls in ``asyncio.to_thread``). ``transport`` is for tests."""

    def __init__(self, base_url: str, *, token: str = "", timeout_s: float = DEFAULT_TIMEOUT_S,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._timeout_s = timeout_s
        self._transport = transport

    @classmethod
    def from_provider(cls, prov: ProviderSpec, *, data_policy: DataPolicy,
                      transport: httpx.BaseTransport | None = None,
                      purpose: Literal["generation", "retrieval"] = "generation",
                      timeout_s: float | None = None) -> NoetrixClient:
        """``data_policy`` has no default (L-34): under ``local_only`` a provider that is not local is refused, under
        ``redacted`` one that ``trains_on_prompts`` is (L-50). "Local" is ``locality`` for ``purpose="generation"`` (today's
        behaviour) and ``retrieval_locality or locality`` for ``purpose="retrieval"`` (M6 §10.2). ``timeout_s`` null keeps the
        provider's."""
        locality = (prov.retrieval_locality or prov.locality) if purpose == "retrieval" else prov.locality
        if data_policy == "local_only" and locality != "local":
            raise NoetrixError(f"refused by data policy local_only: provider {prov.name} is {locality}", kind="config")
        if data_policy == "redacted" and prov.trains_on_prompts:
            raise NoetrixError(f"refused by data policy redacted: provider {prov.name} trains on prompts", kind="config")
        from . import registry  # lazy: registry imports schema, not this module
        return cls(registry.base_url(prov), token=registry.api_key(prov) if prov.api_key_env else "",
                   timeout_s=prov.timeout_s if timeout_s is None else timeout_s, transport=transport)

    # -- transport ----------------------------------------------------------------------------
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}"} if self._token and self._token != "none" else {}

    def _call(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self._timeout_s, transport=self._transport) as client:
                r = client.request(method, url, json=json, params=params, headers=self._headers())
        except httpx.TimeoutException as e:
            raise NoetrixError(f"noetrix {path}: timed out after {self._timeout_s:g} s", kind="timeout") from e
        except httpx.TransportError as e:
            raise NoetrixError(f"noetrix {path}: cannot connect to {self.base_url} ({type(e).__name__})",
                               kind="connection") from e
        if r.status_code >= 400:
            raise NoetrixError(f"noetrix {path}: HTTP {r.status_code}: {r.text[:300]}", kind="status",
                               code=r.status_code)
        try:
            return r.json()
        except ValueError as e:
            raise NoetrixError(f"noetrix {path}: the response is not JSON") from e

    def _call_obj(self, method: str, path: str, **kw: Any) -> dict:
        """`_call` for the endpoints whose body is read as an object: any other JSON is a NoetrixError, never AttributeError."""
        data = self._call(method, path, **kw)
        if not isinstance(data, dict):
            raise NoetrixError(f"noetrix {path}: the response is not a JSON object")
        return data

    @staticmethod
    def _knobs(knobs: dict) -> dict:
        return {k: v for k, v in knobs.items() if v is not None}

    # -- read calls ---------------------------------------------------------------------------
    def health(self) -> dict:
        return self._call("GET", "/health")

    def stats(self) -> dict:
        """The live corpus shape (domains, file types, counts): use it instead
        of hard-coded scope lists."""
        return self._call("GET", "/stats")

    def outline(self, **params: Any) -> dict:
        return self._call("GET", "/outline", params=self._knobs(params))

    def chunk(self, chunk_id: str) -> dict:
        """The full text behind an evidence id (``lookup_available`` ids only)."""
        if chunk_id in ("", ".", ".."):                  # dot segments survive quote() and httpx removes them
            raise NoetrixError(f"bad chunk id {chunk_id!r}", kind="config")
        return self._call("GET", f"/chunks/{quote(chunk_id, safe='')}")      # quoted: "../stats" must not leave /chunks (M6 §5.5)

    def search(self, q: str, *, preset: str | None = None, top_k: int | None = None,
               include_text: int | None = 700, max_sources: int | None = None, **knobs: Any) -> SearchResult:
        body = self._knobs({"q": q, "preset": preset, "top_k": top_k, "include_text": include_text,
                            "max_sources": max_sources, **knobs})
        data = self._call_obj("POST", "/search", json=body)
        if data.get("error"):
            raise NoetrixError(f"noetrix /search: {data['error']}")
        return SearchResult(evidence=[Evidence.from_json(d) for d in data.get("results") or []],
                            retrieval=data.get("retrieval") or {})

    def evidence_pack(self, q: str, sub_questions: list[str] | None = None, *, top_k: int | None = None,
                      include_text: int | None = None, min_score: float | None = None, **knobs: Any) -> PackResult:
        body = self._knobs({"q": q, "sub_questions": sub_questions, "top_k": top_k,
                            "include_text": include_text, "min_score": min_score, **knobs})
        data = self._call_obj("POST", "/evidence_pack", json=body)
        if data.get("error"):
            raise NoetrixError(f"noetrix /evidence_pack: {data['error']}")
        return PackResult(evidence=[Evidence.from_json(d) for d in data.get("evidence") or []],
                          coverage=data.get("coverage") or {}, gaps=list(data.get("gaps") or []),
                          generated_only=list(data.get("generated_only") or []),
                          provenance_mix=data.get("provenance_mix") or {}, retrieval=data.get("retrieval"))

    def query(self, q: str, *, provider: str | None = None, model: str | None = None,
              max_tokens: int | None = None, **knobs: Any) -> QueryResult:
        body = self._knobs({"q": q, "provider": provider, "model": model, "max_tokens": max_tokens, **knobs})
        data = self._call_obj("POST", "/query", json=body)
        return QueryResult(answer=str(data.get("answer") or ""), confidence=str(data.get("confidence") or "UNKNOWN"),
                           citations=list(data.get("citations") or []),
                           sources=[Evidence.from_json(d) for d in data.get("sources") or []],
                           retrieval=data.get("retrieval") or {}, generation=data.get("generation") or {},
                           audit=data.get("audit"))

    # -- the agent guide's escalation ladder ---------------------------------------------------
    def ladder_search(self, q: str, *, preset: str | None = None, scope_words: str = "",
                      min_score: float | None = None, include_text: int = 700, max_sources: int = 6,
                      **knobs: Any) -> SearchResult:
        """Search, and climb the cheapest-first ladder ONCE when the result is
        empty or weak: (0) as asked → (1) scope words prepended (the scope
        router fires on course/domain/library names) and wider candidate
        pools, every fused candidate reranked (``rerank_pool: 0``: 0.33 caps the
        reranker's input, and the widened tail is what the cap cuts first) →
        (2) parent context. Never HyDE for ``preset="code"``. Returns
        the first rung that produced usable evidence, else the last rung."""
        scoped = f"{scope_words} {q}".strip() if scope_words else q
        rungs = [
            {"q": q},
            {"q": scoped, "dense_top_k": 40, "sparse_top_k": 40, "rerank_pool": 0},
            {"q": scoped, "dense_top_k": 40, "sparse_top_k": 40, "rerank_pool": 0, "parent_context": True},
        ]
        result = SearchResult(evidence=[], retrieval={})
        for i, rung in enumerate(rungs):
            question = rung.pop("q")
            result = self.search(question, preset=preset, include_text=include_text,
                                 max_sources=max_sources, **{**knobs, **rung})
            result.rung = i
            usable = [e for e in result.evidence if e.is_evidence]
            if usable and (min_score is None or any((e.score or 0.0) >= min_score for e in usable)):
                return result
        return result
