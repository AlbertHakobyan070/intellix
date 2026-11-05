"""Content text, the YAML subset and the `$` grammar (docs/contracts/M3a.md sections 2.1-2.3; M3a-D3, D4, D7).

Contract:
- `ContentIssue` is one thing wrong with a content file (code L001-L014, a POSIX path relative to the content root, a 1-based
  line and column when known). `ContentError` carries >= 1 issues, sorted by (path, line, column, code, message), no duplicates.
- `normalise_text` is the one door every content file goes through before it is parsed or hashed: strict UTF-8, no BOM, CRLF
  becomes LF, a lone CR is an error, and with `require_nfc` text that is not NFC is an error. It reports; it never repairs (NFC
  included), so what is hashed is what the author wrote, up to line ends.
- `load_yaml` reads the YAML subset: YAML 1.2 core scalars only (`yes`, `on`, dates, `0x1F`, `.inf` stay strings), no tags,
  anchors or aliases, string keys that are unique, ints within I-JSON and finite floats. It returns plain
  dict/list/str/int/float/bool/None and a `LineMap`: the file line where each entry starts (a mapping entry starts at its key).
  `parse_yaml` returns the same marks with their columns, which is what the cookbook and pack loaders report.
- The `$` grammar: `classify` sorts a string into a whole reference, compile-time arithmetic, an interpolated string or a
  literal, and refuses a `$` that starts no reference; `check_place` says whether a form may stand in a place. The loader uses
  these two. `resolve_arithmetic` and `interpolate` substitute params; M3-2 (the compiler) uses them for params, budgets,
  arguments and titles. Arithmetic runs in `decimal` with its own context (prec 28), never the global one.

Pure: no I/O, no clock, no randomness, no environment."""
from __future__ import annotations

import decimal
import hashlib
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

import yaml
from pydantic import Field, ValidationError

from .canonical import MAX_SAFE_INT, jcs, round_computed
from .ir import Frozen, Json

__all__ = [
    "NUMBER", "PARAMREF", "REF", "REF_ROOTS", "TEXT_SUFFIXES", "ArithmeticFailure", "ContentError", "ContentIssue", "DollarError",
    "Form", "LineMap", "Marks", "Place", "SubstitutionError", "check_place", "classify", "content_sha256", "interpolate",
    "issue_at", "load_yaml", "nearest", "new_issue", "normalise_text", "parse_yaml", "pydantic_issues", "resolve_arithmetic",
    "sha256_hex",
]

# --- issues (section 2.1) ----------------------------------------------------------------------------------------------------


class ContentIssue(Frozen):
    code: Annotated[str, Field(pattern=r"^L[0-9]{3}$")]
    path: str                                           # POSIX, relative to the content root
    line: Annotated[int, Field(ge=1)] | None = None     # 1-based line in that file
    column: Annotated[int, Field(ge=1)] | None = None   # 1-based
    message: str


def describe(issue: ContentIssue) -> str:
    """`path:line:column: code message`; an issue without a line is `path: code message`."""
    place = issue.path
    if issue.line is not None:
        place += f":{issue.line}" + (f":{issue.column}" if issue.column is not None else "")
    return f"{place}: {issue.code} {issue.message}"


def _order(issue: ContentIssue) -> tuple[str, int, int, str, str]:
    return issue.path, issue.line or 0, issue.column or 0, issue.code, issue.message


class ContentError(ValueError):
    """One or more content files that cannot be loaded. `issues` is never empty and is sorted."""

    issues: tuple[ContentIssue, ...]

    def __init__(self, issues: Iterable[ContentIssue]) -> None:
        unique = sorted(set(issues), key=_order)
        if not unique:
            raise ValueError("a ContentError holds at least one issue")
        self.issues = tuple(unique)
        super().__init__("\n".join(describe(i) for i in unique))

    def __reduce__(self) -> tuple[type[ContentError], tuple[tuple[ContentIssue, ...]]]:
        return ContentError, (self.issues,)


def new_issue(code: str, path: str, message: str, line: int | None = None, column: int | None = None) -> ContentIssue:
    return ContentIssue(code=code, path=path, line=line, column=column, message=message)


