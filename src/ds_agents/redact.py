r"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33, M1-D34, M1-D40).

Contract:
- `secret_values(env)` is NAME -> value for every variable of `env` (default `os.environ`) whose name matches `SECRET_NAME`, is
  not in `NOT_SECRET` (compared upper-case, as `SECRET_NAME` ignores case) and whose value has at least 8 characters. A shorter
  secret is not matched by value (it would erase ordinary words); `dsa doctor` reports it from M2-6. `PWD` and `OLDPWD` match
  the pattern but hold the shell's working directories, and as secrets they would erase every path under them; only those two
  names are skipped, because a scrubber's miss leaks a secret.
- `scrub_text(text, secrets)` (secrets default to `secret_values()`) replaces each secret value of at least 8 characters, longest
  first, by "[redacted:<NAME>]". The floor holds for a mapping the caller passes too: a shorter value, the empty string included,
  is not matched by value. Then these patterns, in this order. A placeholder (`_PH`) is `{name}`, `{}`, `{0}`, `${NAME}`,
  `<name>`, `%s`, `%(name)s` or a run of "*" (SQLAlchemy's mask):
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
  output (secrets of equal length are taken in name order, so the order of the mapping does not matter). Idempotent: no pattern
  matches what a pattern wrote, so scrubbing scrubbed text changes nothing (a text passes through calls, logs and cards more
  than once; with "]" alone ending a query value, "key=[redacted]" grew a "]" on each pass).
- `scrub(value, secrets)` is a copy of a Json value with `scrub_text` applied to every string value; object keys are unchanged.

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
at the end of the text. A secret held in a secret-named variable is matched by its value whatever its shape.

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

import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ds_agents.plan.ir import Json

SECRET_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PWD|CREDENTIALS?)$")
NOT_SECRET = frozenset({"PWD", "OLDPWD"})      # the shell's working directories: they match SECRET_NAME, hold paths
_MIN_SECRET_LEN = 8                            # a shorter value would erase ordinary words (and "" every character boundary)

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


def scrub_text(text: str, secrets: Mapping[str, str] | None = None) -> str:
    """`text` with each secret value of at least 8 characters replaced by "[redacted:<NAME>]" (longest first; a caller's mapping
    gets the same floor), then the secret-shaped patterns redacted."""
    secrets = secret_values() if secrets is None else secrets
    for name, value in sorted(secrets.items(), key=lambda item: (-len(item[1]), item[0])):
        if len(value) >= _MIN_SECRET_LEN:
            text = text.replace(value, f"[redacted:{name}]")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub(value: Json, secrets: Mapping[str, str] | None = None) -> Json:
    """A copy of `value` with `scrub_text` applied to every string value; object keys are left as they are."""
    secrets = secret_values() if secrets is None else secrets
    if isinstance(value, str):
        return scrub_text(value, secrets)
    if isinstance(value, dict):
        return {key: scrub(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(item, secrets) for item in value)
    return value
