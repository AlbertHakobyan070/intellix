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
    from psycopg_pool import AsyncConnectionPool

__all__ = ["DEPS", "ApiConfig", "ApiDeps"]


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


@dataclass(frozen=True)
class ApiDeps:
    config: ApiConfig
    pool: AsyncConnectionPool          # REST queries
    conninfo: str                      # dedicated LISTEN connections (events.listen.follow)
    counters: dict[str, int] = field(default_factory=dict)   # section 2.7's counters: handlers add, the heartbeat reads (F2-5)


DEPS: web.AppKey[ApiDeps] = web.AppKey("deps", ApiDeps)
