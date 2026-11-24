r"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33, M1-D34, M1-D40).

Contract:
- `secret_values(env)` is NAME -> value for every variable of `env` (default `os.environ`) whose name matches `SECRET_NAME`, is
  not in `NOT_SECRET` (compared upper-case, as `SECRET_NAME` ignores case) and whose value has at least 8 characters. A shorter
  secret is not matched by value (it would erase ordinary words); `dsa doctor` reports it from M2-6. `PWD` and `OLDPWD` match
  the pattern but hold the shell's working directories, and as secrets they would erase every path under them; only those two
  names are skipped, because a scrubber's miss leaks a secret.
- `scrub_text(text, secrets)` (secrets default to `secret_values()`) replaces each secret value of at least 8 characters, and each
  form the platform's JSON writers give it inside a string (B-89: json.dumps with ensure_ascii True and False, jcs (RFC 8785) and
  pydantic's JSON, which escape a quote, a backslash and a control character, and with ensure_ascii every non-ASCII character),
  longest first over all forms, by "[redacted:<NAME>]". A form equal to the raw value adds nothing, and a writer that refuses
  the value (jcs and pydantic refuse a lone surrogate) gives no form. The floor holds for a mapping the caller passes too: a
  shorter value, the empty string included, is not matched by value or by any form. Then these patterns, in this order. A
  placeholder (`_PH`) is `{name}`, `{}`, `{0}`, `${NAME}`, `<name>`, `%s`, `%(name)s` or a run of "*" (SQLAlchemy's mask):
  - the password of a URL's userinfo ("scheme://user:<pw>@") runs to the last "@" before the first "/", "?", "#", '"' or
    whitespace, as HTTP clients split it; failing that (a raw "?" or "#" in the password, which libpq accepts), to the first "@"
    before "/", '"' or whitespace. A password that is one placeholder stays;
  - "Bearer <token>" in any case, the token a b64token of at least 16 characters before its "=" padding;
  - a URL query parameter named key, api_key, apikey, token, access_token, password, secret, sig or signature, unless its value
    is one placeholder; the value stops at "&", "#", whitespace, a quote, "<", ">", "`", ")", "[" or "]";
    a backslash is taken only with the next character, and only when that character does not end the value: an escape pair goes
    whole, and a backslash before a terminator (an escaped quote included) or at the end of the text ends the value and stays;
  - an "sk-" key with at least 32 characters after "sk-" that starts a word (no letter or digit before it) or follows an escape
    (\n, \r, \t, \uXXXX, \xXX) or a percent-encoding (%XX), where the decoded text would start a word.
  The marker names the variable, not its value, so a rotated key leaves every hash unchanged. Deterministic: equal input, equal
  output (forms of equal length are taken in name order, then in form order, so the order of the mapping does not matter).
  Idempotent: no pattern matches what a pattern wrote, so scrubbing scrubbed text changes nothing (a text passes through calls,
  logs and cards more than once; with "]" alone ending a query value, "key=[redacted]" grew a "]" on each pass).
- `scrub(value, secrets)` is a copy of a Json value with `scrub_text` applied to every string value and to every object key
  (B-89, M5a X4 (k): the journal stores `jcs(scrub(request))`, and a key left as it was kept its secret there). When two keys
  of one object scrub to the same text, both entries stay: the later one in the mapping's order takes the first free suffix
  "~2", "~3", ..., so no entry is lost, and equal input in equal key order gives equal output (two objects equal under `==` but
  built in different key orders can differ once their keys collide). A key that holds no secret keeps its text unless an
  earlier key of the same object scrubbed, or was suffixed, to that text, so a value that holds no secret keeps its
  canonical bytes (and a journaled request its sha256). The forms are listed and sorted once per `scrub` or `scrub_text` call.

Why the patterns are bounded (M1-D34, M1-D40): `durable_call` returns `json.loads(jcs(scrub(result)))` (§9.2), so that the first
call and every replay return equal values. A pattern that matches ordinary text therefore rewrites, silently, what the step
receives, code an LLM wrote included:
- "sk-" must start a word and be followed by 32 characters (§9.6 notes that the keys of OpenAI, Anthropic and OpenRouter have 48
  or more). Unbounded, "pip install flask-sqlalchemy-integration" reached the step as "pip install fla[redacted:sk]", and
  scikit-learn's HTML repr (`sk-text-repr-fallback`, `sk-container-id-127`) lost its classes. An escape or a percent-encoding
  before the key counts as a word start, since JSON-encoded tool arguments carry keys that way.
- A Bearer token needs 16 characters: "the API uses Bearer tokens" became "Bearer [redacted]".
- A password or a query value that is one placeholder stays, so code that builds a URL (`f"postgresql://{user}:{password}@{host}"`,
  `"%s:%s@%s"`, `${POSTGRES_PASSWORD}`, `<password>`, `***`) reaches the step as written, not with "[redacted]" for its password.
  The URL runs stop at '"', so minified JSON keeps its fields; a query value stops at a backtick, ")", "[" and "]", so Markdown
  links and code spans survive and a marker is never redacted again (RFC 3986 allows neither bracket raw in a query).

Accepted costs (§9.6). Text can still match: "Bearer" followed by one word of 16 or more b64token characters (on the same line
or the next), and, in text without whitespace such as a CSV row, a URL with a host and port but no path followed later by an "@".
Left in clear: a password that is exactly a placeholder; the part after an "@" that precedes a raw "?" or "#" inside a password;
a Bearer token with fewer than 16 characters before its padding, and the part after a JSON-escaped `\/` inside one; an "sk-" key
with fewer than 32 characters after "sk-" or glued to a letter or digit; a backslash right before a query value's terminator or
at the end of the text. A secret held in a secret-named variable is matched by its value, raw or as one of the JSON writers
above writes it inside a string, whatever its shape.

TRD §Security: logs and journal bodies are redacted by the facade's `_redact` plus this scrubber. The journal (`durable_call`,
§9.2) is its first user; logs and prompts (M2, M3) are the next.

