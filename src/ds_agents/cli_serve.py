"""``dsa serve gateway`` (docs/contracts/M2a.md §9.2): the gateway process. M2b adds ``orchestrator`` after M2a closes.

Exit codes: 0 after a clean stop (SIGINT, SIGTERM, Ctrl-C); 2 when the configuration is refused (``GatewayConfigError``,
``DbConfigError``) or Telegram refuses the token; 3 when another gateway holds the lock; 70 when the database connection is
lost (a container restart recovers); 1 on any other exception, logged at critical. The message of 2, 3 and 70 goes to stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from ds_agents.db.pool import DbConfigError
from ds_agents.gateway.app import ServeExit, serve
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.logs import setup_logging

log = logging.getLogger("ds_agents.gateway")


def _serve(args: argparse.Namespace) -> int:
    setup_logging(args.service)
    try:
        config = GatewayConfig.from_env()
        asyncio.run(serve(config), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except (GatewayConfigError, DbConfigError) as err:
        print(f"dsa serve {args.service}: {err}", file=sys.stderr)
        return 2
    except ServeExit as err:
        print(f"dsa serve {args.service}: {err}", file=sys.stderr)
        return err.code
    except KeyboardInterrupt:                           # Ctrl-C before the gateway's own handler was installed
        return 0
    except Exception:  # noqa: BLE001 - §9.2 step 6: logged at critical, exit 1
        log.critical("the %s stopped on an unexpected error", args.service, exc_info=True)
        return 1
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("serve", help="run a service")
    p.add_argument("service", choices=["gateway"])
    p.set_defaults(func=_serve)
