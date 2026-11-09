"""`dsa_kernel.pii`: PII scan and mask inside the kernel (M4a §4.3, §6.2; M4a-D10).

Contract:
- presidio is imported lazily, on the first ``scan`` or ``mask``, through the one module-level factory ``_engine()``. The
  hermetic suite replaces ``_engine`` with ``tests/policy/fake_pii.py``; real presidio runs only in the image (A11).
- An engine has ``analyze(text) -> iterable of spans`` with ``entity_type``, ``start`` and ``end`` (presidio's names).
- ``NLP_MODEL`` is the spaCy model the image installs at build. The real engine never downloads: when the model is not
  installed it raises ``RuntimeError`` (presidio's default engine would call ``spacy.cli.download``, which has no network
  here and must never be attempted, M4a §5).
- ``scan(obj, sample_rows=1)`` returns ``[{"column", "entity_type", "count"}]`` for a string, a Series or a DataFrame's string
  columns (the first ``sample_rows`` non-null strings of each), sorted, and never a value.
- ``spans(text)`` returns ``[(start, end, entity_type)]`` sorted by start.
- ``mask(text)`` replaces the union of overlapping spans with ``<ENTITY_TYPE>`` (a span starting inside a kept
  one extends it; the merged span takes the first span's type).
"""
from __future__ import annotations

import functools
import importlib.util
from collections import Counter
from typing import Any

__all__ = ["NLP_MODEL", "mask", "scan", "spans"]

NLP_MODEL = "en_core_web_lg"
_NON_TEXT_KINDS = "biufcmM"          # numpy dtype kinds that cannot hold strings


@functools.lru_cache(maxsize=1)
def _engine() -> Any:
    if importlib.util.find_spec(NLP_MODEL) is None:
        raise RuntimeError(f"pii: spaCy model {NLP_MODEL} is not installed in the image; refusing to download it")
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": NLP_MODEL}]}).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])

    class _Presidio:
        def analyze(self, text: str) -> Any:
            return analyzer.analyze(text=text, language="en")

    return _Presidio()


def _types(texts: Any) -> Counter:
    eng, c = _engine(), Counter()
    for t in texts:
        c.update(s.entity_type for s in eng.analyze(t))
    return c


def _strings(series: Any, k: int) -> list[str]:
    if k <= 0 or getattr(series.dtype, "kind", "O") in _NON_TEXT_KINDS:
        return []
    out: list[str] = []
    for v in series.dropna():
        if isinstance(v, str):
            out.append(v)
            if len(out) >= k:
                break
    return out


def scan(obj: Any, sample_rows: int = 1) -> list[dict[str, Any]]:
    found: dict[str | None, Counter] = {}
    if isinstance(obj, str):
        found[None] = _types([obj])
    elif hasattr(obj, "columns"):
        for i, c in enumerate(obj.columns):       # columns sharing a name (or str(name)) merge their counts
            found.setdefault(str(c), Counter()).update(_types(_strings(obj.iloc[:, i], sample_rows)))
    elif hasattr(obj, "dropna"):
        found[None if obj.name is None else str(obj.name)] = _types(_strings(obj, sample_rows))
    else:
        raise TypeError("scan: a string, a Series or a DataFrame")
    rows = [{"column": c, "entity_type": t, "count": n} for c, cnt in found.items() for t, n in cnt.items()]
    return sorted(rows, key=lambda r: (r["column"] or "", r["entity_type"]))


def spans(text: str) -> list[tuple[int, int, str]]:
    """The engine's spans as (start, end, entity type), sorted by start (then the longer first)."""
    return sorted(((s.start, s.end, s.entity_type) for s in _engine().analyze(text)), key=lambda t: (t[0], -t[1]))


def mask(text: str) -> str:
    merged: list[list[Any]] = []
    for start, end, kind in spans(text):
        if merged and start < merged[-1][1]:          # starts inside the kept span: extend it, the first span's type stays
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end, kind])
    out, pos = [], 0
    for start, end, kind in merged:
        out += [text[pos:start], f"<{kind}>"]
        pos = end
    out.append(text[pos:])
    return "".join(out)
