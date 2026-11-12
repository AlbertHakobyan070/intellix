"""sandboxd's idle reaper (docs/contracts/M4a.md §3.4 "Idle reaper"; ADR-0008 §1.3 b, "Between executes").

Contract: every ``DSA_SANDBOX_REAP_EVERY_S`` (the caller's schedule), ``reap_pass`` looks at every kernel that is ``ready`` with
no execute queued or running and

- ends one whose last execute ended (or that became ready, when it ran none) more than ``DSA_SANDBOX_IDLE_REAP_S`` ago; and
- ends ("restarts": kernels are caches, the next create starts a fresh one) one that used more than
  ``DSA_SANDBOX_IDLE_CPU_RATE`` CPU-seconds per second since the later of its last execute and the previous pass.

CPU use never counts as activity, so it never postpones the idle reap. The reaper's own reads are kept apart (``idle_mark``) and
never move ``last_read``, the start of the next execute's ``cpu_s_between`` window. Every end is a kill and a forced remove.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("ds_agents.sandboxd")


async def reap_pass(sd: Any) -> None:
    """One pass (``sd`` is the ``Sandboxd``)."""
    cfg, now = sd.cfg, sd.clock()
    await sd.retry_ends()                                         # containers whose kill failed earlier
    for kernel in list(sd.kernels.values()):
        if kernel.state != "ready" or kernel.current is not None or kernel.queue:
            continue
        if now - kernel.last_activity > cfg.idle_reap_s:
            await sd.end_kernel(kernel, "idle_reap")
            continue
        stat = await sd._stats(kernel)
        if stat is None or kernel.ended or kernel.state != "ready" or kernel.current is not None or kernel.queue:
            continue                                              # an execute arrived during the read: its CPU is not idle use
        base = kernel.last_read
        if kernel.idle_mark is not None and (base is None or kernel.idle_mark.at >= base.at):
            base = kernel.idle_mark                                   # the later of the last execute and the previous pass
        kernel.idle_mark = stat
        if base is None or stat.at <= base.at:
            continue
        rate = (stat.cpu_ns - base.cpu_ns) / 1e9 / (stat.at - base.at)       # the window ends at the read itself
        if rate > cfg.idle_cpu_rate:
            # what it used reaches only this log
            log.warning("idle_cpu kernel=%s rate=%.3f: restarting", kernel.kernel_id, rate)
            await sd.end_kernel(kernel, "idle_cpu")
