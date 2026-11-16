"""The ``noetrix`` provider kind: a grounded, cited answer from Noetrix's own
generator (``POST /query``), so a role can be bound to "answer from the
owner's course vault" exactly like it is bound to a model.

- The question is the last user message; system messages are not sent
  (Noetrix writes with its own grounded-generation prompt).
- ``EngineSpec.model`` names Noetrix's generation backend: ``"default"`` (the
  vault's configured generator), ``"<provider alias>"`` or
  ``"<provider alias>/<model>"`` — configured aliases only; Noetrix never takes
  an endpoint or a key per request.
- ``extra_body`` carries retrieval knobs (``preset``, ``top_k``, ``rerank``…).
- ``confidence == "ERROR"`` is a failed attempt; ``LOW`` is an answer.
- Sources, citations and 0.33's citation ``audit`` (when one ran) are kept in
  ``DriverResponse.extra``, so they reach the call record.
"""
from __future__ import annotations

from ..noetrix_client import NoetrixClient, NoetrixError
from ..schema import EngineSpec, ProviderSpec
from .base import DriverError, DriverResponse, usage

_MIN_TOKENS, _MAX_TOKENS = 64, 8192          # /query's accepted max_tokens range


class NoetrixDriver:
    def __init__(self, transport=None) -> None:
        self._transport = transport               # tests inject an httpx transport

    def complete(self, engine: EngineSpec, provider: ProviderSpec, messages: list[dict], *,
                 temperature: float | None, max_tokens: int | None, json_mode: bool) -> DriverResponse:
        question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "").strip()
        if not question:
            raise DriverError(f"provider {provider.name}: no user question to ask", kind="config")
        alias = (engine.model or "default").strip()
        gen_provider, _, gen_model = alias.partition("/") if alias != "default" else ("", "", "")
        budget = max_tokens or engine.max_tokens
        knobs = {**provider.extra_body, **engine.extra_body}
        # The facade refuses a local_only call to a provider that is not local before any driver runs (llm._on_engine), and
        # the Driver protocol carries no policy, so a driver that is reached has passed it.
        client = NoetrixClient.from_provider(provider, data_policy="cloud_ok", transport=self._transport)
        try:
            res = client.query(question, provider=gen_provider or None, model=gen_model or None,
                               max_tokens=min(max(budget, _MIN_TOKENS), _MAX_TOKENS) if budget else None, **knobs)
        except NoetrixError as e:
            raise DriverError(f"provider {provider.name}: {e}", kind=e.kind, code=e.code) from e
        if res.confidence.upper() == "ERROR":
            raise DriverError(f"provider {provider.name}: Noetrix could not answer (confidence ERROR): "
                              f"{res.answer[:200]}")
        gen = res.generation or {}
        u = gen.get("usage") or {}
        return DriverResponse(
            text=res.answer,
            served_model=str(gen.get("model") or alias),
            routed_via=f"noetrix/{gen.get('backend') or 'default'}",
            finish_reason="stop",
            usage=usage(prompt=u.get("input_tokens") or u.get("prompt_tokens") or 0,
                        completion=u.get("output_tokens") or u.get("completion_tokens") or 0),
            headers={},
            raw=res,
            extra={"confidence": res.confidence, "citations": res.citations,
                   "sources": [{"id": s.id, "n": s.n, "label": s.label, "provenance": s.provenance,
                                "lookup_available": s.lookup_available} for s in res.sources],
                   "retrieval": res.retrieval, "audit": res.audit})