# --- 2.1 text normalisation --------------------------------------------------------------------------------------------------


def _position(text: str, index: int) -> tuple[int, int]:
    """The 1-based (line, column) of the character at `index`."""
    return text.count("\n", 0, index) + 1, index - (text.rfind("\n", 0, index) + 1) + 1


def normalise_text(data: bytes, *, path: str, require_nfc: bool) -> str:
    """Strict UTF-8 without a BOM, CRLF as LF; a lone CR is an error and, with `require_nfc`, so is text that is not NFC.

    Raises `ContentError` (L001), reporting the position of the first offence of each kind. The text is not normalised: NFC is
    required, not applied."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        start = error.start
        line = data.count(b"\n", 0, start) + 1
        column = start - (data.rfind(b"\n", 0, start) + 1) + 1               # a byte column: the sequence has no characters
        raise ContentError([new_issue("L001", path, f"not valid UTF-8 ({error.reason})", line, column)]) from None
    issues: list[ContentIssue] = []
    if text.startswith("﻿"):
        issues.append(new_issue("L001", path, "a UTF-8 byte order mark is not allowed", 1, 1))
    text = text.replace("\r\n", "\n")
    if "\r" in text:
        line, column = _position(text, text.index("\r"))
        issues.append(new_issue("L001", path, "a carriage return that is not part of a CRLF line end", line, column))
    if require_nfc:
        for number, line_text in enumerate(text.split("\n"), start=1):
            if not unicodedata.is_normalized("NFC", line_text):
                lo, hi = 0, len(line_text)          # line_text[:lo] is NFC, line_text[:hi] is not
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    if unicodedata.is_normalized("NFC", line_text[:mid]):
                        lo = mid
                    else:
                        hi = mid
                column = hi
                issues.append(new_issue("L001", path, "the text is not in Unicode normalisation form NFC", number, column))
                break
    if issues:
        raise ContentError(issues)
    return text


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


TEXT_SUFFIXES = frozenset({".csv", ".json", ".md", ".mustache", ".py", ".r", ".rmd", ".sql", ".toml", ".txt", ".yaml", ".yml"})


def content_sha256(data: bytes, *, path: str, require_nfc: bool = False) -> str:
    """sha256 of a pack file: of the normalised UTF-8 text when its lower-case suffix is a text suffix, else of the raw bytes."""
    dot = path.rfind(".")
    if dot > path.rfind("/") + 1 and path[dot:].lower() in TEXT_SUFFIXES:
        return sha256_hex(normalise_text(data, path=path, require_nfc=require_nfc).encode("utf-8"))
    return sha256_hex(data)


# --- 2.2 the YAML subset -----------------------------------------------------------------------------------------------------

Key = tuple[str | int, ...]
LineMap = dict[Key, int]                                # JSON path of a node -> 1-based file line where the node starts
Marks = dict[Key, tuple[int, int]]                      # the same with the 1-based column: (line, column)

_NULL, _BOOL, _INT, _FLOAT, _STR = (f"tag:yaml.org,2002:{name}" for name in ("null", "bool", "int", "float", "str"))
_MAPPING, _SEQUENCE = "tag:yaml.org,2002:map", "tag:yaml.org,2002:seq"


MAX_DEPTH = 32                                          # collections nest at most this deep, the root being depth 1 (M3a-D49)


def _to_int(text: str) -> int:
    """The int of `[-+]?[0-9]+`. Leading zeros are decimal (010 is 10) and dropped first, so CPython's digit cap never bites."""
    value = int(text.lstrip("+-").lstrip("0") or "0")
    return -value if text.startswith("-") else value


class _TooDeep(Exception):
    """A collection at depth 33, found while composing; `mark` is where it starts."""

    def __init__(self, mark: yaml.Mark) -> None:
        super().__init__(mark)
        self.mark = mark


def _construct_int(loader: yaml.SafeLoader, node: yaml.Node) -> int:
    return _to_int(loader.construct_scalar(node))


