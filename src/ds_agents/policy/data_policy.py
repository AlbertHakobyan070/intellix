"""The egress filter: what a data-derived tool result may show a model, per source and per data policy (M4a §6.1, §6.3; M4-6).

Contract:
- ``DataPolicyFilter`` implements ``engine.runtime.EgressFilter``. ``filter_text`` is pure, deterministic and total: it never
  raises. Secrets are scrubbed (``redact.scrub_text``) after every rule, under every policy. An unknown ``source`` returns
  ``[withheld: egress_rule_missing:<source>]`` under every policy (M4a-D11). ``local_only`` returns the scrubbed text for every
  known source with no other exception (the facade refuses every non-local engine, L-34).
- ``FILTER_V1`` is a versioned constant (M4a-D20), never a live setting. ``show_limits`` is what M4b sends in every execute.
- ``unit_bound`` and ``blind_cause`` (M4a Revision 17) are pure: the step's unit bound ``max_n`` from the ``DataProfile`` s
  bound to it and its staged inputs. The runtime computes ``show_limits(policy, max_n=unit_bound(...))`` once per step attempt
  and passes the same limits to every execute and, as ``show=``, to ``filter_text``; under ``redacted`` a ``show`` of None
  withholds every aggregate (only its ``max_n`` is read; the other limits always come from the policy and ``rules``).
- ``aggregate_ok`` is the shape rule of an aggregate bundle; ``images/ds-py/dsa_kernel/show.py`` holds a copy (the kernel cannot
  import ``ds_agents``) and a test runs both on one case table. When ``small_cell_n > 0`` a ``max_n`` that is None, absent or
  below ``small_cell_n`` refuses every payload; otherwise every ``n`` lies in ``[small_cell_n, max_n]``.
- ``sandbox.exec`` text is M4b §5.2's block format, parsed exactly: a header, ``<output>`` blocks whose bodies are escaped and
  whose ``chars`` equals the escaped body's length, ``<written>``, ``<collect_failed>`` and ``<note>`` lines. Text that does not
  parse is ``[withheld: malformed_blocks]``. Under ``cloud_ok`` the result is bounded per result; under ``redacted`` it is
  rebuilt from fields a cell cannot set (§6.3), so no count, length, size, timing or hash a cell controls survives.
- An error block's body is read as ``<ename>: <evalue>`` on its first line and traceback lines after it (the format M4b's thunk
  writes from ``error {ename, evalue, traceback_tail}``).
- ``profiler.profile`` text is a ``DataProfile`` JSON (M4b §7). M4b's model is not in the tree yet; ``validate_profile`` holds a
  field-for-field copy of §7 until it is, and the two must be reconciled then.
  M5-7p adds M5b §7.1's six ML fields: under ``redacted`` the ``target``, ``time_index`` and ``groups`` column names get
  ``columns``' alias when ``pii``-flagged, ``target.class_min_share`` is null below ``small_cell_n`` units, and a null new
  field is dropped from the output so an M4 profile filters to M4's bytes.
- ``column_alias(name)`` (M7 §32.4) is ``col_<hash8(name)>``, the alias this filter gives a flagged column: the console lists a
  flagged column under it and the api maps it back, so both are one function of the name.

FILTER_V2 (M5a §7.7, Revision 12's M5-F rulings; ``DataPolicyFilter(FILTER_V2)`` gives its outputs,
``DataPolicyFilter(FILTER_V1)`` V1's and ``filtered_json`` None). Every V1 rule is unchanged. The new rules dispatch only when
``rules.version >= 2``; under ``local_only`` they return ``scrub_text(text)`` like every V1 rule. Nothing below ever raises.
- ``input:result.json|spec.json|method_choice.json:<name>`` (the result rule). The text is parsed with ``_json_loads`` and
  ``jcs`` of the whole must succeed, else ``[withheld: not_json]`` (and ``filtered_json`` is None under every policy). Every
  string of the parsed value is scrubbed first (ruling 9), and so is every key: a key that scrubs to something else is rebuilt as
  ``k<position>`` (never merged with another). Then no string passes (every string, aggregate titles and
  suppression-marker rows included, is ``"<value>"``); a value under a key in ``flagged`` is ``"<value>"``; every key is, in this
  order, ``col_<hash>`` (``flagged``, ``redacted`` only; as written under ``cloud_ok``), ``lab_<hash>`` (``flagged_labels``),
  itself when it fits ``^[a-z][a-z_]{0,63}$``, else ``k<position>`` (ruling 6). A rebuilt key equal to ``_withheld`` or to an
  earlier key of its object drops the top-level member that holds it.
  ``cloud_ok``: arrays keep ``cloud_ok_rows`` items plus ``"[… n withheld]"``; the top-level members are kept in key order while
  the whole stays within ``cloud_ok_chars``, with one ``"_withheld": "[… n withheld]"`` member when any was withheld (ruling 7).
  ``redacted``: a JSON object, else ``[withheld: not_json]``; only top-level members that pass ``aggregate_ok`` under the
  *producer's* ``max_n`` (``producer``, never ``show``; None reads as blind) are kept, within ``show_max_rows`` rows and
  ``cloud_ok_chars``; any dropped member adds ``"_withheld": "data_policy redacted"``, and a blind producer's whole preview is
  that one member (rulings 1 and 5).
- ``input:method_choice.platform:<name>`` must validate as ``MethodChoice`` (else ``[withheld: not_a_method_choice]``); under
  ``redacted`` each value of ``inputs`` is ``"<value>"``. It reads no limits (ruling 11).
- ``checks.run`` is ``jcs({check_id, status, message})`` of a ``CheckResult`` (else ``[withheld: not_a_check_result]``); the
  message is kept for a named error code, else ``redacted``: fixed text; ``cloud_ok``:
  ``scrub_text(scrub_values(message))`` cut to 300 for a platform id, fixed text for a pack's (ruling 13, Revisions 6 and 7).
- ``input:report.model:<name>`` is ``scrub_text(text)`` under every policy (ruling 23).
- ``filtered_json`` is the structure a locator reads (ruling 8, as M5a Revision 13 amends it). For the result and platform rules
  under ``cloud_ok`` and ``redacted``, ``filter_text`` is ``scrub_text`` of its ``jcs``, or the rule's fixed text. It equals
  ``jcs(filtered_json)`` except where a pattern's run ends, in the raw string, at a character JSON escapes: a control whitespace
  after a query parameter or inside a URL password, a lone backslash that starts a query value, or a quote inside a
  placeholder. The text-level pass then masks more; nothing leaks, because the parsed-value scrub is the authority.
  ``flagged_columns`` and ``flagged_labels`` take profiles as ``unit_bound`` does (ruling 2).
- Residuals (ADR-0015, proposed): a lowercase cell-chosen key that fits the key pattern, and a number-shaped value under a key not
  in ``flagged``, reach a prompt.

FILTER_V3 (M6 §10.4 and M5a Revision 22, one version for both, M6 Erratum 3 19.6; ``DataPolicyFilter()`` uses it). Every V1 and
V2 rule is unchanged, and ``DataPolicyFilter(FILTER_V2)`` and ``(FILTER_V1)`` give their old outputs byte for byte.
- ``evidence.lookup`` (the one data-derived M6 tool) is ``scrub_text(text)`` under every policy; ``filtered_json`` is None.
- ``checks.run`` (R22.3): after V2's named-error rule, a message that fullmatches ``checks.models.FINDING`` with its code in
  ``CHECK_FINDING_CODES`` and distinct keys in ``AGGREGATE_KEYS`` (any status) shows the code, never the tail; its aggregates pass
  as written under ``cloud_ok`` (platform and pack ids alike) and, under ``redacted``, only with the attempt's ``show`` not blind
  (``small_cell_n > 0``, ``max_n`` an int ``>= small_cell_n``) and every value 0 or in ``[small_cell_n, max_n]``, shown as the
  parsed ints (no zero padding), else ``<code> (counts withheld)``. Any other message keeps V2's rule (fails closed).
  ``details`` and ``citation`` are never read.

FILTER_V4 (M6 §10.4, additive: the lead's ruling for checkpoint C1; ``DataPolicyFilter()`` uses it). Every V1, V2 and V3 rule is
unchanged, and ``DataPolicyFilter(FILTER_V3)`` and earlier give their old outputs byte for byte.
- ``input:evidence.json:<name>`` under ``cloud_ok`` and ``redacted`` is the platform-fields view of the text validated as
  ``knowledge.evidence.EvidenceBundle`` (parsed with ``_json_loads``): ``jcs({id, coverage, conflicts: [{id, items, status,
  default}], warnings: [{code, banner}], items: [{id, source_kind, quote_verified}]})`` in the bundle's order, ``banner`` the
  code's ``evidence.BANNERS`` text (null when it has none). No quote, title, URL, note, sub-question or other source text. A
  text that does not validate, or that has a conflict id not of the platform's form ``c<n>`` (``_CONFLICT_ID``; ``Conflict.id``
  is an unbounded string and a kernel can collect an evidence.json), is ``[metadata only: evidence.json
  (not_an_evidence_bundle)]`` (``NOT_AN_EVIDENCE_BUNDLE``).
  ``local_only`` returns ``scrub_text(text)`` as before; ``filtered_json`` stays None. ``artifact.read`` is unchanged (withheld).
"""
from __future__ import annotations

