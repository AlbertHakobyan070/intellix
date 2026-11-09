"""``research.*`` — structural checks of the ``research.framing`` pack (DRAFT, not live).

Pure functions over the JSON artifacts the direction-development cookbook writes
(``question_tree.json``, ``hypotheses.json``, ``directions.json``). No numpy needed; no I/O.

``subquestions_typed(tree, kinds)``
    ``research.subquestions_typed``: every leaf of the question tree carries a ``kind`` from
    the CONSENSUS D9 vocabulary, and the tree is acyclic with at most ``max_leaves`` leaves.
``hypotheses_falsifiable(hypotheses, inventory)``
    ``research.hypotheses_falsifiable``: every hypothesis names a ``refuted_if`` observation
    and an ``estimand`` whose ``quantity`` is in the data inventory (a column, a derived
    quantity, or a planned collection item). A hypothesis nothing could refute is a belief.
``stop_rule_recorded(directions)``
    ``research.stop_rule_recorded``: the directions artifact records the generation stop
    rule that fired (``covered``, ``marginal_value``, ``budget``) and, per direction, the
    inquiry stop criterion (what result would end it).
``model_knowledge_labelled(claims)``
    ``research.model_knowledge_labelled``: every claim with provenance ``model`` carries the
    label text; a claim with provenance ``generated`` is a failure (it is never evidence).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

D9_KINDS = (
    "empirical",
    "method",
    "procedure",
    "definition",
    "current_fact",
    "literature",
    "owner_context",
    "derivation",
    "tooling",
)
CITATION = "CONSENSUS D9; docs/TRD.md Knowledge routing; Popper 1959 The Logic of Scientific Discovery ch. 1, 4"
MODEL_LABEL = "model knowledge, not evidence"


def _result(check_id: str, status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message, "details": details, "citation": CITATION}


def _leaves(
    node: Mapping[str, Any],
    path: tuple[str, ...],
    seen: set[str],
    out: list[tuple[tuple[str, ...], Mapping[str, Any]]],
    cycles: list[str],
) -> None:
    nid = str(node.get("id", "?"))
    if nid in path:
        cycles.append(nid)
        return
    seen.add(nid)
    children = node.get("children") or []
    if not children:
        out.append((path + (nid,), node))
        return
    for child in children:
        _leaves(child, path + (nid,), seen, out, cycles)


def subquestions_typed(tree: Mapping[str, Any], *, kinds: Sequence[str] = D9_KINDS, max_leaves: int = 12) -> dict[str, Any]:
    check_id = "research.subquestions_typed"
    if not isinstance(tree, Mapping) or "id" not in tree:
        return _result(check_id, "error", "the question tree must be a node with an id", {})
    leaves: list[tuple[tuple[str, ...], Mapping[str, Any]]] = []
    cycles: list[str] = []
    _leaves(tree, (), set(), leaves, cycles)
    untyped = [p[-1] for p, n in leaves if n.get("kind") not in kinds]
    details = {
        "n_leaves": len(leaves),
        "max_leaves": max_leaves,
        "untyped": untyped,
        "cycles": cycles,
        "kinds_used": sorted({str(n.get("kind")) for _, n in leaves}),
    }
    if cycles:
        return _result(check_id, "fail", f"the question tree has a cycle through {cycles}", details)
    if not leaves:
        return _result(check_id, "fail", "the question tree has no leaves", details)
    if untyped:
        return _result(check_id, "fail", f"{len(untyped)} leaf sub-questions have no D9 kind: {untyped}", details)
    if len(leaves) > max_leaves:
        return _result(check_id, "fail", f"{len(leaves)} leaves exceed the bound {max_leaves}; prune or merge", details)
    return _result(check_id, "pass", f"{len(leaves)} typed leaf sub-questions, no cycle", details)


def hypotheses_falsifiable(hypotheses: Sequence[Mapping[str, Any]], inventory: Sequence[str]) -> dict[str, Any]:
    check_id = "research.hypotheses_falsifiable"
    if not hypotheses:
        return _result(check_id, "error", "no hypotheses", {})
    inv = set(inventory)
    no_refuter = [str(h.get("id")) for h in hypotheses if not str(h.get("refuted_if", "")).strip()]
    no_quantity = [
        str(h.get("id"))
        for h in hypotheses
        if not isinstance(h.get("estimand"), Mapping) or h["estimand"].get("quantity") not in inv
    ]
    details = {"n": len(hypotheses), "no_refuted_if": no_refuter, "quantity_not_in_inventory": no_quantity}
    if no_refuter or no_quantity:
        return _result(
            check_id,
            "fail",
            f"{len(no_refuter)} hypotheses name no refuting observation; {len(no_quantity)} name an "
            f"estimand outside the data inventory",
            details,
        )
    return _result(
        check_id, "pass", f"{len(hypotheses)} hypotheses each name a refuting observation on an inventoried quantity", details
    )


def stop_rule_recorded(directions: Mapping[str, Any]) -> dict[str, Any]:
    check_id = "research.stop_rule_recorded"
    fired = directions.get("generation_stop_rule")
    items = directions.get("directions") or []
    if fired not in ("covered", "marginal_value", "budget"):
        return _result(
            check_id, "fail", f"no recognised generation stop rule recorded (got {fired!r})", {"generation_stop_rule": fired}
        )
    missing = [str(d.get("id")) for d in items if not str(d.get("inquiry_stop_criterion", "")).strip()]
    details = {"generation_stop_rule": fired, "n_directions": len(items), "missing_inquiry_stop": missing}
    if not items:
        return _result(check_id, "fail", "no directions", details)
    if missing:
        return _result(check_id, "fail", f"{len(missing)} directions have no inquiry stop criterion: {missing}", details)
    return _result(check_id, "pass", f"stop rule '{fired}' recorded; every direction says what result would end it", details)


def model_knowledge_labelled(claims: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    check_id = "research.model_knowledge_labelled"
    generated = [str(c.get("id")) for c in claims if c.get("provenance") == "generated"]
    unlabelled = [
        str(c.get("id")) for c in claims if c.get("provenance") == "model" and MODEL_LABEL not in str(c.get("label", ""))
    ]
    details = {"n_claims": len(claims), "generated": generated, "model_unlabelled": unlabelled, "required_label": MODEL_LABEL}
    if generated:
        return _result(
            check_id, "fail", f"{len(generated)} claims cite Noetrix 'generated' text, which is never evidence", details
        )
    if unlabelled:
        return _result(check_id, "fail", f"{len(unlabelled)} model-knowledge claims lack the label '{MODEL_LABEL}'", details)
    return _result(check_id, "pass", "no generated evidence; every model-knowledge claim is labelled", details)


__all__ = [
    "D9_KINDS",
    "MODEL_LABEL",
    "hypotheses_falsifiable",
    "model_knowledge_labelled",
    "stop_rule_recorded",
    "subquestions_typed",
]