def _construct_float(loader: yaml.SafeLoader, node: yaml.Node) -> float:
    return float(loader.construct_scalar(node))


class _Loader(yaml.SafeLoader):
    # A fresh table of implicit resolvers, in this order, so that a scalar that matches int and float is an int. PyYAML's own
    # table would also resolve timestamps, merge keys and yes/no/on/off.
    yaml_implicit_resolvers: dict = {}

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.flags: list[tuple[str, yaml.Mark]] = []    # L003 found while composing: (message, where)
        self.depth = 0

    def compose_node(self, parent, index):              # tags, anchors, aliases are refused; composing goes on without them
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            self.get_event()
            self.flags.append(("an alias is not allowed", event.start_mark))
            return yaml.ScalarNode(_NULL, "", event.start_mark, event.end_mark)
        if event.anchor is not None:
            self.flags.append(("an anchor is not allowed", event.start_mark))
            event.anchor = None
        if event.tag is not None:
            self.flags.append(("an explicit tag is not allowed", event.start_mark))
            event.tag = None
        if not isinstance(event, yaml.CollectionStartEvent):
            return super().compose_node(parent, index)
        if self.depth == MAX_DEPTH:
            raise _TooDeep(event.start_mark)
        self.depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1


for _tag, _pattern, _first in (
    (_NULL, r"(?:~|null|Null|NULL|)", ["~", "n", "N", ""]),
    (_BOOL, r"(?:true|True|TRUE|false|False|FALSE)", list("tTfF")),
    (_INT, r"[-+]?[0-9]+", list("-+0123456789")),
    (_FLOAT, r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?", list("-+0123456789.")),
):
    _Loader.add_implicit_resolver(_tag, re.compile(rf"\A{_pattern}\Z"), _first)
_Loader.add_constructor(_INT, _construct_int)
_Loader.add_constructor(_FLOAT, _construct_float)


def _mark(text: str, mark: yaml.Mark, first_line: int) -> tuple[int, int]:
    """The file (line, column) of a mark. Only a newline ends a line: PyYAML also counts U+0085, U+2028 and U+2029, so its own
    `line` and `column` are not used, only the character index."""
    line, column = _position(text, mark.index)
    return line + first_line - 1, column


def _describe_key(node: yaml.Node) -> str:
    if isinstance(node, yaml.ScalarNode):
        return {_NULL: "null", _BOOL: "a boolean", _INT: "an integer", _FLOAT: "a float"}.get(node.tag, node.tag)
    return "a collection"


def _lone_surrogate(text: str) -> bool:
    """True when `text` has no UTF-8 form: a `\\ud800` escape makes one, and canonical JSON refuses it."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _check_nodes(root: yaml.Node, text: str, first_line: int) -> tuple[Marks, list[tuple[str, tuple[int, int]]]]:
    """The marks of every node by JSON path, and the L003 problems of the composed tree: keys, strings, ints and floats."""
    def at(mark: yaml.Mark) -> tuple[int, int]:
        return _mark(text, mark, first_line)

    marks: Marks = {(): at(root.start_mark)}
    problems: list[tuple[str, tuple[int, int]]] = []

    def visit(node: yaml.Node, path: Key) -> None:
        if isinstance(node, yaml.MappingNode):
            seen: dict[str, int] = {}
            for key_node, value_node in node.value:
                where = at(key_node.start_mark)
                if not (isinstance(key_node, yaml.ScalarNode) and key_node.tag == _STR):
                    problems.append((f"a key must be a string, found {_describe_key(key_node)}", where))
                    visit(value_node, (*path, "<key>"))
                    continue
                key = key_node.value
                if _lone_surrogate(key):
                    problems.append(("a key holds a lone surrogate, which has no UTF-8 form", where))
                if key in seen:
                    problems.append((f"duplicate key {key!r} (first at line {seen[key]})", where))
                else:
                    seen[key] = where[0]
                    marks[(*path, key)] = where
                visit(value_node, (*path, key))
        elif isinstance(node, yaml.SequenceNode):
            for index, item in enumerate(node.value):
                marks[(*path, index)] = at(item.start_mark)
                visit(item, (*path, index))
        elif node.tag == _INT:
            digits = node.value.lstrip("+-").lstrip("0")
            if len(digits) > 16 or abs(_to_int(node.value)) > MAX_SAFE_INT:
                message = f"the integer {node.value[:40]} is beyond 2**53 - 1 in absolute value"
                problems.append((message, at(node.start_mark)))
        elif node.tag == _FLOAT and not math.isfinite(float(node.value)):
            problems.append((f"the float {node.value} is not finite", at(node.start_mark)))
        elif node.tag == _STR and _lone_surrogate(node.value):
            problems.append(("a string holds a lone surrogate, which has no UTF-8 form", at(node.start_mark)))

    visit(root, ())
    return marks, problems


def parse_yaml(text: str, *, path: str, first_line: int) -> tuple[Json, Marks]:
    """`load_yaml` with the column of each mark: (line, column), both 1-based.

    Raises `ContentError`: L002 for YAML syntax (at the parser's mark), L003 for what the subset refuses (every offence found is
    reported), L004 when the root is not a mapping."""
    try:
        loader = _Loader(text)
    except yaml.reader.ReaderError as error:                # PyYAML refuses control characters when it reads the text
        line, column = _position(text, error.position)
        message = "YAML cannot read this character: it is not printable"
        raise ContentError([new_issue("L002", path, message, line + first_line - 1, column)]) from None
    try:
        root = loader.get_single_node()
        if root is None:
            raise ContentError([new_issue("L004", path, "the document is empty: a mapping is required", first_line, 1)])
        marks, problems = _check_nodes(root, text, first_line)
        problems = [(message, _mark(text, mark, first_line)) for message, mark in loader.flags] + problems
        issues = [new_issue("L003", path, message, *where) for message, where in problems]
        if not isinstance(root, yaml.MappingNode):
            issues.append(new_issue("L004", path, "the root must be a mapping", *marks[()]))
        if issues:
            raise ContentError(issues)
        return loader.construct_document(root), marks
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        detail = ", ".join(part for part in (error.context, error.problem) if part)
        where = _mark(text, mark, first_line) if mark is not None else (None, None)
        raise ContentError([new_issue("L002", path, f"YAML syntax: {detail}", *where)]) from None
    except yaml.YAMLError as error:
        raise ContentError([new_issue("L002", path, f"YAML syntax: {error}", first_line)]) from None
    except _TooDeep as error:
        message = f"a collection is nested more than {MAX_DEPTH} deep"
        raise ContentError([new_issue("L003", path, message, *_mark(text, error.mark, first_line))]) from None
    finally:
        loader.dispose()


def load_yaml(text: str, *, path: str, first_line: int) -> tuple[Json, LineMap]:
    """Parse `text` as the YAML subset. `first_line` is the file line of its first line (2 for front matter opened by `---`)."""
    data, marks = parse_yaml(text, path=path, first_line=first_line)
    return data, {key: line for key, (line, _) in marks.items()}


def nearest(marks: Marks, loc: Sequence[str | int]) -> tuple[int | None, int | None]:
    """The (line, column) of the node at `loc`, or of its nearest ancestor that has a mark; (None, None) when none has."""
    key = tuple(loc)
    while key not in marks:
        if not key:
            return None, None
        key = key[:-1]
    return marks[key]


def issue_at(code: str, path: str, marks: Marks, loc: Sequence[str | int], message: str) -> ContentIssue:
    """An issue at the node `loc` of a parsed document: at its nearest marked ancestor when `loc` has no mark of its own."""
    line, column = nearest(marks, loc)
    return new_issue(code, path, message, line, column)


def pydantic_issues(error: ValidationError, *, path: str, marks: Marks) -> list[ContentIssue]:
    """L004 for each error of a model: at the nearest node of its `loc`, with the `loc` and pydantic's message."""
    issues = []
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        loc = tuple(item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        where = ".".join(str(part) for part in loc)
        issues.append(new_issue("L004", path, f"{where}: {message}" if where else message, *nearest(marks, loc)))
    return issues


# --- 2.3 the $ grammar -------------------------------------------------------------------------------------------------------

REF_ROOTS = ("params", "inputs", "steps", "profile", "prereg", "project", "run")
REF = r"\$(params|inputs|steps|profile|prereg|project|run)(\.[a-z_][a-z0-9_]*)+"        # a whole string
PARAMREF = r"\$params\.[a-z][a-z0-9_]*"
NUMBER = r"-?(0|[1-9][0-9]*)(\.[0-9]+)?"

_REF = re.compile(r"\$(params|inputs|steps|profile|prereg|project|run)((?:\.[a-z_][a-z0-9_]*)+)")
_PARAMREF = re.compile(r"\$params\.([a-z][a-z0-9_]*)")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_STRAY = re.compile(r"\$[a-z_][A-Za-z0-9_.]*")


class DollarError(ValueError):
    """A `$` followed by [a-z_] that starts no reference: an unknown root, or a reference inside a longer string (L007)."""


class SubstitutionError(ValueError):
    """A `$params` reference whose param has no value."""


class ArithmeticFailure(ValueError):
    """Arithmetic whose result is not an I-JSON number: a param that is not an int or a float, or a result out of range (C008)."""


@dataclass(frozen=True)
class Form:
    kind: Literal["literal", "reference", "arithmetic", "interpolated"]
    root: str = ""                                      # reference: params, inputs, steps, profile, prereg, project or run
    path: tuple[str, ...] = ()                          # reference: the segments after the root
    params: tuple[str, ...] = ()                        # arithmetic and interpolated: the $params names in order, repeats kept


Place = Literal["param_default", "budget", "args", "prereg", "text", "literal"]
_PLACES = ("param_default", "budget", "args", "prereg", "text", "literal")


def _expression(text: str) -> list[tuple[str, str]] | None:
    """The tokens ('num' | 'param' | 'op', text) of a string that fully matches `expr`, else None. Spaces separate tokens."""
    tokens: list[tuple[str, str]] = []
    position, want_factor = 0, True
    while True:
        while position < len(text) and text[position] == " ":
            position += 1
        if position == len(text):
            return tokens if tokens and not want_factor else None
        if want_factor:
            match = _PARAMREF.match(text, position)
            if match:
                tokens.append(("param", match.group(1)))
            elif match := _NUMBER.match(text, position):
                tokens.append(("num", match.group()))
            else:
                return None
            position, want_factor = match.end(), False
        elif text[position] in "+-*":
            tokens.append(("op", text[position]))
            position, want_factor = position + 1, True
        else:
            return None


def classify(text: str) -> Form:
    """Sort `text` in order: a whole reference, arithmetic (an expression with a `$params` operand and a binary operator), an
    interpolated string (it holds a `$params` reference), a literal. `DollarError` for any other `$` before [a-z_]."""
    whole = _REF.fullmatch(text)
    if whole:
        return Form("reference", root=whole.group(1), path=tuple(whole.group(2)[1:].split(".")))
    names = tuple(match.group(1) for match in _PARAMREF.finditer(text))
    tokens = _expression(text)
    if names and tokens is not None and any(kind == "op" for kind, _ in tokens):
        return Form("arithmetic", params=names)
    stray = _STRAY.search(_PARAMREF.sub("", text))
    if stray:
        token = stray.group()
        root = token[1:].split(".")[0]
        reason = (
            "a reference must be the whole string; only `$params.<name>` may stand inside a longer string" if root in REF_ROOTS
            else f"{root!r} is not a reference root (the roots are {', '.join(REF_ROOTS)})"
        )
        raise DollarError(f"{token!r} starts no reference: {reason}")
    return Form("interpolated", params=names) if names else Form("literal")


_FORMS_OF_PLACE = {
    "param_default": ("literal",), "budget": ("literal", "arithmetic"), "args": ("literal", "interpolated", "arithmetic"),
    "prereg": ("literal", "interpolated"), "text": ("literal", "interpolated"), "literal": ("literal",),
}
_ROOTS_OF_PLACE = {
    "budget": ("params",), "args": ("params", "inputs", "steps", "profile", "prereg", "run"), "prereg": ("params", "steps"),
    "param_default": ("project",), "text": (), "literal": (),
}


def check_place(form: Form, place: Place | str) -> str | None:
    """None when `form` may stand in `place`, else why not (L007). The places are those of section 2.3's table: `param_default`, a
    step `budget` value, `args` (tool and acceptance arguments), `prereg` values, `text` (a title or a gate prompt) and `literal`
    (everything else)."""
    if place not in _PLACES:
        raise ValueError(f"unknown place {place!r}")
    if form.kind in _FORMS_OF_PLACE[place]:
        return None
    if form.kind == "reference":
        if form.root not in _ROOTS_OF_PLACE[place]:
            allowed = ", ".join(f"`${root}`" for root in _ROOTS_OF_PLACE[place]) or "none"
            return f"a `${form.root}` reference is not allowed here (a {place} takes literals and these roots: {allowed})"
        if form.root == "run" and form.path != ("seed",):
            return "`$run.seed` is the only `$run` reference"
        if form.root == "project" and len(form.path) != 1:
            return "a parameter default is a literal or a whole `$project.<field>` with one field"
        return None
    return f"{form.kind} text is not allowed here (a {place} takes {' and '.join(_FORMS_OF_PLACE[place])} strings)"


def resolve_arithmetic(text: str, params: Mapping[str, Json]) -> int | float:
    """The value of an arithmetic string with its `$params` substituted, computed in `decimal` (prec 28, an own context).

    An int when every operand is an int, else `round_computed(float(result))`. `SubstitutionError` for a missing param;
    `ArithmeticFailure` for a param that is a bool, null or anything but an int or a float, for a string that is not arithmetic,
    and for an int result beyond 2**53 - 1 or a float result that is not finite."""
    tokens = _expression(text)
    if tokens is None or not any(kind == "param" for kind, _ in tokens) or not any(kind == "op" for kind, _ in tokens):
        raise ArithmeticFailure(f"{text!r} is not an arithmetic expression")
    all_int = True
    operands: list[decimal.Decimal] = []
    for kind, value in tokens[0::2]:
        if kind == "num":
            all_int = all_int and "." not in value
            operands.append(decimal.Decimal(value))
            continue
        if value not in params:
            raise SubstitutionError(f"param {value!r} has no value")
        given = params[value]
        not_a_number = isinstance(given, bool) or not isinstance(given, int | float)
        if not_a_number or (isinstance(given, float) and not math.isfinite(given)):
            raise ArithmeticFailure(f"param {value!r} is {given!r}: arithmetic needs an int or a float")
        all_int = all_int and isinstance(given, int)
        operands.append(decimal.Decimal(repr(given)))
    context = decimal.Context(prec=28)
    try:
        total, sign, current = decimal.Decimal(0), "+", operands[0]
        for (_, operator), operand in zip(tokens[1::2], operands[1:], strict=True):
            if operator == "*":
                current = context.multiply(current, operand)
                continue
            total = context.add(total, current) if sign == "+" else context.subtract(total, current)
            sign, current = operator, operand
        total = context.add(total, current) if sign == "+" else context.subtract(total, current)
    except decimal.DecimalException as error:
        raise ArithmeticFailure(f"{text!r} cannot be computed: {error}") from error
    if all_int:
        result = int(total)
        if abs(result) > MAX_SAFE_INT:
            raise ArithmeticFailure(f"{text!r} is {total}: an int beyond 2**53 - 1 in absolute value")
        return result
    value = float(total)
    if not math.isfinite(value):
        raise ArithmeticFailure(f"{text!r} is not a finite number")
    return round_computed(value)


def interpolate(text: str, params: Mapping[str, Json]) -> str:
    """Replace each `$params.<name>` in `text` by the param's text: a string as itself, any other value as its canonical JSON.

    `SubstitutionError` for a param with no value. Nothing else in `text` is touched."""
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in params:
            raise SubstitutionError(f"param {name!r} has no value")
        value = params[name]
        return value if isinstance(value, str) else jcs(value).decode("utf-8")

    return _PARAMREF.sub(replace, text)