import hashlib
import itertools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal, get_args

from pydantic import Field, ValidationError

from ds_agents.checks.models import (
    AGGREGATE_KEYS,
    CHECK_ERROR_CODES,
    CHECK_FINDING_CODES,
    FINDING,
    PLATFORM_CHECK_IDS,
    CheckResult,
)
from ds_agents.knowledge.evidence import BANNERS, EvidenceBundle
from ds_agents.plan.canonical import CanonicalizationError, jcs, nfc
from ds_agents.plan.ir import DataPolicy, Frozen, ImageDigestStr, Json, MethodChoice, NameStr, NonNegInt, PosInt, Sha256Str
from ds_agents.redact import scrub_text, secret_values
from ds_agents.sandboxd.contract import SandboxError, ShowLimits

__all__ = ["ENAME", "FILTER_V1", "FILTER_V2", "FILTER_V3", "FILTER_V4", "NOT_AN_EVIDENCE_BUNDLE", "PROFILED_KINDS",
           "PY312_BUILTIN_EXCEPTIONS", "RULES",
           "DataPolicyFilter", "FilterSettings", "aggregate_ok", "blind_cause", "column_alias", "flagged_columns",
           "flagged_labels", "scrub_values", "show_limits", "unit_bound", "validate_profile"]

# CPython 3.12's builtin exception classes, written out (never computed: the set is the version's, not the host's; Windows
# adds the alias WindowsError, which is not in it).
PY312_BUILTIN_EXCEPTIONS = frozenset({
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException", "BaseExceptionGroup", "BlockingIOError",
    "BrokenPipeError", "BufferError", "BytesWarning", "ChildProcessError", "ConnectionAbortedError", "ConnectionError",
    "ConnectionRefusedError", "ConnectionResetError", "DeprecationWarning", "EOFError", "EncodingWarning", "EnvironmentError",
    "Exception", "ExceptionGroup", "FileExistsError", "FileNotFoundError", "FloatingPointError", "FutureWarning",
    "GeneratorExit", "IOError", "ImportError", "ImportWarning", "IndentationError", "IndexError", "InterruptedError",
    "IsADirectoryError", "KeyError", "KeyboardInterrupt", "LookupError", "MemoryError", "ModuleNotFoundError", "NameError",
    "NotADirectoryError", "NotImplementedError", "OSError", "OverflowError", "PendingDeprecationWarning", "PermissionError",
    "ProcessLookupError", "RecursionError", "ReferenceError", "ResourceWarning", "RuntimeError", "RuntimeWarning",
    "StopAsyncIteration", "StopIteration", "SyntaxError", "SyntaxWarning", "SystemError", "SystemExit", "TabError",
    "TimeoutError", "TypeError", "UnboundLocalError", "UnicodeDecodeError", "UnicodeEncodeError", "UnicodeError",
    "UnicodeTranslateError", "UnicodeWarning", "UserWarning", "ValueError", "Warning", "ZeroDivisionError"})


@dataclass(frozen=True)
class FilterSettings:                         # a versioned constant, never a live setting (M4a-D20)
    version: int
    cloud_ok_rows: int                        # TRD: sample rows <= 20 (per result, §13.7)
    cloud_ok_chars: int                       # characters of non-aggregate text per result under cloud_ok
    line_chars: int                           # each line under cloud_ok
    cell_chars: int                           # TRD: values cut to 64 chars
    small_cell_n: int                         # TRD: n >= 10 per cell under redacted
    show_max_rows: int                        # rows of one aggregate table; under redacted also the aggregate rows per result
    redacted_enames: frozenset[str]           # the only exception names shown under redacted (§6.3)


ENAME = r"^[A-Za-z_][A-Za-z0-9_.]{0,63}$"     # an ename that fails it is shown as <ename withheld>, under cloud_ok and redacted

FILTER_V1 = FilterSettings(
    version=1, cloud_ok_rows=20, cloud_ok_chars=4000, line_chars=512, cell_chars=64, small_cell_n=10, show_max_rows=50,
    redacted_enames=frozenset(PY312_BUILTIN_EXCEPTIONS | {"DiskQuotaExceeded", "DiskLow", "KernelIsolationError", "LinAlgError",
                                                          "ParserError", "EmptyDataError", "MergeError",
                                                          "KernelDied", "KernelSetupTimeout"}))

