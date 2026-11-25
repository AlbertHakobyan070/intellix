"""Canonical JSON, digests and keys of the Plan IR (docs/contracts/M1.md sections 2.4 and 2.5).

Contract:
- `jcs(value)` is RFC 8785 exactly and never normalises Unicode; `nfc(value)` is the normalising copy; `digest(value)` is
  `sha256(jcs(nfc(value)))`. A value outside the JSON subset (NaN, infinity, an int beyond 2**53 - 1, a lone surrogate, a
  non-str key, any other type) raises `CanonicalizationError`.
- `nfc` is also the guard of every model input (`ir.Frozen` runs it before validation), so it refuses at construction what a
  model would otherwise store in a form other than the one that is hashed: a lone surrogate in a key or a value (pydantic
  dumps one in a dict key as U+FFFD) and a set or frozenset (a model turns it into a tuple in hash order, which for strings
  follows PYTHONHASHSEED).
- `plan_payload(plan)` is the part of a `PlanRevision` that the digest covers (`DIGEST_FIELDS`, defaults left out so a field a
  later milestone adds with a default does not change a stored digest); `plan_digest` hashes it.
- `step_seed`, `step_key`, `call_key` and `substrate_ref` are the keys of section 2.5: a step key follows what the step's outputs
  depend on, so a revision that touches one step leaves the other steps' keys (and so their memo entries) alone; its payload
  dumps every model in it (the step, its choices, the pre-registration and the pins) without defaults (M1-D38), so a field a
  later milestone adds with a default re-keys no stored attempt; a call key adds the run id (ADR-0011), so two runs of one plan
  never share a journal row.
- `round_computed` is the one rounding rule for a float a producer computes.

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .ir import Json, PlanRevision

MAX_SAFE_INT = 2**53 - 1                     # I-JSON (RFC 7493): the largest integer every implementation reads back exactly


class CanonicalizationError(ValueError):
    """A value that RFC 8785 canonical JSON cannot represent."""


_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def _utf8(s: str) -> str:
    """`s` itself; `CanonicalizationError` if it cannot be written as UTF-8, which is when it holds a lone surrogate."""
    try:
        s.encode("utf-8")
    except UnicodeEncodeError as error:
        raise CanonicalizationError("a string holds a lone surrogate") from error
    return s


def _string(s: str) -> str:
    out = ['"']
    for ch in _utf8(s):
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ch < " ":
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _number(x: float) -> str:
    """ECMAScript Number.prototype.toString (RFC 8785 section 3.2.2.3) for a finite float."""
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    _, digits, exponent = Decimal(repr(abs(x))).as_tuple()
    digits = list(digits)
    while digits[-1] == 0:                    # the shortest digit string: k is as small as possible
        digits.pop()
        exponent += 1
    s = "".join(map(str, digits))
    k, n = len(s), len(s) + exponent          # x = s * 10**(n - k)
    if k <= n <= 21:
        return sign + s + "0" * (n - k)
    if 0 < n <= 21:
        return sign + s[:n] + "." + s[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + s
    e = n - 1
    mantissa = s if k == 1 else s[0] + "." + s[1:]
    return f"{sign}{mantissa}e{'+' if e >= 0 else '-'}{abs(e)}"


def _emit(value: Any, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_string(value))
    elif isinstance(value, int):
        if abs(value) > MAX_SAFE_INT:
            raise CanonicalizationError(f"integer {value} is outside the I-JSON range |n| <= 2**53 - 1")
        out.append(str(value))
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalizationError(f"{value} has no JSON form")
        out.append(_number(value))
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _emit(item, out)
        out.append("]")
    elif isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalizationError(f"object key {key!r} is not a string")
            _string(key)                      # a lone surrogate in a key is refused before it is sorted
        out.append("{")
        for i, key in enumerate(sorted(value, key=lambda k: k.encode("utf-16-be"))):    # UTF-16 code unit order
            if i:
                out.append(",")
            out.append(_string(key))
            out.append(":")
            _emit(value[key], out)
        out.append("}")
    else:
        raise CanonicalizationError(f"{type(value).__name__} is not a JSON type")


def jcs(value: Json) -> bytes:
    """RFC 8785 canonical JSON of `value` as UTF-8 bytes. Strings are written as they are: nothing is normalised."""
    out: list[str] = []
    _emit(value, out)
    return "".join(out).encode("utf-8")


def nfc(value: Json) -> Json:
    """A copy of `value` with every str (object keys and values) in NFC; containers keep their type.

    These raise `CanonicalizationError`: two keys equal after normalisation, a str (key or value) that holds a lone
    surrogate, and a set or frozenset (it has no JSON form and no stable order). Values of other types are returned as they
    are (`jcs` refuses them)."""
    if isinstance(value, str):
        return unicodedata.normalize("NFC", _utf8(value))
    if isinstance(value, (set, frozenset)):
        raise CanonicalizationError(f"a {type(value).__name__} has no JSON form and no stable order: use a list")
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            new_key = unicodedata.normalize("NFC", _utf8(key)) if isinstance(key, str) else key
            if new_key in out:
                raise CanonicalizationError(f"two object keys are equal after NFC normalisation: {new_key!r}")
            out[new_key] = nfc(item)
        return out
    if isinstance(value, list):
        return [nfc(item) for item in value]
    if isinstance(value, tuple):
        return tuple(nfc(item) for item in value)
    return value


def digest(value: Json) -> str:
    """`sha256(jcs(nfc(value)))` as lowercase hex."""
    return hashlib.sha256(jcs(nfc(value))).hexdigest()


DIGEST_FIELDS = frozenset({"schema_v", "tier", "data_policy", "pins", "params", "inputs", "budgets", "policy",
                           "preregistration", "choices", "steps", "selection"})       # selection: M7 §32.6


def plan_payload(plan: PlanRevision) -> dict:
    """The digest's view of a plan: `run_id`, `project`, `revision`, `parent_revision`, `reason`, `goal`, `success_criteria`
    and each input's alias (it embeds the run id) are left out, so one request gives one digest across runs and a fork can
    reuse; fields at their default are left out, except `schema_v`, which is always present."""
    payload = plan.model_dump(mode="json", include=DIGEST_FIELDS, exclude={"inputs": {"__all__": {"alias"}}},
                              exclude_defaults=True)
    payload["schema_v"] = plan.schema_v
    return payload


def plan_digest(plan: PlanRevision) -> str:
    return digest(plan_payload(plan))


def round_computed(x: float) -> float:
    """Twelve significant digits for a float a producer computed (never for an authored value): `0.1 + 0.2` becomes `0.3`."""
    if not math.isfinite(x):
        raise CanonicalizationError(f"{x} is not finite")
    return float(f"{x:.12g}")


def step_seed(seed_root: int, step_id: str) -> int:
    """A 32-bit seed (scikit-learn's `random_state` accepts only 0 .. 2**32 - 1) from the run's root seed and the step id."""
    return int.from_bytes(hashlib.sha256(f"{seed_root}:{step_id}".encode()).digest()[:4], "big")


STEP_KEY_EXCLUDE = frozenset({"title", "eta_prior", "resource"})        # presentation and scheduling never change an output


def step_key(*, plan: PlanRevision, step_id: str, inputs: Mapping[str, str], image: str | None) -> str:
    """What the step's outputs depend on (M1-D25): its own definition, its method choices, the pre-registration when it is
    confirmatory, the data policy, every pin, its seed, the sha256 of each input and its kernel image."""
    step = next((s for s in plan.steps if s.id == step_id), None)
    if step is None:
        raise ValueError(f"the plan has no step {step_id!r}")
    return digest({
        "step": step.model_dump(mode="json", exclude=STEP_KEY_EXCLUDE, exclude_defaults=True),
        "choices": [c.model_dump(mode="json", exclude_defaults=True) for c in plan.choices
                    if c.choice_id.startswith(step_id + ":")],
        "prereg": plan.preregistration.model_dump(mode="json", exclude_defaults=True)
        if step.confirmatory and plan.preregistration is not None else None,
        "data_policy": plan.data_policy,
        "pins": plan.pins.model_dump(mode="json", exclude={"seed_root"}, exclude_defaults=True),
        "seed": step_seed(plan.pins.seed_root, step_id),
        "inputs": dict(inputs),
        "image": image,
    })


def call_key(*, run_id: str, step_key: str, attempt: int, call_seq: int) -> str:
    """The key of one external call (ADR-0011): the run id keeps two runs of one plan from sharing journal rows. A run id
    holds no `:` and `step_key` is 64 hex characters, so the `:` separators make the quadruple unambiguous."""
    from .ir import RUN_ID, SHA256  # ir imports this module, so its patterns are read when the key is made
    if not re.fullmatch(RUN_ID, run_id):
        raise ValueError(f"run_id is not a run id: {run_id!r}")
    if not re.fullmatch(SHA256, step_key):
        raise ValueError(f"step_key is not a sha256: {step_key!r}")
    if attempt < 1 or call_seq < 1:
        raise ValueError(f"attempt and call_seq start at 1, got {attempt} and {call_seq}")
    return hashlib.sha256(f"{run_id}:{step_key}:{attempt}:{call_seq}".encode("ascii")).hexdigest()


def substrate_ref(run_id: str, revision: int, step_id: str, attempt: int) -> str:
    """The substrate's handle for one attempt of one step (ADR-0001); the ids contain no `:`."""
    return f"{run_id}:{revision}:{step_id}:{attempt}"
