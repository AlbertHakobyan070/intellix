"""Fake driver (contract §5.1): deterministic responses, call recorded before the latency sleep."""
from __future__ import annotations

import asyncio
import time

from .digest import canonical, sha256_hex
from .plan import Plan
from .recorder import Recorder


def call_key(run_id: str, step_id: str, seq: int) -> str:
    return f"{run_id}:{step_id}:{seq}"


def artifact_bytes(step_id: str, inputs: dict[str, str], responses: list[dict]) -> bytes:
    """The one artifact `<step_id>.json` of a calls step (contract §4)."""
    return canonical({"step": step_id, "inputs": inputs, "responses": responses}).encode("ascii")


class FakeDriver:
    def __init__(self, plan: Plan, recorder: Recorder, *, worker_id: str, time_scale: float):
        self.plan = plan
        self.recorder = recorder
        self.worker_id = worker_id
        self.time_scale = time_scale

    def _issue(self, run_id: str, step_id: str, seq: int, input_digests: dict[str, str]) -> tuple[float, dict]:
        calls = self.plan.step(step_id).calls
        if not 1 <= seq <= len(calls):
            raise ValueError(f"step {step_id} has {len(calls)} calls, seq {seq} is out of range")
        spec = calls[seq - 1]
        self.recorder.record_call(run_id, call_key(run_id, step_id, seq), step_id, seq, self.worker_id)
        text = sha256_hex(f"{step_id}:{seq}:{canonical(input_digests)}")
        return spec.latency_s * self.time_scale, {"step": step_id, "seq": seq, "kind": spec.kind, "text": text}

    def call(self, run_id: str, step_id: str, seq: int, *, input_digests: dict[str, str]) -> dict:
        delay, response = self._issue(run_id, step_id, seq, input_digests)
        time.sleep(delay)
        return response

    async def acall(self, run_id: str, step_id: str, seq: int, *, input_digests: dict[str, str]) -> dict:
        delay, response = self._issue(run_id, step_id, seq, input_digests)
        await asyncio.sleep(delay)
        return response
