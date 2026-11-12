"""``dsa`` CLI: ``dsa --version`` and the commands of the ``ds_agents.cli_*`` modules.

``main`` builds the parser, then imports every module ``ds_agents.cli_*`` (``pkgutil.iter_modules`` over the ``ds_agents``
package, in name order) and calls its ``register(subparsers) -> None``; a command sets ``set_defaults(func=handler)`` with
``handler(args) -> int`` as the exit code. A failing import propagates: no command is skipped silently
(docs/contracts/M1.md §10.1).

``dsa doctor`` is ``cli_doctor.py`` (M2-6; docs/contracts/M2a.md §10.6).
"""
from __future__ import annotations

import argparse
import importlib
import pkgutil
from importlib import metadata

import ds_agents


def _load_commands(subparsers: argparse._SubParsersAction) -> None:
    """Import every ``ds_agents.cli_*`` module, in name order, and let it register its commands."""
    for module in sorted(pkgutil.iter_modules(ds_agents.__path__), key=lambda info: info.name):
        if module.name.startswith("cli_"):
            importlib.import_module(f"ds_agents.{module.name}").register(subparsers)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dsa")
    ap.add_argument("--version", action="version", version=f"dsa {metadata.version('ds-agents')}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _load_commands(sub)
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
