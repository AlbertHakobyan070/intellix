"""The api service's configuration and dependencies (docs/contracts/M7.md section 2.1; W0g, then M7-1).

Contract:
- `ApiConfig` holds what the api reads from its environment (every name in section 12.3). W0g writes its fields; M7-1 adds
  `ApiConfig.from_env` (FC-11), which refuses a bad value with exit 2, naming the variable and never its value.
- Neither key is in `repr(config)` or `repr(deps)` (C10-5). The api's modules derive their keys from `config.tag_key` with
  `tag_key.derive` and that module's labels, never with an HMAC of their own (section 8.4).
- `ApiDeps` is `app[DEPS]`: route modules read it, never the environment.
- This module imports nothing from `api.routes` or `api.server`, so the route modules and the server import it without a
  cycle (FC-11). `build_app` and `serve` are `api/server.py`'s (M7-1).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from collections.abc import Mapping

    from psycopg_pool import AsyncConnectionPool

__all__ = ["DEPS", "ApiConfig", "ApiDeps"]


class ApiConfigError(ValueError):
    """An api variable is missing or malformed (M7-1's `ApiConfig.from_env`): the message names the variable, never its
    value; `dsa serve api` exits 2 on it (section 2.1)."""


@dataclass(frozen=True)
class ApiConfig:
    initdata_key: bytes = field(repr=False)   # 32 bytes from DSA_INITDATA_KEY (64 hex); else refused, exit 2
    tag_key: bytes = field(repr=False)        # 32 bytes from DSA_TAG_KEY (64 hex) by section 8.4's helper; else exit 2
    owner_id: int                      # DSA_TELEGRAM_ALLOWED_USER_ID, a positive integer; required (section 2.8's probe, C8-1)
    public_url: str | None             # DS_WEBAPP_PUBLIC_URL, gateway/config.py's rule
    initdata_max_age_s: int = 3600     # DSA_INITDATA_MAX_AGE_S, 60..3600: only shortens TRD's limit (LR3)
    session_ttl_s: int = 43200         # DSA_SESSION_TTL_S, 300..43200: only shortens D13's 12 h (LR3)
    max_streams: int = 8
    upload_max_bytes: int = 4 * 1024**3
    upload_max_open: int = 4
    upload_ttl_s: int = 86400
    upload_disk_floor_gib: int = 5

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ApiConfig:
        """Section 2.1 and 12.3 (M7-1; FC-11): the api's settings from `env` (None reads `os.environ`), or `ApiConfigError`
        naming the variable and never its value. The imports are local so that W0g's lines above stay as they were."""
        import os
        import re

        from ds_agents import tag_key
        from ds_agents.db.pool import DbConfigError, conninfo_from_env

        env = os.environ if env is None else env

        def integer(name: str, default: int, low: int, high: int | None) -> int:
            raw = env.get(name, "").strip()
            if not raw:
                return default                                   # an empty value means the default (section 2.1)
            if not re.fullmatch(r"[0-9]{1,18}", raw) or int(raw) < low or (high is not None and int(raw) > high):
                bounds = f"an integer from {low} to {high}" if high is not None else f"an integer of at least {low}"
                raise ApiConfigError(f"{name} must be {bounds} (or unset)")
            return int(raw)

        # DSA_INITDATA_KEY checks Telegram's initData only (M7-D5): 64 hex characters, nothing stripped, no default
        raw_key = env.get("DSA_INITDATA_KEY")
        if raw_key is None or not re.fullmatch(r"[0-9a-fA-F]{64}", raw_key):
            raise ApiConfigError("DSA_INITDATA_KEY is not set or malformed; it must be 64 hex characters "
                                 "(run `dsa secrets initdata-key`)")
        try:
            tag = tag_key.read_tag_key(env)                      # section 8.4's one helper: 64 lowercase hex (C8-2)
        except tag_key.TagKeyError as err:
            raise ApiConfigError(str(err)) from None             # its message names DSA_TAG_KEY, never the value
        raw_owner = env.get("DSA_TELEGRAM_ALLOWED_USER_ID", "").strip()
        if not re.fullmatch(r"[0-9]{1,18}", raw_owner) or int(raw_owner) <= 0:
            raise ApiConfigError("DSA_TELEGRAM_ALLOWED_USER_ID must be a positive integer: the api does not start "
                                 "without an owner (C8-1)")
        try:
            conninfo_from_env("DSA_DB_URL", env)                 # the service reads it again for its pool (section 2.1)
        except DbConfigError as err:
            raise ApiConfigError(str(err)) from None             # names DSA_DB_URL and PGHOST, no value
        public_url = env.get("DS_WEBAPP_PUBLIC_URL", "").strip() or None
        if public_url is not None and not re.fullmatch(r"https://[^\s/][^\s]*[^\s/]", public_url):   # gateway/config.py's rule
            raise ApiConfigError("DS_WEBAPP_PUBLIC_URL must be an https:// URL without a trailing '/' (or unset)")
        return cls(
            initdata_key=bytes.fromhex(raw_key), tag_key=tag, owner_id=int(raw_owner), public_url=public_url,
            initdata_max_age_s=integer("DSA_INITDATA_MAX_AGE_S", 3600, 60, 3600),       # LR3: it only shortens
            session_ttl_s=integer("DSA_SESSION_TTL_S", 43200, 300, 43200),              # LR3: it only shortens
            max_streams=integer("DSA_API_MAX_STREAMS", 8, 1, None),
            upload_max_bytes=integer("DSA_UPLOAD_MAX_BYTES", 4 * 1024**3, 1, None),
            upload_max_open=integer("DSA_UPLOAD_MAX_OPEN", 4, 1, None),
            upload_ttl_s=integer("DSA_UPLOAD_TTL_S", 86400, 1, None),
            upload_disk_floor_gib=integer("DSA_UPLOAD_DISK_FLOOR_GIB", 5, 1, None))


@dataclass(frozen=True)
class ApiDeps:
    config: ApiConfig
    pool: AsyncConnectionPool          # REST queries
    conninfo: str                      # dedicated LISTEN connections (events.listen.follow)
    counters: dict[str, int] = field(default_factory=dict)   # section 2.7's counters: handlers add, the heartbeat reads (F2-5)


DEPS: web.AppKey[ApiDeps] = web.AppKey("deps", ApiDeps)