FILTER_V2 = replace(FILTER_V1, version=2)        # M5a §7.7: the same limits; the new rules dispatch on the version
FILTER_V3 = replace(FILTER_V2, version=3)        # M6 §10.4 and M5a Revision 22 (M6 Erratum 3, 19.6): one version, two rules
FILTER_V4 = replace(FILTER_V3, version=4)        # M6 §10.4, additive (checkpoint C1): the evidence.json input view

AGG_MIME = "application/vnd.dsa.aggregate+json"
_ENAME_WITHHELD = "<ename withheld>"
_MARK_REDACTED = "[withheld: data_policy redacted; use dsa_kernel.show() for aggregates]"
_MARK_CLOUD_AGG = "[… withheld: data_policy cloud_ok]"
_TB_WITHHELD = "[traceback withheld: ename]"
_MALFORMED = "[withheld: malformed_blocks]"
_NOT_A_PROFILE = "[withheld: not_a_profile]"
_SHAPE = "[withheld: aggregate_shape]"
_NOT_JSON = "[withheld: not_json]"
_NOT_A_METHOD_CHOICE = "[withheld: not_a_method_choice]"
_NOT_A_CHECK_RESULT = "[withheld: not_a_check_result]"
_MSG_CLOUD = "message withheld: data_policy cloud_ok"
_MSG_REDACTED = "message withheld: data_policy redacted"
_COUNTS_WITHHELD = "(counts withheld)"
_WITHHELD_REDACTED = "data_policy redacted"
NOT_AN_EVIDENCE_BUNDLE = "[metadata only: evidence.json (not_an_evidence_bundle)]"
_CONFLICT_ID = re.compile(r"c[1-9][0-9]{0,3}")      # the researcher's ids (researcher.py: f"c{n}"); anything else fails closed
_ARTIFACT_READ = "[withheld: read data through sandbox.exec, where it is masked; profiles arrive in the contract message]"


def show_limits(data_policy: DataPolicy, rules: FilterSettings = FILTER_V1, *, max_n: int | None) -> ShowLimits:
    """What M4b sends in every execute: small cells are suppressed under `redacted` only (TRD), and there `max_n` (the step's
    `unit_bound`) caps every `n`; under `cloud_ok` and `local_only` `max_n` is None whatever is passed (M4a Revision 17)."""
    redacted = data_policy == "redacted"
    return ShowLimits(small_cell_n=rules.small_cell_n if redacted else 0, cell_chars=rules.cell_chars,
                      max_rows=rules.show_max_rows, max_n=max_n if redacted else None)


# --- aggregate shape (a copy of dsa_kernel.show's, which the kernel cannot import from here) -----------------------------------

def _lim(limits: Any, key: str) -> int:
    return limits[key] if isinstance(limits, Mapping) else getattr(limits, key)


def _max_n(limits: Any) -> Any:                # absent reads as None: refused below when small_cell_n > 0
    return limits.get("max_n") if isinstance(limits, Mapping) else getattr(limits, "max_n", None)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _scalar_ok(v: Any, chars: int) -> bool:
    if v is None or isinstance(v, bool) or _is_int(v):
        return True
    if isinstance(v, float):
        return v - v == 0
    return isinstance(v, str) and len(v) <= chars


def _flat_ok(m: Any, chars: int) -> bool:
    return isinstance(m, dict) and all(isinstance(k, str) and len(k) <= chars and _scalar_ok(v, chars) for k, v in m.items())


def aggregate_ok(payload: Json, limits: ShowLimits) -> bool:
    """True exactly when `payload` is a `{"title", "values", "n"}` aggregate within `limits` (M4a §6.2, Revision 17)."""
    small, chars, rows, top = _lim(limits, "small_cell_n"), _lim(limits, "cell_chars"), _lim(limits, "max_rows"), _max_n(limits)
    if small > 0 and not (_is_int(top) and top >= small):
        return False                          # blind: no units known, or fewer than small_cell_n (marker-only tables too)

    def n_ok(v: Any) -> bool:                 # small_cell_n 0: any count; else small_cell_n <= n <= max_n
        return _is_int(v) and v >= 0 and (small == 0 or small <= v <= top)
    if not isinstance(payload, dict) or set(payload) != {"title", "values", "n"}:
        return False
    title, values, n = payload["title"], payload["values"], payload["n"]
    if not isinstance(title, str) or len(title) > chars or not (n is None or n_ok(n)):
        return False
    if isinstance(values, list):
        marker = f"<{small}"
        if len(values) > rows:
            return False
        for r in values:
            if r == marker and small > 0:
                continue
            if not (_flat_ok(r, chars) and n_ok(r.get("n"))):
                return False
        return True
    if not (_scalar_ok(values, chars) or _flat_ok(values, chars)):
        return False
    return small == 0 or n is not None


# --- text helpers ------------------------------------------------------------------------------------------------------------

# a literal starts at a quote, or at a one/two-letter string prefix (b'', u'', rb'', f''); a quote after any other word
# character is an apostrophe, not a quote
# possessive body + "closing quote or end of line": a literal left open is scrubbed to the line end, and a failed match never
# restarts inside its own body (linear time on cell-controlled input)
_QUOTED = re.compile(r"""(?<!\w)([bBrRuUfF]{1,2})?(['"])(?:\\.?|(?!\2)[^\\\n])*+(?:\2|$)""", re.M)
# the exponent form starts only at the head of a numeric run, so the lookahead scans each run once
_NUMBER = re.compile(r"0[xX][0-9a-fA-F]{2,}|(?<![\d_.,])\d(?=[\d_.,]*[eE][+-]?\d)[\d_.,eE+-]{3,}"
                     r"|(?<!\d)\d(?:[\d_]|[.,](?=\d)){3,}")


def scrub_values(line: str) -> str:
    """Every quoted literal ('…' or "…", quotes kept) and every number of 4 or more characters becomes `<value>`."""
    return _NUMBER.sub("<value>", _QUOTED.sub(lambda m: f"{m.group(1) or ''}{m.group(2)}<value>{m.group(2)}", line))


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unesc(s: str) -> str:
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _json_loads(text: str) -> Any:
    def dup(pairs: list[tuple[str, Any]]) -> dict:
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError("duplicate key")
        return d

    def bad(_: str) -> Any:
        raise ValueError("non-finite number")

    return json.loads(text, object_pairs_hook=dup, parse_constant=bad)


def _hash8(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]


def column_alias(name: str) -> str:
    """The alias of a flagged column under ``redacted`` (M7 §32.4): ``col_<hash8(name)>``, as the profile filter writes it."""
    return f"col_{_hash8(name)}"


# --- block parser (M4b §5.2) -------------------------------------------------------------------------------------------------

_NAME = r"[a-z][a-z0-9_]*"
_HEADER = re.compile(r'<exec status="(ok|error|timeout|oom|interrupted|lost|refused)" count="\d{1,12}" '
                     r'kernel_seq="(\d{1,12}|unknown)" duration_ms="\d{1,12}" mem_peak="[^"<>\n]{0,32}"/>')
