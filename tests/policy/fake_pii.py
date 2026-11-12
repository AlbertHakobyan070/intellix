"""A deterministic stand-in for presidio (M4a §6.2, §10): regular expressions for a planted email, phone number and name.

Contract: ``FakePII.analyze(text)`` returns spans with presidio's attribute names (``entity_type``, ``start``, ``end``) and its
entity types (``EMAIL_ADDRESS``, ``PHONE_NUMBER``, ``PERSON``, ``LOCATION``). ``install(monkeypatch)`` replaces
``dsa_kernel.pii._engine`` so the default suite imports neither presidio nor spaCy and downloads nothing. M4-2's and M4b's
tests import this module; the planted values below are what they put in their frames.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

PLANTED_EMAIL = "jane.roe@example.org"
PLANTED_PHONE = "+1 555 010 7788"
PLANTED_NAME = "Jane Roe"
PLANTED_LOCATION = "Springfield"

_PATTERNS = (
    ("EMAIL_ADDRESS", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("PHONE_NUMBER", re.compile(r"\+\d[\d ]{8,}\d")),
    ("PERSON", re.compile(r"\b(?:Jane Roe|John Smith|Maria Garcia)\b")),
    ("LOCATION", re.compile(r"\b(?:Springfield|Yerevan)\b")),
)


@dataclass(frozen=True)
class Span:
    entity_type: str
    start: int
    end: int


class FakePII:
    def analyze(self, text: str) -> list[Span]:
        return [Span(t, m.start(), m.end()) for t, rx in _PATTERNS for m in rx.finditer(text)]

    def spans(self, text: str) -> list[tuple[int, int, str]]:
        return sorted((s.start, s.end, s.entity_type) for s in self.analyze(text))


def install(monkeypatch) -> FakePII:
    import dsa_kernel.pii as pii

    engine = FakePII()
    monkeypatch.setattr(pii, "_engine", lambda: engine)
    return engine
