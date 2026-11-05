"""The condition grammar of the Plan IR (docs/contracts/M1.md section 2.6).

Contract:
- A condition is text that `parse` turns into an AST (`Cond`, defined in `ir.py` and re-exported here); it is never evaluated
  as code. The grammar is COOKBOOKS 3.2 (`skills/_shared/condition.py` implements it) plus three extensions: a leading `$` on a
  path (dropped from the AST), `true` / `false` as a whole condition (`CondConst`), and `inf` as a range bound only.
- `render(cond)` is the canonical text, and `parse(render(c)) == c` for every valid `Cond`.
- `evaluate(cond, inputs)` is total: it never raises on data. A missing path makes every comparison, `in`, `not in` and range
  test false, `exists` false and `is null` true; ordering and ranges need numbers on both sides (a bool is not a number, NaN is
  not a number); `==` compares numbers within `math.isclose(rel_tol=1e-9, abs_tol=1e-9)`, bools only with bools.
- `parse` raises `ConditionSyntaxError` with the character offset of the first token that cannot continue the condition (the end
  of the text when the input ended, the opening bracket of a range that is empty, the first character that starts no token, the
  `not` or `(` that opens the level beyond `MAX_NESTING`). Lexing is ASCII only. At most `MAX_NESTING` `not`s and parentheses may
  be open at once: a parsed condition goes into a plan that must be hashed, keyed and stored, and pydantic's serialiser gives up
  (with an untyped error) at a depth far below the interpreter's recursion limit.

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, NoReturn

from .ir import (
    KEYWORDS,
    Cond,
    CondBool,
    CondCmp,
    CondConst,
    CondIn,
    CondLiteral,
    CondNot,
    CondPath,
    CondRange,
    FiniteFloat,
    Json,
)

__all__ = [
    "CHECK_ROOTS", "KEYWORDS", "MAX_NESTING", "ROOTS", "Cond", "CondBool", "CondCmp", "CondConst", "CondIn", "CondLiteral",
    "CondNot", "CondPath", "CondRange", "ConditionSyntaxError", "FiniteFloat", "evaluate", "parse", "paths", "render",
    "validate_roots",
]

ROOTS: tuple[str, ...] = ("profile", "params", "goal", "prefs", "data", "design", "task", "workload", "deploy", "ops", "run",
                          "steps", "inputs")                       # the reference's roots + "steps" and "inputs" (late-bound)
CHECK_ROOTS: tuple[str, ...] = ROOTS + ("artifact", "args")        # a skill check's skip_when (skills/*/checks/checks.yaml)
# `not`s and parentheses open at once. Measured with pydantic 2.14.2, a plan serialises with 97 nested `not`, 48 nested and/or
# groups (its JSON writer, model_dump_json, stops at half the depth of its dict writer) and 32 pairs of `not (... and/or ...)`.
# The cap counts all kinds together, so 32 stays at least 1.5 times inside the worst shape; no shipped condition nests past
# three. The tests build each shape at the cap and push it through plan_digest, step_key and model_dump_json.
MAX_NESTING = 32


class ConditionSyntaxError(ValueError):
    """The text is not a condition; `position` is the character offset of the offending token."""

    def __init__(self, message: str, position: int) -> None:
        super().__init__(message, position)
        self.position = position

    def __str__(self) -> str:
        return f"{self.args[0]} (at character {self.position})"


# --- lexing ----------------------------------------------------------------------------------------------------------------

_SPACE = re.compile(r"\s*", re.ASCII)
_SURROGATE = re.compile("[\ud800-\udfff]")
_TOKEN = re.compile(r"""
    (?P<num>-?(?:\d+(?:\.\d+)?|\.\d+)\b)
  | (?P<ninf>-inf\b)
  | (?P<str>'[^']*'|"[^"]*")
  | (?P<op>==|!=|<=|>=|<|>)
  | (?P<punct>[(){}\[\],])
  | (?P<word>\$?[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
""", re.VERBOSE | re.ASCII)

Token = tuple[str, str, int]                                       # (kind, text, character offset)


def _tokenize(text: str) -> list[Token]:
    """Tokens ending with an `end` token at len(text). A character that starts no token becomes a `bad` token (nothing in the
    grammar accepts it, so the parser reports the first of any earlier error and this character) and ends the list."""
    tokens: list[Token] = []
    pos = 0
    while True:
        pos = _SPACE.match(text, pos).end()
        if pos >= len(text):
            tokens.append(("end", "", len(text)))
            return tokens
        match = _TOKEN.match(text, pos)
        if match is None:
            tokens.append(("bad", text[pos], pos))
            tokens.append(("end", "", len(text)))
            return tokens
        kind = match.lastgroup
        value = match.group()
        tokens.append(("kw" if kind == "word" and value in KEYWORDS else kind, value, pos))
        pos = match.end()


# --- parsing ---------------------------------------------------------------------------------------------------------------

class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens = _tokenize(text)
        self.i = 0
        self.depth = 0                                             # `not`s and parentheses open at this point

    @property
    def here(self) -> Token:
        return self.tokens[self.i]

    def enter(self, position: int) -> None:
        """Open one more level at `position`, the offset of its `not` or `(`; `depth` is lowered again when the level closes."""
        if self.depth == MAX_NESTING:
            raise ConditionSyntaxError(f"the condition is nested more than {MAX_NESTING} levels deep", position)
        self.depth += 1

    def fail(self, expected: str) -> NoReturn:
        kind, value, pos = self.here
        raise ConditionSyntaxError(f"expected {expected}, found {'the end of the text' if kind == 'end' else repr(value)}", pos)

    def eat(self, kind: str, value: str) -> bool:
        if self.here[0] == kind and self.here[1] == value:
            self.i += 1
            return True
        return False

    def condition(self) -> Cond:
        node = self.or_expr()
        if self.here[0] != "end":
            self.fail("'and', 'or' or the end of the condition")
        return node

    def or_expr(self) -> Cond:
        args = [self.and_expr()]
        while self.eat("kw", "or"):
            args.append(self.and_expr())
        return args[0] if len(args) == 1 else CondBool(op="or", args=tuple(args))

    def and_expr(self) -> Cond:
        args = [self.unary()]
        while self.eat("kw", "and"):
            args.append(self.unary())
        return args[0] if len(args) == 1 else CondBool(op="and", args=tuple(args))

    def unary(self) -> Cond:
        position = self.here[2]
        if self.eat("kw", "not"):
            self.enter(position)
            node = CondNot(op="not", arg=self.unary())
            self.depth -= 1
            return node
        return self.primary()

    def primary(self) -> Cond:
        position = self.here[2]
        if self.eat("punct", "("):
            self.enter(position)
            node = self.or_expr()
            if not self.eat("punct", ")"):
                self.fail("')'")
            self.depth -= 1
            return node
        for word in ("true", "false"):
            if self.eat("kw", word):
                return CondConst(op="const", value=word == "true")
        return self.predicate()

    def predicate(self) -> Cond:
        kind, word, pos = self.here
        if kind != "word":
            self.fail("a path")
        path = word.removeprefix("$")
        if path in KEYWORDS:                                       # only `$true`, `$in`, ...: a bare keyword is not a word token
            raise ConditionSyntaxError(f"{path!r} is a keyword, not a path", pos)
        self.i += 1
        kind, op, _ = self.here
        if kind == "op":
            self.i += 1
            return CondCmp(op=op, path=path, value=self.literal())
        if self.eat("kw", "not"):
            if not self.eat("kw", "in"):
                self.fail("'in'")
            return self.membership(path, negate=True)
        if self.eat("kw", "in"):
            return self.membership(path, negate=False)
        if self.eat("kw", "exists"):
            return CondPath(op="exists", path=path)
        if self.eat("kw", "is"):
            negate = self.eat("kw", "not")
            if not self.eat("kw", "null"):
                self.fail("'null'")
            return CondPath(op="is_not_null" if negate else "is_null", path=path)
        self.fail("a comparison, 'in', 'not in', 'exists' or 'is'")

    def membership(self, path: str, *, negate: bool) -> Cond:
        if self.eat("punct", "{"):
            values = [self.literal()]
            while self.eat("punct", ","):
                values.append(self.literal())
            if not self.eat("punct", "}"):
                self.fail("',' or '}'")
            return CondIn(op="not_in" if negate else "in", path=path, values=tuple(values))
        kind, bracket, opening = self.here
        if kind == "punct" and bracket in ("[", "("):
            self.i += 1
            lo = self.bound()
            if not self.eat("punct", ","):
                self.fail("','")
            hi = self.bound()
            closing = self.here[1]
            if self.here[0] != "punct" or closing not in ("]", ")"):
                self.fail("']' or ')'")
            self.i += 1
            if lo == math.inf or hi == -math.inf or lo > hi:
                raise ConditionSyntaxError("the range is empty", opening)
            return CondRange(op="not_in_range" if negate else "in_range", path=path,
                             lo=None if lo == -math.inf else lo, hi=None if hi == math.inf else hi,
                             lo_inc=bracket == "[" and lo != -math.inf, hi_inc=closing == "]" and hi != math.inf)
        self.fail("a set {...} or a range [lo, hi]")

    def number(self) -> float:
        value = float(self.here[1])
        if not math.isfinite(value):
            raise ConditionSyntaxError("a number must be finite", self.here[2])
        self.i += 1
        return value

    def bound(self) -> float:
        kind, text, _ = self.here
        if kind == "num":
            return self.number()
        if kind == "ninf" or (kind == "word" and text == "inf"):
            self.i += 1
            return -math.inf if kind == "ninf" else math.inf
        self.fail("a number or inf")

    def literal(self) -> CondLiteral:
        kind, text, _ = self.here
        if kind == "num":
            return self.number()
        if kind == "str":
            self.i += 1
            return text[1:-1]
        if kind == "kw" and text in ("true", "false", "null"):
            self.i += 1
            return {"true": True, "false": False, "null": None}[text]
        self.fail("a literal")


def parse(text: str) -> Cond:
    """Text to AST. Raises `ConditionSyntaxError`; never checks roots."""
    if lone := _SURROGATE.search(text):
        raise ConditionSyntaxError("a lone surrogate", lone.start())
    return _Parser(text).condition()


# --- rendering -------------------------------------------------------------------------------------------------------------

def _number(x: float) -> str:
    return format(Decimal(repr(x)), "f")                           # plain decimal: the grammar has no exponent


def _literal(value: CondLiteral) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"' if "'" in value else f"'{value}'"
    return _number(value)


def render(cond: Cond) -> str:
    """The canonical text of `cond`: `parse(render(cond)) == cond`."""
    if isinstance(cond, CondBool):
        return f" {cond.op} ".join(f"({render(a)})" if isinstance(a, CondBool) else render(a) for a in cond.args)
    if isinstance(cond, CondNot):
        return f"not ({render(cond.arg)})" if isinstance(cond.arg, CondBool) else f"not {render(cond.arg)}"
    if isinstance(cond, CondConst):
        return "true" if cond.value else "false"
    if isinstance(cond, CondPath):
        return f"{cond.path} " + {"exists": "exists", "is_null": "is null", "is_not_null": "is not null"}[cond.op]
    if isinstance(cond, CondCmp):
        return f"{cond.path} {cond.op} {_literal(cond.value)}"
    word = "not in" if cond.op in ("not_in", "not_in_range") else "in"
    if isinstance(cond, CondIn):
        return f"{cond.path} {word} {{{', '.join(_literal(v) for v in cond.values)}}}"
    lo = "-inf" if cond.lo is None else _number(cond.lo)
    hi = "inf" if cond.hi is None else _number(cond.hi)
    return f"{cond.path} {word} {'[' if cond.lo_inc else '('}{lo}, {hi}{']' if cond.hi_inc else ')'}"


# --- paths and roots -------------------------------------------------------------------------------------------------------

def paths(cond: Cond) -> tuple[str, ...]:
    """Every path `cond` reads, in order of first appearance."""
    found: dict[str, None] = {}

    def walk(node: Cond) -> None:
        if isinstance(node, CondBool):
            for arg in node.args:
                walk(arg)
        elif isinstance(node, CondNot):
            walk(node.arg)
        elif not isinstance(node, CondConst):
            found.setdefault(node.path)

    walk(cond)
    return tuple(found)


def validate_roots(cond: Cond, roots: tuple[str, ...] = ROOTS) -> tuple[str, ...]:
    """The paths whose first segment is not one of `roots`."""
    return tuple(p for p in paths(cond) if p.split(".")[0] not in roots)


# --- evaluation ------------------------------------------------------------------------------------------------------------

def _get(inputs: Any, path: str) -> tuple[bool, Any]:
    node = inputs
    for part in path.split("."):
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and not (isinstance(x, float) and math.isnan(x))


def _float(x: int | float) -> float:
    try:
        return float(x)
    except OverflowError:                                          # an int beyond the float range orders like an infinity
        return math.inf if x > 0 else -math.inf


def _equal(a: Any, b: Any) -> bool:
    if _is_number(a) and _is_number(b):
        return math.isclose(_float(a), _float(b), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def evaluate(cond: Cond, inputs: Mapping[str, Json]) -> bool:
    """Walk `cond` over `inputs`. Total: a missing path or a value of the wrong type makes a test false, never an error."""
    if isinstance(cond, CondConst):
        return cond.value
    if isinstance(cond, CondBool):
        return all(evaluate(a, inputs) for a in cond.args) if cond.op == "and" else any(evaluate(a, inputs) for a in cond.args)
    if isinstance(cond, CondNot):
        return not evaluate(cond.arg, inputs)
    present, x = _get(inputs, cond.path)
    op = cond.op
    if op == "exists":
        return present
    if op == "is_null":
        return not present or x is None
    if op == "is_not_null":
        return present and x is not None
    if not present:
        return False
    if isinstance(cond, CondCmp):
        if op == "==":
            return _equal(x, cond.value)
        if op == "!=":
            return not _equal(x, cond.value)
        if not _is_number(x) or not _is_number(cond.value):
            return False
        a, b = _float(x), cond.value
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    if isinstance(cond, CondIn):
        hit = any(_equal(x, v) for v in cond.values)
        return hit if op == "in" else not hit
    if not _is_number(x):                                          # CondRange
        return False
    a = _float(x)
    lo, hi = -math.inf if cond.lo is None else cond.lo, math.inf if cond.hi is None else cond.hi
    inside = (a >= lo if cond.lo_inc else a > lo) and (a <= hi if cond.hi_inc else a < hi)
    return inside if op == "in_range" else not inside
