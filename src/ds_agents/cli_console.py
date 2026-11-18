"""``dsa console open``: the desktop sign-in (docs/contracts/M7.md section 2.8; M7-D24; M7-1).

Contract
--------
* ``dsa console open [--port N] [--env PATH] [--probe]`` reads ``DSA_TAG_KEY`` (through ``tag_key.read_tag_key``, section
  8.4's one helper), ``DSA_TELEGRAM_ALLOWED_USER_ID``, ``DSA_INITDATA_MAX_AGE_S`` and ``DSA_API_PORT``, and never
  ``DSA_INITDATA_KEY`` (C8-3). With ``--env`` they come from that file alone; without it, from ``DS_AGENTS_HOME/app/.env``
  (``dsa secrets split``'s default) when it exists, with the process environment's values over the file's.
* It builds ``auth_date=<now>&dsa_local=1&user={"id":<owner>}``, signed by section 2.4's recipe (``api.auth.sign_init_data``,
  the one the api checks with) under k_local, ``tag_key.derive(key, tag_key.LOCAL)``, and opens
  ``http://127.0.0.1:<port>/#tgWebAppData=<url-encoded initData>`` with ``webbrowser.open``. It prints only "opened the
  console; the link signs in on this PC for <n> minutes": the initData is a credential and is never printed (M7-D24).
* ``--probe`` (C8-1) signs the same fields for user id 0, prints that initData and opens nothing. Section 2.4 refuses it on
  every request (403 ``wrong_user`` on a local one, 401 ``expired`` on any other), so it mints no session.
* Exit codes: 0; 2 for a missing or malformed setting or env file, naming the variable and never its value; 1 when no browser
  could be opened (said on stderr, without the link).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import webbrowser
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote

from dotenv import dotenv_values

from ds_agents import tag_key

DEFAULT_PORT = 8794
PROBE_USER_ID = 0                      # never the owner (section 2.1, section 2.4 step 6)


class ConsoleConfigError(ValueError):
    """A setting of ``dsa console open`` is missing or malformed: the message names it, never its value."""


def _settings(env_path: str | None) -> Mapping[str, str]:
    """The env file's values (section 2.8): ``--env`` alone, or the default file under the process environment."""
    if env_path is not None:
        path = Path(env_path)
        if not path.is_file():
            raise ConsoleConfigError(f"env file not found: {path}")
        return {k: v for k, v in dotenv_values(path).items() if v is not None}
    from ds_agents.config import paths

    path = paths().home / "app" / ".env"
    values = {k: v for k, v in dotenv_values(path).items() if v is not None} if path.is_file() else {}
    return {**values, **os.environ}


def _integer(env: Mapping[str, str], name: str, low: int, high: int | None, default: int | None) -> int:
    raw = env.get(name, "").strip()
    if not raw and default is not None:
        return default
    if not re.fullmatch(r"[0-9]{1,18}", raw) or int(raw) < low or (high is not None and int(raw) > high):
        bounds = f"an integer from {low} to {high}" if high is not None else "a positive integer"
        raise ConsoleConfigError(f"{name} must be {bounds}" + (" (or unset)" if default is not None else ""))
    return int(raw)


def _open(args: argparse.Namespace) -> int:
    from ds_agents.api.auth import sign_init_data  # section 2.4's recipe, the one the api checks with

    try:
        env = _settings(args.env)
        k_local = tag_key.derive(tag_key.read_tag_key(env), tag_key.LOCAL)      # never DSA_INITDATA_KEY (C8-3)
        if args.probe:
            user_id = PROBE_USER_ID
        else:
            user_id = _integer(env, "DSA_TELEGRAM_ALLOWED_USER_ID", 1, None, None)
            max_age_s = _integer(env, "DSA_INITDATA_MAX_AGE_S", 60, 3600, 3600)                 # the api's bounds (LR3)
            if args.port is None:
                port = _integer(env, "DSA_API_PORT", 1, 65535, DEFAULT_PORT)
            elif 1 <= args.port <= 65535:
                port = args.port
            else:
                raise ConsoleConfigError("--port must be an integer from 1 to 65535")
    except (tag_key.TagKeyError, ConsoleConfigError) as err:
        print(f"dsa console open: {err}", file=sys.stderr)
        return 2
    init_data = sign_init_data({"auth_date": int(time.time()), "dsa_local": 1, "user": {"id": user_id}}, k_local)
    if args.probe:
        print(init_data)                                 # no credential: user id 0 mints nothing (C8-1)
        return 0
    if not webbrowser.open(f"http://127.0.0.1:{port}/#tgWebAppData={quote(init_data, safe='')}"):
        print("dsa console open: no browser could be opened; nothing was signed in", file=sys.stderr)
        return 1
    print(f"opened the console; the link signs in on this PC for {max_age_s // 60} minutes")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("console", help="the web console on this PC")
    sub = p.add_subparsers(dest="console_command", required=True)
    opener = sub.add_parser("open", help="sign in to the console in this PC's browser (prints no credential)")
    opener.add_argument("--port", type=int, default=None, help=f"the api's port on 127.0.0.1 (DSA_API_PORT or {DEFAULT_PORT})")
    opener.add_argument("--env", default=None, help="the env file to read (default DS_AGENTS_HOME/app/.env)")
    opener.add_argument("--probe", action="store_true",
                        help="print an initData for user id 0, which no request accepts, and open nothing")
    opener.set_defaults(func=_open)
