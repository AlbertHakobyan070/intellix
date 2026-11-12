"""The outbox consumer under kill -9 (docs/contracts/M2a.md §12, M2a-D4): a child process takes a chat row and dies
(``os._exit(137)``) before the send or after it (before the settlement); a second child recovers the row and sends it.

Before the send: exactly one send, one ``done`` row. After the send: the message is sent again (at least once, never lost):
exactly two sends, one ``done`` row."""
import json
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]


def child(dsn: str, mode: str) -> tuple[int, list]:
    done = subprocess.run([sys.executable, "-X", "utf8", "-m", "tests.gateway.consumer_child", dsn, mode], cwd=ROOT,
                          capture_output=True, text=True, timeout=120, check=False)
    return done.returncode, [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


@pytest.mark.parametrize(("mode", "sends"), [("before_send", 1), ("after_send", 2)])
def test_a_consumer_killed_around_the_send_loses_no_message(pg_dsn, mode, sends):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        row = conn.execute("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, payload) "
                           "VALUES ('cmd:1', 'tg.send', 'L1', 'gateway', %s) RETURNING id",
                           (Jsonb({"chat_id": 4242, "text": "your run is cancelled"}),)).fetchone()[0]
        code, first = child(pg_dsn, mode)
        assert code == 137, first
        assert conn.execute("SELECT status FROM core.outbox WHERE id = %s", (row,)).fetchone()[0] == "in_flight"
        code, second = child(pg_dsn, "none")
        assert code == 0, second
        assert ["recovered", 1] in second and ["taken", 1] in second
        sent = [line for line in first + second if line[0] == "sent"]
        assert sent == [["sent", "your run is cancelled"]] * sends
        status, attempts, result = conn.execute("SELECT status, attempts, result FROM core.outbox WHERE id = %s",
                                                (row,)).fetchone()
        assert (status, attempts) == ("done", 2) and set(result) == {"message_id"}
