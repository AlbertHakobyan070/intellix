"""Child process of ``test_pump_crash.py`` (docs/contracts/M2a.md §12): runs the real ``CommandPump`` once and dies with
``os._exit(137)`` (no cleanup, as ``kill -9``) at a named point of the k-th command it applies.

    python -m tests.engine.pump_child <conninfo> <none | before_commit | after_commit> <k>

``before_commit``: after the handler's writes, the settle and the owner notice, before the transaction commits.
``after_commit``: right after the commit, before the nudges. Each nudge the substrate receives is printed as one JSON line:
``["cancel_step", ref, reason]`` or ``["reconcile", run_id]``."""
import asyncio
import json
import os
import sys

from ds_agents.engine.commands import CommandPump, PumpContext


class PrintingSubstrate:
    async def cancel_step(self, ref: str, reason: str) -> None:
        print(json.dumps(["cancel_step", ref, reason]), flush=True)

    async def reconcile(self, run_id: str) -> None:
        print(json.dumps(["reconcile", run_id]), flush=True)


def crash_at(mode: str, k: int) -> None:
    seen = 0
    if mode == "before_commit":
        notify = CommandPump._notify

        async def crashing_notify(self, conn, row, result):
            nonlocal seen
            await notify(self, conn, row, result)
            seen += 1
            if seen == k:
                os._exit(137)
        CommandPump._notify = crashing_notify
    elif mode == "after_commit":
        nudge = CommandPump._nudge

        async def crashing_nudge(self, row, applied):
            nonlocal seen
            seen += 1
            if seen == k:
                os._exit(137)
            await nudge(self, row, applied)
        CommandPump._nudge = crashing_nudge
    elif mode != "none":
        raise SystemExit(f"unknown crash point {mode!r}")


async def main(conninfo: str, mode: str, k: int) -> None:
    crash_at(mode, k)
    pump = CommandPump(PumpContext(conninfo, PrintingSubstrate(), lambda: "free-proxy"))
    try:
        applied = await pump.run_once()
    finally:
        await pump.close()
    print(json.dumps(["applied", applied]), flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], int(sys.argv[3])),
                loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
