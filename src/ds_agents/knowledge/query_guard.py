"""The query guard (docs/contracts/M6.md section 10.3, M6-D26): what may leave in a retrieval query.

``query_guard(text, data_policy=, flagged=)`` returns the text unchanged, or a ``Refusal`` with code ``query_blocked``
whose message names the rule and holds no secret. Rules, first failure wins: (1) longer than ``limit`` (400; 2048 for a URL,
passed by M6-4);
(2) ``scrub_text`` would change it, i.e. it holds a secret: refused under EVERY data policy; (3) under ``redacted``, a flagged
column or label name (``flagged`` is the union ``engine.runtime._flag_sets`` returns) occurs in it, compared case-folded.
"""
from __future__ import annotations

from collections.abc import Collection

from ds_agents.plan.ir import DataPolicy
from ds_agents.redact import scrub_text
from ds_agents.tools.registry import Refusal

CODE = "query_blocked"


def query_guard(text: str, *, data_policy: DataPolicy, flagged: Collection[str], limit: int = 400) -> str | Refusal:
    if len(text) > limit:
        return Refusal(CODE, f"the query is longer than {limit} characters")
    if scrub_text(text) != text:
        return Refusal(CODE, "the query holds a secret")
    if data_policy == "redacted":
        folded = text.casefold()
        if any(name and name.casefold() in folded for name in flagged):
            return Refusal(CODE, "the query names a column or label the data policy redacts")
    return text