_OUTPUT = re.compile(r'<output n="(\d{1,12})" kind="(stream|display|result|error)" '
                     r'mime="(text/plain|application/vnd\.dsa\.aggregate\+json|image/png)" chars="(\d{1,12})">([^<>]*)</output>')
_WRITTEN = re.compile(rf'<written name="({_NAME})" sha256="[0-9a-f]{{64}}" size="\d{{1,15}}"/>')
_FAILED = re.compile(
    rf'<collect_failed name="({_NAME})" code="(not_found|not_regular|too_large|outside_work|unreadable|not_run)"/>')
_NOTE = re.compile(r"<note>[^<>\n]{0,300}</note>")
_BAD_AMP = re.compile(r"&(?!(?:amp|lt|gt);)")


@dataclass
class _Out:
    n: str
    kind: str
    mime: str
    body: str                                 # unescaped


@dataclass
class _Parsed:
    header: str
    status: str
    seq: str
    outputs: list[_Out]
    tail: list[tuple[str, str, str | None]]   # (original line, kind of line: written|failed|note, name)


def _parse(text: str) -> _Parsed | None:
    m = _HEADER.match(text)
    if not m:
        return None
    parsed = _Parsed(m.group(0), m.group(1), m.group(2), [], [])
    pos = m.end()
    while pos < len(text):
        if text[pos] != "\n":
            return None
        pos += 1
        if pos == len(text):                  # one trailing newline
            break
        if (o := _OUTPUT.match(text, pos)):
            body = o.group(5)
            if int(o.group(4)) != len(body) or _BAD_AMP.search(body):
                return None
            parsed.outputs.append(_Out(o.group(1), o.group(2), o.group(3),
                                    scrub_text(_unesc(body))))   # scrubbed before any cut/scrub_values
        elif (w := _WRITTEN.match(text, pos)):
            parsed.tail.append((w.group(0), "written", w.group(1)))
        elif (w := _FAILED.match(text, pos)):
            parsed.tail.append((w.group(0), "failed", w.group(1)))
        elif (w := _NOTE.match(text, pos)):
            parsed.tail.append((w.group(0), "note", None))
        else:
            return None
        pos = w.end() if not o else o.end()
    return parsed


def _block(kind: str, mime: str, body: str, n: int | str) -> str:
    e = _esc(scrub_text(body))                # scrubbed before `chars` is taken, so it still equals the body's length
    return f'<output n="{n}" kind="{kind}" mime="{mime}" chars="{len(e)}">{e}</output>'


def _split_error(body: str) -> tuple[str, str]:
    """The ename and the rest of an error block's body (`<ename>: <evalue>` then traceback lines)."""
    ename, colon, rest = body.partition(":")          # Revision 9: the text before the first `:`; a newline in it fails ENAME
    return ename, (colon + rest) if colon else ""


def _ename_ok(ename: str) -> bool:
    return re.fullmatch(ENAME, ename) is not None


def _load_aggregate(body: str, limits: ShowLimits) -> dict | None:
    try:
        payload = _json_loads(body)
        if not aggregate_ok(payload, limits):
            return None
        jcs(payload)
    except (ValueError, RecursionError, CanonicalizationError):
        return None
    return payload


def _agg_size(payload: dict) -> tuple[int, int, str]:
    """(rows, characters, canonical JSON) of an aggregate: a table row counts as one row, a scalar or mapping as one."""
    body = jcs(payload).decode("utf-8")
    values = payload["values"]
    return (len(values) if isinstance(values, list) else 1), len(body), body


# --- sandbox.exec ------------------------------------------------------------------------------------------------------------

_CLIENT_CODES = "|".join(map(re.escape, (*get_args(SandboxError.model_fields["code"].annotation), "unavailable", "protocol")))
_CLIENT_FAILURE = re.compile(rf"sandbox_error (?:{_CLIENT_CODES})")


def _cut_text(line: str, rules: FilterSettings) -> str:
    line = re.sub(rf"\S{{{rules.cell_chars + 1},}}", lambda m: m.group(0)[:rules.cell_chars] + "…", line)
    return line[:rules.line_chars] + "…" if len(line) > rules.line_chars else line


def _cloud_ok_exec(p: _Parsed, rules: FilterSettings, limits: ShowLimits) -> str:
    lines_left, chars_left = rules.cloud_ok_rows + 1, rules.cloud_ok_chars
    agg_left = rules.cloud_ok_rows                                     # aggregate rows: the header is not a data row
    out: list[Any] = [p.header]                                        # str, or a [lines, chars] withheld counter
    for o in p.outputs:
        i = o.n
        if o.mime == AGG_MIME and o.kind != "error":
            payload = _load_aggregate(o.body, limits)
            if payload is None:
                out.append(_SHAPE)
                continue
            rows, chars, body = _agg_size(payload)
            if rows <= min(lines_left, agg_left) and chars <= chars_left:
                lines_left, chars_left, agg_left = lines_left - rows, chars_left - chars, agg_left - rows
                out.append(_block(o.kind, o.mime, body, i))
            elif out[-1] != _MARK_CLOUD_AGG:
                out.append(_MARK_CLOUD_AGG)
            continue
        body = o.body
        if o.kind == "error":
            ename, rest = _split_error(body)
            if _ename_ok(ename):
                body = ename + scrub_values(rest)
            else:   # a cut can leave a fragment of the name on any traceback line: keep the first line only
                first, _, tb = rest.partition("\n")
                body = _ENAME_WITHHELD + scrub_values(first) + ("\n" + _TB_WITHHELD if tb else "")
        lines = [_cut_text(ln, rules) for ln in body.split("\n")]
        trailing = len(lines) > 1 and lines[-1] == ""
        if trailing:
            lines.pop()
        kept = 0
        for ln in lines:
            if lines_left < 1 or len(ln) > chars_left:
                break
            lines_left, chars_left, kept = lines_left - 1, chars_left - len(ln), kept + 1
        if kept:
            out.append(_block(o.kind, o.mime, "\n".join(lines[:kept]) + ("\n" if trailing and kept == len(lines) else ""), i))
        if kept < len(lines):
            lost = lines[kept:]
            if out and isinstance(out[-1], list):
                out[-1][0] += len(lost)
                out[-1][1] += sum(map(len, lost))
            else:
                out.append([len(lost), sum(map(len, lost))])
    out.extend(line for line, _, _ in p.tail)
    return "\n".join(f"[… {x[0]} lines / {x[1]} chars withheld: data_policy cloud_ok]" if isinstance(x, list) else x for x in out)


