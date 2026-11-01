"""Reference parser and evaluator for cookbook ``when:`` conditions (``docs/COOKBOOKS.md`` §3).

A condition is parsed into a JSON-serialisable AST that is stored in the plan
revision; the AST is walked over a nested dict of inputs. Nothing is ever
evaluated as code (no ``eval``, no attribute access, no calls).

Grammar (EBNF, the same as in COOKBOOKS.md)::

    condition  = or_expr ;
    or_expr    = and_expr , { "or" , and_expr } ;
    and_expr   = unary , { "and" , unary } ;
    unary      = "not" , unary | primary ;
    primary    = "(" , or_expr , ")" | predicate ;
    predicate  = path , ( cmp_op , literal
                        | [ "not" ] , "in" , ( set | range )
                        | "exists"
                        | "is" , [ "not" ] , "null" ) ;
    cmp_op     = "==" | "!=" | "<" | "<=" | ">" | ">=" ;
    path       = ident , { "." , ident } ;
    literal    = number | string | "true" | "false" | "null" ;
    set        = "{" , literal , { "," , literal } , "}" ;
    range      = ( "[" | "(" ) , number , "," , number , ( "]" | ")" ) ;
    number     = [ "-" ] , ( digits , [ "." , digits ] | "inf" ) ;
    string     = "'" , { any char except ' } , "'" | '"' , { any char except " } , '"' ;
    ident      = letter | "_" , { letter | digit | "_" } ;

Semantics: a missing path makes every comparison false, ``exists`` false and
``is null`` true; ``<``/``<=``/``>``/``>=`` and ranges need numbers on both sides
(booleans are not numbers); ``==`` compares numbers within 1e-9, bools with bools,
strings exactly.
"""
from __future__ import annotations

import math
import re
from typing import Any

ROOTS = ("profile", "params", "goal", "prefs", "data", "design", "task", "workload", "deploy", "ops", "run")
KEYWORDS = {"and", "or", "not", "in", "exists", "is", "null", "true", "false"}

_TOKEN = re.compile(r"""
    \s*(?:
        (?P<num>-?(?:\d+\.\d*|\.\d+|\d+|inf)\b)
      | (?P<str>'[^']*'|"[^"]*")
      | (?P<op>==|!=|<=|>=|<|>)
      | (?P<punct>[(){}\[\],])
      | (?P<word>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
    )""", re.VERBOSE)


class ParseError(ValueError):
    """The text is not a condition of the grammar above."""


def tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ParseError(f"unexpected character at {pos}: {text[pos:pos + 10]!r}")
        kind = m.lastgroup or ""
        value = m.group(kind)
        if kind == "word" and value in KEYWORDS:
            kind = "kw"
        tokens.append((kind, value))
        pos = m.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.toks = tokens
        self.i = 0

    def peek(self, kind: str | None = None, value: str | None = None) -> bool:
        if self.i >= len(self.toks):
            return False
        k, v = self.toks[self.i]
        return (kind is None or k == kind) and (value is None or v == value)

    def take(self, kind: str | None = None, value: str | None = None) -> str:
        if not self.peek(kind, value):
            got = self.toks[self.i] if self.i < len(self.toks) else ("end", "")
            raise ParseError(f"expected {value or kind} at token {self.i}, got {got[1]!r}")
        v = self.toks[self.i][1]
        self.i += 1
        return v

    def parse(self) -> dict:
        node = self.or_expr()
        if self.i != len(self.toks):
            raise ParseError(f"trailing input at token {self.i}: {self.toks[self.i][1]!r}")
        return node

    def or_expr(self) -> dict:
        args = [self.and_expr()]
        while self.peek("kw", "or"):
            self.take("kw", "or")
            args.append(self.and_expr())
        return args[0] if len(args) == 1 else {"op": "or", "args": args}

    def and_expr(self) -> dict:
        args = [self.unary()]
        while self.peek("kw", "and"):
            self.take("kw", "and")
            args.append(self.unary())
        return args[0] if len(args) == 1 else {"op": "and", "args": args}

    def unary(self) -> dict:
        if self.peek("kw", "not"):
            self.take("kw", "not")
            return {"op": "not", "arg": self.unary()}
        return self.primary()

    def primary(self) -> dict:
        if self.peek("punct", "("):
            self.take("punct", "(")
            node = self.or_expr()
            self.take("punct", ")")
            return node
        return self.predicate()

    def predicate(self) -> dict:
        path = self.take("word")
        if self.peek("op"):
            op = self.take("op")
            return {"op": op, "path": path, "value": self.literal()}
        negate = False
        if self.peek("kw", "not"):
            self.take("kw", "not")
            negate = True
            self.take("kw", "in")
            return self._membership(path, negate)
        if self.peek("kw", "in"):
            self.take("kw", "in")
            return self._membership(path, negate)
        if self.peek("kw", "exists"):
            self.take("kw", "exists")
            return {"op": "exists", "path": path}
        if self.peek("kw", "is"):
            self.take("kw", "is")
            not_null = False
            if self.peek("kw", "not"):
                self.take("kw", "not")
                not_null = True
            self.take("kw", "null")
            return {"op": "is_not_null" if not_null else "is_null", "path": path}
        raise ParseError(f"expected an operator after path {path!r}")

    def _membership(self, path: str, negate: bool) -> dict:
        if self.peek("punct", "{"):
            self.take("punct", "{")
            values = [self.literal()]
            while self.peek("punct", ","):
                self.take("punct", ",")
                values.append(self.literal())
            self.take("punct", "}")
            return {"op": "not_in" if negate else "in", "path": path, "values": values}
        if self.peek("punct", "[") or self.peek("punct", "("):
            lo_inc = self.take("punct") == "["
            lo = self.number()
            self.take("punct", ",")
            hi = self.number()
            hi_tok = self.take("punct")
            if hi_tok not in ("]", ")"):
                raise ParseError("a range ends with ] or )")
            if lo > hi:
                raise ParseError("range lower bound above upper bound")
            return {"op": "not_in_range" if negate else "in_range", "path": path,
                    "lo": lo, "hi": hi, "lo_inc": lo_inc, "hi_inc": hi_tok == "]"}
        raise ParseError("expected a set {…} or a range [lo,hi] after in")

    def number(self) -> float:
        return float(self.take("num"))

    def literal(self) -> Any:
        if self.peek("num"):
            return float(self.take("num"))
        if self.peek("str"):
            return self.take("str")[1:-1]
        if self.peek("kw", "true"):
            self.take("kw")
            return True
        if self.peek("kw", "false"):
            self.take("kw")
            return False
        if self.peek("kw", "null"):
            self.take("kw")
            return None
        raise ParseError(f"expected a literal at token {self.i}")