Every pattern is linear in the length of the text, so a long body cannot stall a call:
- the Bearer token and the query value are possessive runs;
- an "sk-" run is taken whole by its match, or has fewer than 32 characters and fails within them; the look-behinds that admit
  an escape or a percent-encoding are fixed-width;
- a URL password is tried only after a "://", and each of its runs ends at the next "/" or whitespace, so the runs of two
  passwords never overlap (the greedy one backtracks only inside its own run);
- a placeholder is one character class repeated (its alternatives begin with different characters, so none nests), and its run
  ends at any ":", "/", "@", "?", "&", "=" or whitespace, so it cannot reach into the next match.
"""
from __future__ import annotations

import functools
import json
import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic_core import to_json

from ds_agents.plan.canonical import jcs

if TYPE_CHECKING:
    from ds_agents.plan.ir import Json

SECRET_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PWD|CREDENTIALS?)$")
NOT_SECRET = frozenset({"PWD", "OLDPWD"})      # the shell's working directories: they match SECRET_NAME, hold paths
_MIN_SECRET_LEN = 8                            # a shorter value would erase ordinary words (and "" every character boundary)
_SURROGATE = re.compile(r"[\ud800-\udfff]")    # a lone surrogate has no UTF-8 form: jcs and pydantic refuse to write it

# One placeholder: {name} {} {0} ${NAME} <name> %s %(name)s, or a run of "*" (SQLAlchemy's mask). A URL password or a query
# value that is wholly one of these is code or configuration building a URL, not a secret (M1-D40).
_PH = r'''(?:\$?\{(?:[A-Za-z_][\w.\[\]'"()]*|\d*)\}|<[A-Za-z_][\w-]*>|%(?:\([A-Za-z_]\w*\))?s|\*+)'''

_PATTERNS = (
    # scheme://user:<pw>@, pw to the last @ before / ? # " or whitespace; failing that (a raw ? or #), to the first @ before / "
    (re.compile(r'(://[^\s:/?#"]*+:)(?!' + _PH + r'@)(?:[^\s/?#"]*@|[^\s/@"]*+@)'), r"\1[redacted]@"),
    (re.compile(r"(?i)\b(bearer\s++)[A-Za-z0-9\-._~+/]{16,}+=*+"), r"\1[redacted]"),       # RFC 6750 b64token, 16 or more
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|password|secret|sig|signature)=)(?!" + _PH
                + r'''(?:[&#\s'"<>`)\[\]]|$))(?:[^&#\s'"<>`)\[\]\\]|\\[^&#\s'"<>`)\[\]])++'''), r"\1[redacted]"),
    (re.compile(r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=\\u[0-9A-Fa-f]{4})|(?<=\\x[0-9A-Fa-f]{2})|(?<=%[0-9A-Fa-f]{2}))"
                r"sk-[A-Za-z0-9_-]{32,}"), "[redacted:sk]"),                  # an sk- key: at a word start or after an escape
)


def secret_values(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """NAME -> value of every secret-named variable of `env` (default `os.environ`) with a value of at least 8 characters."""
    env = os.environ if env is None else env
    return {name: value for name, value in env.items()
            if SECRET_NAME.search(name) and name.upper() not in NOT_SECRET and len(value) >= _MIN_SECRET_LEN}


@functools.lru_cache(maxsize=1024)
def _forms(value: str) -> frozenset[str]:
    """`value` and the forms the platform's JSON writers give it inside a string (B-89): json.dumps with ensure_ascii True and
    False, jcs and pydantic's JSON (`pydantic_core.to_json`, which `model_dump_json` writes with). A value holding a lone
    surrogate is written by neither of the last two (each refuses it), so they add no form for it."""
    forms = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    if _SURROGATE.search(value) is None:
        forms.add(jcs(value).decode("utf-8")[1:-1])
        forms.add(to_json(value).decode("utf-8")[1:-1])
    return frozenset(forms)


@functools.lru_cache(maxsize=16)
def _sorted_forms(secrets: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    """(form, marker) for every form of every value of at least 8 characters, longest first, then by name, then by form."""
    forms = [(form, name) for name, value in secrets if len(value) >= _MIN_SECRET_LEN for form in _forms(value)]
    return tuple((form, f"[redacted:{name}]") for form, name in sorted(forms, key=lambda item: (-len(item[0]), item[1], item[0])))


def _plan(secrets: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """What `_scrub_text` replaces, built once per `scrub` or `scrub_text` call (B-89: per string and per key, a wide body took
    about three times as long)."""
    return _sorted_forms(tuple(sorted(secrets.items())))


def _scrub_text(text: str, plan: tuple[tuple[str, str], ...]) -> str:
    for form, marker in plan:
        text = text.replace(form, marker)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub_text(text: str, secrets: Mapping[str, str] | None = None) -> str:
    """`text` with each secret value of at least 8 characters, and each of its JSON-escaped forms, replaced by
    "[redacted:<NAME>]" (longest first over all forms; a caller's mapping gets the same floor), then the secret-shaped patterns
    redacted."""
    return _scrub_text(text, _plan(secret_values() if secrets is None else secrets))


def scrub(value: Json, secrets: Mapping[str, str] | None = None) -> Json:
    """A copy of `value` with `scrub_text` applied to every string value and every object key; of two keys of one object that
    scrub alike, the later in the mapping's order takes the first free suffix "~2", "~3", ... (B-89)."""
    return _scrub(value, _plan(secret_values() if secrets is None else secrets))


def _scrub(value: Json, plan: tuple[tuple[str, str], ...]) -> Json:
    if isinstance(value, str):
        return _scrub_text(value, plan)
    if isinstance(value, dict):
        out: dict[Any, Json] = {}
        for key, item in value.items():
            name = _scrub_text(key, plan) if isinstance(key, str) else key
            if name in out:                         # it scrubbed to a key already taken: both entries stay
                n = 2
                while f"{name}~{n}" in out:
                    n += 1
                name = f"{name}~{n}"
            out[name] = _scrub(item, plan)
        return out
    if isinstance(value, (list, tuple)):
        return type(value)(_scrub(item, plan) for item in value)
    return value