def _redacted_exec(p: _Parsed, rules: FilterSettings, limits: ShowLimits) -> str:
    rows_left, chars_left, dropped, first_error = rules.show_max_rows, rules.cloud_ok_chars, False, None
    aggs: list[str] = []
    for o in p.outputs:
        if o.kind == "error":
            if first_error is None:
                first_error = o
            else:
                dropped = True
        elif o.mime == AGG_MIME and (payload := _load_aggregate(o.body, limits)) is not None:
            rows, chars, body = _agg_size(payload)
            if rows <= rows_left and chars <= chars_left:
                rows_left, chars_left = rows_left - rows, chars_left - chars
                aggs.append(_block(o.kind if o.kind in ("display", "result") else "display", AGG_MIME, body, len(aggs) + 1))
            else:
                dropped = True
        else:
            dropped = True
    out = [f'<exec status="{p.status}" kernel_seq="{p.seq}"/>', *aggs]
    if first_error is not None:
        ename = _split_error(first_error.body)[0]
        shown = ename if _ename_ok(ename) and ename in rules.redacted_enames else _ENAME_WITHHELD
        out.append(f"[error {shown}: message withheld]")
    if dropped:
        out.append(_MARK_REDACTED)
    for line, kind, name in p.tail:
        out.append({"written": f'<written name="{name}"/>', "failed": f'<collect_failed name="{name}"/>'}.get(kind, line))
    return "\n".join(out)


def _rule_exec(text: str, source: str, policy: DataPolicy, rules: FilterSettings, show: ShowLimits | None) -> str:
    if _CLIENT_FAILURE.fullmatch(text):
        return text
    p = _parse(text)
    if p is None:
        return _MALFORMED
    if policy == "cloud_ok":
        return _cloud_ok_exec(p, rules, show_limits(policy, rules, max_n=None))
    # the runtime's max_n; no limits (or a null max_n) under redacted withholds every aggregate (M4a Revision 17)
    max_n = show.max_n if show is not None and show.max_n is not None else 0
    return _redacted_exec(p, rules, show_limits(policy, rules, max_n=max_n))


# --- profiles ----------------------------------------------------------------------------------------------------------------

PROFILE_MAX_COLUMNS = 2000
_Col = Annotated[str, Field(min_length=1, max_length=256)]
_Num = Annotated[float, Field(allow_inf_nan=False)]


class _NumericSummary(Frozen):
    q25: _Num
    q50: _Num
    q75: _Num
    mean: _Num
    std: _Num | None
    min: _Num | None = None
    max: _Num | None = None


class _ColumnProfile(Frozen):
    name: Annotated[str, Field(max_length=256)]
    dtype: Literal["bool", "int", "float", "decimal", "string", "binary", "date", "time", "timestamp", "duration", "dictionary",
                   "null", "other"]
    role: Literal["id", "time", "numeric", "categorical", "text", "bool", "other"]
    n_non_null: NonNegInt
    n_null: NonNegInt
    n_unique: NonNegInt | None
    numeric: _NumericSummary | None
    pii: tuple[str, ...] = ()


class _OutcomeProfile(Frozen):
    column: _Col
    type: Literal["continuous", "ordinal", "binary", "count", "time_to_event"] | None
    skew_severe: bool | None
    min_expected_count: _Num | None


class _ArmsProfile(Frozen):
    column: _Col
    k: PosInt
    counts: dict[Annotated[str, Field(max_length=64)], NonNegInt]
    n_min: NonNegInt


class _TargetProfile(Frozen):
    column: _Col
    type: Literal["binary", "multiclass", "continuous"]
    class_min_share: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None


class _PresenceProfile(Frozen):
    present: bool
    column: _Col | None


class _DataProfile(Frozen):                   # M4b §7's DataProfile, until its own module exists
    schema_v: Literal[1] = 1
    input: NameStr
    sha256: Sha256Str
    media_type: Annotated[str, Field(pattern=r"^[a-z0-9.+-]{1,63}/[a-z0-9.+-]{1,63}$")]
    n_rows: NonNegInt
    columns: Annotated[tuple[_ColumnProfile, ...], Field(max_length=PROFILE_MAX_COLUMNS)]
    outcome_blind: Literal[True] = True
    outcome: _OutcomeProfile | None = None
    arms: _ArmsProfile | None = None
    profiler: Annotated[str, Field(pattern=r"^dsa_kernel\.profile \d+\.\d+\.\d+$")]
    image_digest: ImageDigestStr
    n_features: NonNegInt | None = None                     # M5b section 7.1 (M5-7p): the ML fields of the none layout
    target: _TargetProfile | None = None
    time_index: _PresenceProfile | None = None
    groups: _PresenceProfile | None = None
    categoricals: dict[Literal["high_cardinality"], bool] | None = None
    text: dict[Literal["count"], NonNegInt] | None = None


def validate_profile(profile: Any) -> None:
    """Raises `pydantic.ValidationError` unless `profile` is a DataProfile (M4b §7)."""
    _DataProfile.model_validate(profile)


# --- the unit bound (M4a Revision 17) ----------------------------------------------------------------------------------------

PROFILED_KINDS = frozenset({"dataset.tabular", "table.parquet"})   # the kinds profiler.profile reads (M4b §3.4, kind_for)
BlindCause = Literal["small_data", "unprofiled_input", "no_profiled_input"]


def _as_profile(p: Any) -> _DataProfile | None:
    try:
        return _DataProfile.model_validate(_json_loads(p) if isinstance(p, str | bytes) else p)
    except (ValueError, RecursionError):      # pydantic's ValidationError is a ValueError: it matches nothing (fail closed)
        return None


def _smallest_units(prof: _DataProfile) -> int:
    """The profile's smallest unit count: its smallest arm (non-empty arms' `counts`, and always `n_min`, which is the complete
    pairs of a paired design and min(`counts`) otherwise; an `n_min` of 0 beside an empty arm blinds the step, since the profile
    cannot tell a paired design whose other arms share few pairs from an empty arm: fail closed), or without arms the non-null
    values of the outcome column, at most `n_rows` (0 when that column is not in `columns`: fail closed), or `n_rows`."""
    if prof.arms is not None:
        return min([c for c in prof.arms.counts.values() if c > 0] + [prof.arms.n_min])
    if prof.outcome is not None:
        return min((min(prof.n_rows, c.n_non_null) for c in prof.columns if c.name == prof.outcome.column), default=0)
    return prof.n_rows


def _bound(profiles: Sequence[Any], staged: Sequence[tuple[str, str]], rules: FilterSettings) -> tuple[int, BlindCause | None]:
    data = {sha for kind, sha in staged if kind in PROFILED_KINDS}
    if not data:
        return 0, "no_profiled_input"
    rows: dict[str, int] = {}
    smallest: list[int] = []
    for prof in filter(None, map(_as_profile, profiles)):
        if prof.sha256 not in data:
            continue
        rows[prof.sha256] = max(rows.get(prof.sha256, 0), prof.n_rows)
        smallest.append(_smallest_units(prof))
    if data - rows.keys():
        return 0, "unprofiled_input"
    if min(smallest) < rules.small_cell_n:
        return 0, "small_data"
    return sum(rows.values()), None


