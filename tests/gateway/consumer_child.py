"""Child process of ``test_outbox_crash.py`` (docs/contracts/M2a.md §12): recovers and runs the real ``OutboxConsumer`` once
against its own fake Bot API, and dies with ``os._exit(137)`` (no cleanup, as ``kill -9``) at a named point of the first send.

    python -m tests.gateway.consumer_child <conninfo> <none | before_send | after_send>

``before_send``: the row is taken (``in_flight``), the Bot API is not called yet. ``after_send``: Telegram has the message, the
row is not settled. Each message the fake receives is printed as one JSON line ``["sent", text]``; at the end
``["recovered", n]`` and ``["taken", n]``."""
import asyncio
import json
import os
import sys

from psycopg_pool import AsyncConnectionPool

from ds_agents.gateway.outbox_consumer import ChatGate, OutboxConsumer
from tests.gateway.fakebot import OWNER_ID, FakeBotApi, make_bot


class CrashingBot:
    def __init__(self, bot, mode: str) -> None:
        self._bot, self._mode = bot, mode

    async def send_message(self, *args, **kwargs):
        if self._mode == "before_send":
            os._exit(137)
        message = await self._bot.send_message(*args, **kwargs)
        print(json.dumps(["sent", message.text]), flush=True)
        if self._mode == "after_send":
            os._exit(137)
        return message


async def _as_gateway(conn) -> None:
    await conn.execute("SET ROLE dsa_gateway")
    await conn.commit()


async def main(conninfo: str, mode: str) -> None:
    if mode not in ("none", "before_send", "after_send"):
        raise SystemExit(f"unknown crash point {mode!r}")
    pool = AsyncConnectionPool(conninfo, min_size=1, max_size=2, open=False, configure=_as_gateway)
    await pool.open(wait=True)
    try:
        async with make_bot(FakeBotApi()) as bot:
            consumer = OutboxConsumer(pool, CrashingBot(bot, mode), owner_id=OWNER_ID, gate=ChatGate())
            print(json.dumps(["recovered", await consumer.recover()]), flush=True)
            print(json.dumps(["taken", await consumer.run_once()]), flush=True)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
