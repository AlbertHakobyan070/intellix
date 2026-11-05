"""The gateway's configuration (docs/contracts/M2a.md §9.1).

Contract:
- `GatewayConfig.from_env` reads `DSA_TELEGRAM_BOT_TOKEN` (required), `DSA_TELEGRAM_ALLOWED_USER_ID` (a positive integer, or
  unset or empty for setup mode), `DS_WEBAPP_PUBLIC_URL` (an `https://` URL without a trailing "/", or unset or empty) and the
  inbox folder of `config.paths()`.
- A refusal raises `GatewayConfigError` naming the variable and never its value (the token and the owner id are secrets in a log).
- The database is `db.pool.conninfo_from_env("DSA_DB_URL")`, read by the service, not here.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ds_agents.config import paths

__all__ = ["GatewayConfig", "GatewayConfigError"]


class GatewayConfigError(ValueError):
    """A gateway variable is missing or malformed; the message names the variable, never its value."""


@dataclass(frozen=True)
class GatewayConfig:
    bot_token: str
    owner_id: int | None                      # None = setup mode (§9.3)
    console_url: str | None
    inbox: Path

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
        return cls(bot_token=token, owner_id=owner_id, console_url=console_url, inbox=paths().inbox)