def unit_bound(profiles: Sequence[Any], staged: Sequence[tuple[str, str]], rules: FilterSettings = FILTER_V1) -> int:
    """The step's `max_n` under `redacted` (M4a Revision 17), pure and deterministic. `profiles` are the step's bound
    `DataProfile` s (mappings or JSON texts; one that does not validate matches nothing); `staged` is `(kind, sha256)` of each
    staged input.
    U_max sums `n_rows` over the profiles whose `sha256` is a staged input's; U_min is their smallest arm, complete pairs or
    non-null outcomes (`_smallest_units`).
    0 when U_min < `small_cell_n`, when a staged input of a `PROFILED_KINDS` kind has no matching
    profile, or when no staged input is of such a kind (no units known: fail closed); else U_max."""
    return _bound(profiles, staged, rules)[0]


def blind_cause(profiles: Sequence[Any], staged: Sequence[tuple[str, str]],
                rules: FilterSettings = FILTER_V1) -> BlindCause | None:
    """Why `unit_bound` is below `small_cell_n` (`small_data`, `unprofiled_input`, `no_profiled_input`); None when it is not."""
    return _bound(profiles, staged, rules)[1]


def _profile_json(text: str, policy: DataPolicy, rules: FilterSettings) -> str:
    try:
        raw = _json_loads(text)
    except (ValueError, RecursionError):
        return _MALFORMED
    try:
        prof = _DataProfile.model_validate(raw)
    except ValidationError:
        return _NOT_A_PROFILE
    d = prof.model_dump(mode="json")
    small_units = _smallest_units(prof)     # on the validated profile, before any re-keying of labels
    flagged = {c["name"] for c in d["columns"] if c["pii"]}
    arms, redacted = d["arms"], policy == "redacted"
    if arms is not None:
        wide = redacted and arms["column"] == "layout_wide"
        alias = lambda label: f"col_{_hash8(label)}" if wide and label in flagged else label  # noqa: E731
        counts: dict[str, int] = {}
        for label, n in arms["counts"].items():
            key = f"lab_{_hash8(label)}" if arms["column"] in flagged else alias(label)
            counts[key] = counts.get(key, 0) + n
        arms["counts"] = counts
    if redacted:
        if d["outcome"] is not None and small_units < rules.small_cell_n:      # M4a Revision 18 (17: n_rows only)
            d["outcome"]["min_expected_count"] = None   # n_min x min(p, 1 - p): the pooled outcome rate
            d["outcome"]["skew_severe"] = None          # a one-bit outcome statistic over fewer than small_cell_n units
        for c in d["columns"]:
            if c["numeric"] is not None:
                c["numeric"] = None if c["n_non_null"] < rules.small_cell_n else {**c["numeric"], "min": None, "max": None}
            if c["name"] in flagged:
                c["name"] = f"col_{_hash8(c['name'])}"
        for part in (d["outcome"], arms, d["target"], d["time_index"], d["groups"]):
            if part is not None and part["column"] in flagged:
                part["column"] = f"col_{_hash8(part['column'])}"
        t_units = min((min(prof.n_rows, c.n_non_null) for c in prof.columns if prof.target and c.name == prof.target.column),
                      default=0)                                             # the target's own units (fail closed)
        if d["target"] is not None and min(small_units, t_units) < rules.small_cell_n:   # a pooled class share over few units
            d["target"]["class_min_share"] = None
    for key in ("n_features", "target", "time_index", "groups", "categoricals", "text"):
        if d[key] is None:
            del d[key]                                                       # an M4 profile filters to M4's bytes
    try:
        return jcs(d).decode("utf-8")
    except CanonicalizationError:
        return _NOT_A_PROFILE


def _rule_profile(text: str, source: str, policy: DataPolicy, rules: FilterSettings, show: ShowLimits | None) -> str:
    if _CLIENT_FAILURE.fullmatch(text):
        return text
    return _profile_json(text, policy, rules)


_INPUT = re.compile(r"input:([A-Za-z0-9_.]{1,64}):.+", re.DOTALL)


def _rule_input(text: str, source: str, policy: DataPolicy, rules: FilterSettings, show: ShowLimits | None) -> str:
    m = _INPUT.fullmatch(source)
    if m is None:
        return f"[withheld: egress_rule_missing:{source}]"
    if m.group(1) == "profile.json":
        return _profile_json(text, policy, rules)   # Revision 9: "as profiler.profile"
    if m.group(1) == "evidence.json" and rules.version >= 4:
        return _evidence_view(text)
    return f"[metadata only: {m.group(1)}]"


def _evidence_view(text: str) -> str:
    """FILTER_V4: the platform fields of a validated `EvidenceBundle`, never a source's text; else the named metadata text."""
    try:
        b = EvidenceBundle.model_validate(_json_loads(text))
        if any(_CONFLICT_ID.fullmatch(c.id) is None for c in b.conflicts):
            return NOT_AN_EVIDENCE_BUNDLE
        return jcs({
            "id": b.id, "coverage": b.coverage,
            "conflicts": [{"id": c.id, "items": list(c.items), "status": c.status, "default": c.default} for c in b.conflicts],
            "warnings": [{"code": w, "banner": BANNERS[w]} for w in b.warnings],
            "items": [{"id": i.id, "source_kind": i.source_kind, "quote_verified": i.quote_verified} for i in b.items],
        }).decode("utf-8")
    except (ValueError, RecursionError, CanonicalizationError):
        return NOT_AN_EVIDENCE_BUNDLE


# --- FILTER_V2 (M5a §7.7, Revision 12's M5-F rulings) ----------------------------------------------------------------------

def flagged_columns(profiles: Sequence[Any]) -> frozenset[str]:
    """The `pii`-flagged column names of the `DataProfile` s (mappings or JSON texts; one that does not validate flags none)."""
    return frozenset(c.name for p in filter(None, map(_as_profile, profiles)) for c in p.columns if c.pii)


def flagged_labels(profiles: Sequence[Any]) -> frozenset[str]:
    """The `arms.counts` keys of every arm column whose `pii` is not empty: the labels `_profile_json` hashes."""
    out: set[str] = set()
    for p in filter(None, map(_as_profile, profiles)):
        if p.arms is not None and any(c.pii for c in p.columns if c.name == p.arms.column):
            out.update(p.arms.counts)
    return frozenset(out)


class _Fixed(str):
    """A rule's fixed text (as opposed to a JSON value, which may itself be a str)."""


_KEY = re.compile(r"[a-z][a-z_]{0,63}")


class _Collision(Exception):
    """A rebuilt key equal to `_withheld` or to an earlier key of its object: the top-level member that holds it is dropped."""


