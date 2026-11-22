"""Light web: the ported SSRF guard, fetcher, search and URL identity (docs/contracts/M6.md §6; M6-4 implements it).

A W0k-a stub. ``tools/data_tools.py`` registers ``web.search`` and ``web.fetch`` over this module; no tool is registered here.
"""
from __future__ import annotations

WEB_MAX_BYTES = 10_000_000
WEB_MAX_CHARS = 60_000
WEB_FETCH_PER_QUESTION = 3
