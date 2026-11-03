"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33, M1-D34).

Contract:
- `secret_values(env)` is NAME -> value for every variable of `env` (default `os.environ`) whose name matches `SECRET_NAME`, is
  not in `NOT_SECRET` (compared upper-case, as `SECRET_NAME` ignores case) and whose value has at least 8 characters. A shorter
  secret is not matched by value (it would erase ordinary words); `dsa doctor` reports it from M2-6. `PWD` and `OLDPWD` match
  the pattern but hold the shell's working directories, and as secrets they would erase every path under them; only those two
  names are skipped, because a scrubber's miss leaks a secret.
- `scrub_text(text, secrets)` (secrets default to `secret_values()`) replaces each secret value of at least 8 characters, longest
  first, by "[redacted:<NAME>]". The floor holds for a mapping the caller passes too: a shorter value, the empty string included,
  is not matched by value. Then these patterns, in this order:
  - the password of a URL's userinfo ("scheme://user:<pw>@"), which runs to the last "@" before the first "/", "?", "#" or
    whitespace, as HTTP clients split it;
  - "Bearer <token>" in any case, the token a b64token of at least 16 characters;
  - a URL query parameter named key, api_key, apikey, token, access_token, password, secret, sig or signature;
  - an "sk-" key (16 or more characters after "sk-") that starts a word: no letter or digit before it.
  The marker names the variable, not its value, so a rotated key leaves every hash unchanged. Deterministic: equal input, equal
  output (secrets of equal length are taken in name order, so the order of the mapping does not matter).
- `scrub(value, secrets)` is a copy of a Json value with `scrub_text` applied to every string value; object keys are unchanged.

Why the patterns are bounded (M1-D34): `durable_call` returns `json.loads(jcs(scrub(result)))` (§9.2), so that the first call and
every replay return equal values. A pattern that matches ordinary text therefore rewrites, silently, what the step receives:
unbounded, "pip install flask-sqlalchemy-integration" reached the step as "pip install fla[redacted:sk]" and "the API uses Bearer
tokens" as "the API uses Bearer [redacted]". Prose can still match: "Bearer" followed by one word of 16 or more b64token
characters, the cost of not missing a short token.

TRD §Security: logs and journal bodies are redacted by the facade's `_redact` plus this scrubber. The journal (`durable_call`,
§9.2) is its first user; logs and prompts (M2, M3) are the next. Every pattern is linear in the length of the text, so a long body
cannot stall a call: the Bearer and query runs are possessive, an "sk-" run is taken once, and a URL password backtracks only
inside its own run, which ends at the next "/", "?", "#" or whitespace.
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

_PATTERNS = (
    (re.compile(r"(://[^\s:/?#]*+:)[^\s/?#]*@"), r"\1[redacted]@"),                        # scheme://user:<pw>@, pw to the last @
    (re.compile(r"(?i)\b(bearer\s++)[A-Za-z0-9\-._~+/]{16,}+=*+"), r"\1[redacted]"),       # RFC 6750 b64token, 16 or more
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|password|secret|sig|signature)=)[^&#\s'\"<>]++"),
     r"\1[redacted]"),
    (re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"), "[redacted:sk]"),               # an sk- key that starts a word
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