def _scrub_tree(v: Any, secrets: Mapping[str, str] | None = None, keys: bool = True) -> Any:
    """`scrub_text` on every string and, when `keys`, every key (ruling 9; keys that scrub alike merge, the later winning).
    The secrets are read once per call. The result rule passes keys=False and `_rekey` scrubs each key itself: a key that
    changes under `scrub_text` becomes `k<i>`, so two such keys stay two members (a collision is counted, never merged)."""
    secrets = secret_values() if secrets is None else secrets
    if isinstance(v, str):
        return scrub_text(v, secrets)
    if isinstance(v, dict):
        return {(scrub_text(k, secrets) if keys else k): _scrub_tree(x, secrets, keys) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub_tree(x, secrets, keys) for x in v]
    return v


def _parse_scrubbed(text: str, secrets: Mapping[str, str], keys: bool = True) -> tuple[bool, Any]:
    """(ok, the scrubbed parsed value); not ok on any parse failure, or when `jcs` of the whole refuses it (ruling 10)."""
    try:
        value = _json_loads(text)
        jcs(value)
        nfc(value)                                # keys equal after NFC, lone surrogates: a CanonicalizationError
        return True, _scrub_tree(value, secrets, keys)
    except (ValueError, RecursionError, CanonicalizationError):
        return False, None


def _rekey(key: str, i: int, redacted: bool, flagged: frozenset[str], labels: frozenset[str],
           secrets: Mapping[str, str]) -> str:
    if scrub_text(key, secrets) != key:                  # ruling 9: a key holding a secret is never shown, nor is its hash
        return f"k{i}"
    if key in flagged and redacted:
        return f"col_{_hash8(key)}"
    if key in flagged:
        return key
    if key in labels:
        return f"lab_{_hash8(key)}"
    return key if _KEY.fullmatch(key) else f"k{i}"


def _walk(v: Any, redacted: bool, flagged: frozenset[str], labels: frozenset[str], cap: int | None,
          secrets: Mapping[str, str]) -> Json:
    """Rulings 3, 6 and 7 below the top level: strings and flagged values are "<value>", keys are rebuilt, arrays are capped."""
    if isinstance(v, str):
        return "<value>"
    if isinstance(v, dict):
        out: dict[str, Json] = {}
        for i, (k, x) in enumerate(v.items(), 1):
            nk = _rekey(k, i, redacted, flagged, labels, secrets)
            if nk == "_withheld" or nk in out:
                raise _Collision
            out[nk] = "<value>" if k in flagged else _walk(x, redacted, flagged, labels, cap, secrets)
        return out
    if isinstance(v, list):
        items = [_walk(x, redacted, flagged, labels, cap, secrets) for x in (v if cap is None else v[:cap])]
        if cap is not None and len(v) > cap:
            items.append(f"[… {len(v) - cap} withheld]")
        return items
    return v


def _clen(v: Json) -> int:
    return len(jcs(v).decode("utf-8"))


def _cloud_ok_view(value: Any, rules: FilterSettings, flagged: frozenset[str], labels: frozenset[str],
                   secrets: Mapping[str, str]) -> Json:
    cap, limit = rules.cloud_ok_rows, rules.cloud_ok_chars
    if isinstance(value, list):                       # items in order; the marker is the last item
        kept: list[Json] = []
        for x in value:
            if len(kept) == cap:
                break
            try:
                kept.append(_walk(x, False, flagged, labels, cap, secrets))
            except _Collision:
                pass
        sizes = [_clen(x) for x in kept]
        pre = [0, *itertools.accumulate(sizes)]
        j = len(kept)
        def list_total(j: int) -> int:
            marker = _clen(f"[… {len(value) - j} withheld]") + 1 if len(value) > j else 0
            return 2 + pre[j] + (j - 1) + marker
        while j > 0 and list_total(j) > limit:
            j -= 1
        return [*kept[:j], f"[… {len(value) - j} withheld]"] if len(value) > j else kept[:j]
    if not isinstance(value, dict):
        return _walk(value, False, flagged, labels, cap, secrets)
    members: dict[str, Json] = {}
    dropped = 0
    for i, (k, x) in enumerate(value.items(), 1):
        nk = _rekey(k, i, False, flagged, labels, secrets)
        try:
            if nk == "_withheld" or nk in members:
                raise _Collision
            members[nk] = "<value>" if k in flagged else _walk(x, False, flagged, labels, cap, secrets)
        except _Collision:
            dropped += 1
    order = sorted(members, key=lambda k: k.encode("utf-16-be"))
    sizes = [_clen({k: members[k]}) - 2 for k in order]     # a member's characters without the braces
    pre = [0, *itertools.accumulate(sizes)]
    j = len(order)

    def total(j: int) -> int:                                # the output's length with the first j members and the marker
        w = len(order) - j + dropped
        return 2 + pre[j] + max(j - 1, 0) + ((_clen({"_withheld": f"[… {w} withheld]"}) - 2 + (j > 0)) if w else 0)
    while j > 0 and total(j) > limit:
        j -= 1
    out = {k: members[k] for k in order[:j]}
    if len(order) - j + dropped:
        out["_withheld"] = f"[… {len(order) - j + dropped} withheld]"
    return out


def _redacted_view(value: Any, rules: FilterSettings, producer: Any, flagged: frozenset[str],
                   labels: frozenset[str], secrets: Mapping[str, str]) -> Json | _Fixed:
    if not isinstance(value, dict):
        return _Fixed(_NOT_JSON)
    max_n = None if producer is None else _max_n(producer)
    if not _is_int(max_n) or max_n < rules.small_cell_n:           # a blind producer: nothing of it is shown (ruling 5)
        return {"_withheld": _WITHHELD_REDACTED}
    limits = show_limits("redacted", rules, max_n=max_n)
    rows_left, chars_left = rules.show_max_rows, rules.cloud_ok_chars
    out: dict[str, Json] = {}
    dropped = False
    for k, x in value.items():
        if k in flagged or not aggregate_ok(x, limits):
            dropped = True
            continue
        nk = _rekey(k, len(out) + 1, True, flagged, labels, secrets)
        try:
            if nk == "_withheld" or nk in out:
                raise _Collision
            nv = _walk(x, True, flagged, labels, None, secrets)
        except _Collision:
            dropped = True
            continue
        rows, chars = max(1, _agg_size(x)[0]), _clen({nk: nv})
        if rows > rows_left or chars > chars_left:
            dropped = True
            break                                                  # this member and every later one
        rows_left, chars_left, out[nk] = rows_left - rows, chars_left - chars, nv
    if dropped:
        out["_withheld"] = _WITHHELD_REDACTED
    return out


def _platform_view(value: Any, policy: DataPolicy) -> Json | _Fixed:
    try:
        d = MethodChoice.model_validate(value).model_dump(mode="json")
    except ValueError:
        return _Fixed(_NOT_A_METHOD_CHOICE)
    if policy == "redacted":
        d["inputs"] = {k: "<value>" for k in d["inputs"]}
    return d


