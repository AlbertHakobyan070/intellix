"""The global scrubber (docs/contracts/M1.md §9.6; M1-D28, M1-D33).

Contract:
- `secret_values(env)` is NAME -> value for every variable of `env` (default `os.environ`) whose name matches `SECRET_NAME`, is
  not in `NOT_SECRET` (compared upper-case, as `SECRET_NAME` ignores case) and whose value has at least 8 characters. A shorter
  secret is not matched by value (it would erase ordinary words); `dsa doctor` reports it from M2-6. `PWD` and `OLDPWD` match
  the pattern but hold the shell's working directories, and as secrets they would erase every path under them; only those two
  names are skipped, because a scrubber's miss leaks a secret.
- `scrub_text(text, secrets)` (secrets default to `secret_values()`) replaces each secret value, longest first, by
  "[redacted:<NAME>]", then the secret-shaped patterns: the password of a URL's userinfo, "Bearer <token>", a URL query parameter
  named key, api_key, apikey, token, access_token, password, secret, sig or signature, and "sk-" keys. The marker names the
  variable, not its value, so a rotated key leaves every hash unchanged. Deterministic: equal input, equal output (secrets of
  equal length are taken in name order, so the order of the mapping does not matter).
- `scrub(value, secrets)` is a copy of a Json value with `scrub_text` applied to every string value; object keys are unchanged.

TRD §Security: logs and journal bodies are redacted by the facade's `_redact` plus this scrubber. The journal (`durable_call`,
§9.2) is its first user; logs and prompts (M2, M3) are the next. Every pattern is linear in the length of the text (possessive
quantifiers, no unanchored scan before "://"), so a long body cannot stall a call.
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

_PATTERNS = (
    (re.compile(r"(://[^\s:/@]*+:)[^\s/@]++@"), r"\1[redacted]@"),                        # scheme://user:<pw>@
    (re.compile(r"(?i)\b(bearer\s++)[A-Za-z0-9\-._~+/]++=*+"), r"\1[redacted]"),           # RFC 6750 b64token
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|password|secret|sig|signature)=)[^&#\s'\"<>]++"),
     r"\1[redacted]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{16,}"), "[redacted:sk]"),
)


def secret_values(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """NAME -> value of every secret-named variable of `env` (default `os.environ`) with a value of at least 8 characters."""
    env = os.environ if env is None else env
    return {name: value for name, value in env.items()
            if SECRET_NAME.search(name) and name.upper() not in NOT_SECRET and len(value) >= 8}


def scrub_text(text: str, secrets: Mapping[str, str] | None = None) -> str:
    """`text` with each secret value replaced by "[redacted:<NAME>]" (longest first), then the secret-shaped patterns redacted."""
    secrets = secret_values() if secrets is None else secrets
    for name, value in sorted(secrets.items(), key=lambda item: (-len(item[1]), item[0])):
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
