"""``dsa serve gateway`` (docs/contracts/M2a.md §9.2) and ``dsa serve orchestrator`` (docs/contracts/M2b.md §9).

Exit codes: 0 after a clean stop (SIGINT, SIGTERM, Ctrl-C); 2 when the configuration is refused (``GatewayConfigError``,
``DbConfigError``) or Telegram refuses the token; 3 when another gateway holds the lock; 70 when the database connection is
lost (a container restart recovers); 1 on any other exception, logged at critical. The message of 2, 3 and 70 goes to stderr.
The orchestrator: 0 clean, 2 config or schema (``OrchestratorConfigError``, ``SchemaNotReady``), 70 a lost lease, pump lock,
listener or database, 1 any other; it runs on the selector loop on win32 (M1 §3.2).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import psycopg

from ds_agents.db.pool import DbConfigError
from ds_agents.gateway.app import ServeExit, serve
from ds_agents.gateway.config import GatewayConfig, GatewayConfigError
from ds_agents.logs import setup_logging

log = logging.getLogger("ds_agents.gateway")


def _serve(args: argparse.Namespace) -> int:
    setup_logging(args.service)
    if args.service == "orchestrator":
        return _orchestrator()
    if args.service == "sandboxd":
        return _sandboxd()
    if args.service == "api":
        return _api()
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


def _orchestrator() -> int:
    from ds_agents.engine.orchestrator import OrchestratorConfig, OrchestratorConfigError, OrchestratorExit, serve

    try:
        config = OrchestratorConfig.from_env()
    except OrchestratorConfigError as err:
        print(f"dsa serve orchestrator: {err}", file=sys.stderr)
        return 2
    try:
        asyncio.run(serve(config), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except OrchestratorExit as err:
        print(f"dsa serve orchestrator: {err}", file=sys.stderr)
        return err.code
    except psycopg.OperationalError as err:             # the database went away outside a task (launch, the first query)
        print(f"dsa serve orchestrator: database lost: {type(err).__name__}", file=sys.stderr)
        return 70
    except KeyboardInterrupt:
        return 0
    except Exception:  # noqa: BLE001 - M2b §9: logged at critical, exit 1
        logging.getLogger("ds_agents.engine").critical("the orchestrator stopped on an unexpected error", exc_info=True)
        return 1
    return 0


def _sandboxd() -> int:
    """``dsa serve sandboxd`` (docs/contracts/M4a.md §3.1): 0 after a clean stop, 2 on a startup refusal (named by its cause)."""
    from ds_agents.sandboxd.app import run

    return run()


def _api() -> int:
    """``dsa serve api`` (docs/contracts/M7.md §2.1): 0 after a clean stop; 2 when the configuration is refused (the message
    names the variable, never its value); 70 when the database is lost; 1 otherwise, logged at critical. The selector loop on
    win32, as the other services."""
    from psycopg_pool import PoolTimeout

    from ds_agents.api import ApiConfig, ApiConfigError, server

    try:
        config = ApiConfig.from_env()
        asyncio.run(server.serve(config), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except (ApiConfigError, DbConfigError) as err:
        print(f"dsa serve api: {err}", file=sys.stderr)
        return 2
    except server.ServeExit as err:
        print(f"dsa serve api: {err}", file=sys.stderr)
        return err.code
    except (psycopg.OperationalError, PoolTimeout) as err:       # the database went away outside a request
        print(f"dsa serve api: database lost: {type(err).__name__}", file=sys.stderr)
        return 70
    except KeyboardInterrupt:
        return 0
    except Exception:  # noqa: BLE001 - §2.1: logged at critical, exit 1
        logging.getLogger("ds_agents.api").critical("the api stopped on an unexpected error", exc_info=True)
        return 1
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("serve", help="run a service")
    p.add_argument("service", choices=["gateway", "orchestrator", "sandboxd", "api"])
    p.set_defaults(func=_serve)