def _finding(message: str, policy: DataPolicy, show: ShowLimits | None) -> str | None:
    """R22.3 step 3: the code of a message in R22.2's grammar, with its aggregates when they pass (never the tail); None when the
    message is not a listed finding. Under `redacted` the counts need a `show` that is not blind and each `v` 0 or in
    [small_cell_n, max_n], else `<code> (counts withheld)`, and passing counts are shown as parsed ints (`failed=000` shows
    `failed=0`); under `cloud_ok` they pass as written."""
    m = FINDING.fullmatch(message)
    if m is None or m["code"] not in CHECK_FINDING_CODES:
        return None
    if m["aggs"] is None:
        return m["code"]
    pairs = [(k, int(v)) for k, v in (a.split("=") for a in m["aggs"].split(", "))]
    keys = [k for k, _ in pairs]
    if not set(keys) <= AGGREGATE_KEYS or len(set(keys)) != len(keys):
        return None
    if policy == "redacted":
        small, top = (show.small_cell_n, show.max_n) if show is not None else (0, None)
        if not (small > 0 and _is_int(top) and top >= small and all(v == 0 or small <= v <= top for _, v in pairs)):
            return f"{m['code']} {_COUNTS_WITHHELD}"
        return f"{m['code']} ({', '.join(f'{k}={v}' for k, v in pairs)})"     # the parsed ints: zero padding is no channel
    return f"{m['code']} ({m['aggs']})"


def _checks_view(text: str, policy: DataPolicy, secrets: Mapping[str, str], rules: FilterSettings,
                 show: ShowLimits | None) -> Json | _Fixed:
    try:
        c = CheckResult.model_validate(_scrub_tree(_json_loads(text), secrets))
        if c.status == "error" and c.message in CHECK_ERROR_CODES:
            msg = c.message
        elif rules.version >= 3 and (found := _finding(c.message, policy, show)) is not None:
            msg = found
        elif policy == "redacted":
            msg = _MSG_REDACTED
        elif c.check_id in PLATFORM_CHECK_IDS:
            msg = scrub_text(scrub_values(c.message), secrets)[:300]
        else:
            msg = _MSG_CLOUD
        out: dict[str, Json] = {"check_id": c.check_id, "status": c.status, "message": msg}
        jcs(out)
    except (ValueError, RecursionError, CanonicalizationError):
        return _Fixed(_NOT_A_CHECK_RESULT)
    return out


_JSON_KINDS = frozenset({"result.json", "spec.json", "method_choice.json"})


def _v2_kind(source: str) -> str | None:
    """`result`, `platform`, `report_model` or `checks` when `source` has a FILTER_V2 rule, else None."""
    if source == "checks.run":
        return "checks"
    m = _INPUT.fullmatch(source)
    if m is None:
        return None
    return ("result" if m.group(1) in _JSON_KINDS else "platform" if m.group(1) == "method_choice.platform"
            else "report_model" if m.group(1) == "report.model" else None)


def _v2_view(kind: str, text: str, policy: DataPolicy, rules: FilterSettings, producer: Any, flagged: frozenset[str],
             labels: frozenset[str], show: ShowLimits | None = None) -> Json | _Fixed:
    """The rule's structure under `cloud_ok` or `redacted`, or its fixed text; never raises."""
    try:
        secrets = secret_values()
        if kind == "checks":
            return _checks_view(text, policy, secrets, rules, show)
        ok, value = _parse_scrubbed(text, secrets, keys=kind == "platform")
        if not ok:
            return _Fixed(_NOT_JSON)
        if kind == "platform":
            return _platform_view(value, policy)
        if policy == "redacted":
            return _redacted_view(value, rules, producer, flagged, labels, secrets)
        return _cloud_ok_view(value, rules, flagged, labels, secrets)
    except RecursionError:
        return _Fixed(_NOT_A_CHECK_RESULT if kind == "checks" else _NOT_JSON)


Rule = Callable[[str, str, DataPolicy, FilterSettings, ShowLimits | None], str]
RULES: dict[str, Rule] = {
    "sandbox.exec": _rule_exec,
    "profiler.profile": _rule_profile,
    "artifact.read": lambda text, source, policy, rules, show: _ARTIFACT_READ,
    "input:": _rule_input,                                              # by prefix: input:<kind>:<name>
}


class DataPolicyFilter:
    """`engine.runtime.EgressFilter` (M3b §6.1) with §6.3's rules and, from FILTER_V2, M5a §7.7's, and from FILTER_V3, M6 §10.4's
    and M5a Revision 22's, and from FILTER_V4, the evidence.json view (M6 §10.4); see the module docstring."""

    def __init__(self, rules: FilterSettings = FILTER_V4) -> None:
        self.rules = rules

    def _kind(self, source: str) -> str | None:
        if self.rules.version >= 3 and source == "evidence.lookup":
            return "evidence"
        return _v2_kind(source) if self.rules.version >= 2 else None

    def filtered_json(self, text: str, *, data_policy: DataPolicy, source: str, producer: ShowLimits | None = None,
                      flagged: frozenset[str] = frozenset(), flagged_labels: frozenset[str] = frozenset()) -> Json | None:
        """The structure a locator reads (ruling 8): what `filter_text` serialises. None where the rule gives a fixed text, for
        a source without a JSON rule, and under FILTER_V1; under `local_only` the parsed value, every string and key scrubbed."""
        kind = self._kind(source)
        if kind in (None, "report_model", "checks", "evidence"):
            return None
        if data_policy == "local_only":
            ok, value = _parse_scrubbed(text, secret_values())
            return value if ok else None
        view = _v2_view(kind, text, data_policy, self.rules, producer, flagged, flagged_labels)
        return None if isinstance(view, _Fixed) else view

    def filter_text(self, text: str, *, data_policy: DataPolicy, source: str, show: ShowLimits | None = None,
                    producer: ShowLimits | None = None, flagged: frozenset[str] = frozenset(),
                    flagged_labels: frozenset[str] = frozenset()) -> str:
        kind = self._kind(source)
        if kind is not None:
            if data_policy == "local_only" or kind in ("report_model", "evidence"):
                return scrub_text(text)
            view = _v2_view(kind, text, data_policy, self.rules, producer, flagged, flagged_labels, show)
            try:
                return scrub_text(view if isinstance(view, _Fixed) else jcs(view).decode("utf-8"))
            except (RecursionError, CanonicalizationError):
                return _NOT_A_CHECK_RESULT if kind == "checks" else _NOT_JSON
        rule = RULES["input:"] if _INPUT.fullmatch(source) else (None if source == "input:" else RULES.get(source))
        if rule is None:
            return scrub_text(f"[withheld: egress_rule_missing:{source}]")
        if data_policy == "local_only":
            return scrub_text(text)
        return scrub_text(rule(text, source, data_policy, self.rules, show))
