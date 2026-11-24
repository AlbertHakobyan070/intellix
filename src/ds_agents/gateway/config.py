"""The gateway's configuration (docs/contracts/M2a.md §9.1).

Contract:
- `GatewayConfig.from_env` reads `DSA_TELEGRAM_BOT_TOKEN` (required), `DSA_TELEGRAM_ALLOWED_USER_ID` (a positive integer, or
  unset or empty for setup mode), `DS_WEBAPP_PUBLIC_URL` (an `https://` URL without a trailing "/", or unset or empty) and the
  inbox folder of `config.paths()`.
- `DSA_INBOX_MAX_BYTES` (default 4 GiB: the largest drop file `/inbox` lists and `use` hashes) and `DSA_INBOX_SETTLE_S`
  (default 5: the gap between the two reads of `/inbox`) are positive integers, or unset (M4b §8.1, §10).
- `DSA_TELEGRAM_WIDGETS` is `progress` (the progress card of a run above T0 is a status widget), or `off`, empty or unset
  (text cards, the default); case and surrounding spaces are ignored (§16 Revision 1).
- `DSA_TAG_KEY` (docs/contracts/M7.md §8.4, §16 item 31) is read last, after every other check, through
  `tag_key.read_tag_key`: its 32 bytes are `tag_key`, a required field kept out of the config's `repr`, from which the gate
  button check derives k_chat. There is no default; a missing or malformed value is a `GatewayConfigError` naming it.
- A refusal raises `GatewayConfigError` naming the variable and never its value (the token and the owner id are secrets in a log).
- The database is `db.pool.conninfo_from_env("DSA_DB_URL")`, read by the service, not here.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ds_agents.config import paths
from ds_agents.tag_key import TagKeyError, read_tag_key

__all__ = ["DEFAULT_INBOX_MAX_BYTES", "DEFAULT_INBOX_SETTLE_S", "GatewayConfig", "GatewayConfigError"]

DEFAULT_INBOX_MAX_BYTES = 4 * 1024**3
DEFAULT_INBOX_SETTLE_S = 5


class GatewayConfigError(ValueError):
    """A gateway variable is missing or malformed; the message names the variable, never its value."""


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
        raise GatewayConfigError(f"{name} must be a positive integer (or unset)")
    return int(raw)


@dataclass(frozen=True)
class GatewayConfig:
    bot_token: str
    owner_id: int | None                      # None = setup mode (§9.3)
    console_url: str | None
    inbox: Path
    tag_key: bytes = field(repr=False)        # DSA_TAG_KEY's 32 bytes (M7 §16 item 31, C10-5): required, never in a repr
    inbox_max_bytes: int = DEFAULT_INBOX_MAX_BYTES
    inbox_settle_s: int = DEFAULT_INBOX_SETTLE_S
    widgets: frozenset[str] = frozenset()     # {"progress"}: the progress card is a status widget (§16 Revision 1)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GatewayConfig:
        env = os.environ if env is None else env
        token = env.get("DSA_TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise GatewayConfigError("DSA_TELEGRAM_BOT_TOKEN is not set: create a bot with @BotFather and put its token in .env")
        raw_owner = env.get("DSA_TELEGRAM_ALLOWED_USER_ID", "").strip()
        owner_id = None
        if raw_owner:
            if not re.fullmatch(r"[0-9]+", raw_owner) or int(raw_owner) <= 0:
                raise GatewayConfigError("DSA_TELEGRAM_ALLOWED_USER_ID must be a positive integer (or unset, for setup mode)")
            owner_id = int(raw_owner)
        console_url = env.get("DS_WEBAPP_PUBLIC_URL", "").strip() or None
        if console_url is not None and not re.fullmatch(r"https://[^\s/][^\s]*[^\s/]", console_url):
            raise GatewayConfigError("DS_WEBAPP_PUBLIC_URL must be an https:// URL without a trailing '/' (or unset)")
        raw_widgets = env.get("DSA_TELEGRAM_WIDGETS", "").strip().lower()
        if raw_widgets not in ("", "off", "progress"):
            raise GatewayConfigError("DSA_TELEGRAM_WIDGETS must be 'progress' or 'off' (or unset)")
        inbox = paths().inbox
        inbox_max_bytes = _positive_int(env, "DSA_INBOX_MAX_BYTES", DEFAULT_INBOX_MAX_BYTES)
        inbox_settle_s = _positive_int(env, "DSA_INBOX_SETTLE_S", DEFAULT_INBOX_SETTLE_S)
        try:                                       # read last (M7 §16 item 31, R11-2): every older refusal keeps its name
            key = read_tag_key(env)
        except TagKeyError as error:
            raise GatewayConfigError(str(error)) from None      # the helper's message names DSA_TAG_KEY, never the value
        return cls(bot_token=token, owner_id=owner_id, console_url=console_url, inbox=inbox, tag_key=key,
                   inbox_max_bytes=inbox_max_bytes, inbox_settle_s=inbox_settle_s,
                   widgets=frozenset({"progress"}) if raw_widgets == "progress" else frozenset())