def parse(text: str) -> dict:
    """Text → AST (a JSON-serialisable dict). Raises :class:`ParseError`."""
    tokens = tokenize(text)
    if not tokens:
        raise ParseError("empty condition")
    return _Parser(tokens).parse()


def paths(ast: dict) -> list[str]:
    """Every input path the AST reads, in order of first appearance."""
    out: list[str] = []

    def walk(node: dict) -> None:
        if "path" in node and node["path"] not in out:
            out.append(node["path"])
        for child in node.get("args", []):
            walk(child)
        if "arg" in node:
            walk(node["arg"])

    walk(ast)
    return out


def validate_roots(ast: dict, roots: tuple[str, ...] = ROOTS) -> list[str]:
    """Paths whose first segment is not a known input root."""
    return [p for p in paths(ast) if p.split(".")[0] not in roots]


def _get(inputs: Any, path: str) -> tuple[bool, Any]:
    node = inputs
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and not (isinstance(x, float) and math.isnan(x))


def _equal(a: Any, b: Any) -> bool:
    if _is_number(a) and _is_number(b):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def evaluate(ast: dict, inputs: dict) -> bool:
    """Walk the AST over ``inputs``; never raises on missing data (missing → false)."""
    op = ast["op"]
    if op == "and":
        return all(evaluate(a, inputs) for a in ast["args"])
    if op == "or":
        return any(evaluate(a, inputs) for a in ast["args"])
    if op == "not":
        return not evaluate(ast["arg"], inputs)
    present, x = _get(inputs, ast["path"])
    if op == "exists":
        return present
    if op == "is_null":
        return (not present) or x is None
    if op == "is_not_null":
        return present and x is not None
    if not present:
        return False
    if op == "==":
        return _equal(x, ast["value"])
    if op == "!=":
        return not _equal(x, ast["value"])
    if op in ("<", "<=", ">", ">="):
        v = ast["value"]
        if not _is_number(x) or not _is_number(v):
            return False
        xf, vf = float(x), float(v)
        return {"<": xf < vf, "<=": xf <= vf, ">": xf > vf, ">=": xf >= vf}[op]
    if op in ("in", "not_in"):
        hit = any(_equal(x, v) for v in ast["values"])
        return hit if op == "in" else not hit
    if op in ("in_range", "not_in_range"):
        if not _is_number(x):
            return False
        xf = float(x)
        lo_ok = xf >= ast["lo"] if ast["lo_inc"] else xf > ast["lo"]
        hi_ok = xf <= ast["hi"] if ast["hi_inc"] else xf < ast["hi"]
        inside = lo_ok and hi_ok
        return inside if op == "in_range" else not inside
    raise ParseError(f"unknown AST op {op!r}")
