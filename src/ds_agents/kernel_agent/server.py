"""The agent's HTTP server (docs/contracts/M4a.md §4.1, §4.2; M4a-D9; M4-2).

Contract: ``http.server.ThreadingHTTPServer`` on port 8800 inside the container (never published), bearer ``KERNEL_TOKEN`` on
every route; the token is checked before the body is read, and a negative or non-integer
``Content-Length`` is a 400. ``POST /execute`` (``AgentExecute`` -> ``AgentResult``), ``POST /interrupt``
(``{session}`` -> ``{interrupted}``),
``GET /status`` (``{session, cgroup_ok}``). Every answer is ASCII JSON. A failure answers a fixed code, never server text, a
path or a cell's text: 400 ``bad_request``, 401 ``unauthorized``, 404 ``not_found``, 413 ``too_large``, 500
``session_start_failed`` / ``masking_unavailable`` / ``purge_failed`` / ``agent_error`` (sandboxd treats a non-200 as a lost
execute). ``main`` takes ``KERNEL_TOKEN`` out of the environment before anything else, so no child inherits it.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .hardening import HostOps, PurgeError, Reaper, libc_prctl, startup
from .session import BadRequest, MaskingUnavailable, SessionManager, SessionStartError, parse_execute

PORT = 8800
MAX_BODY_BYTES = 4 * 1024 * 1024
log = logging.getLogger("kernel_agent")


def _reply(status: int, payload: Any) -> tuple[int, bytes]:
    return status, json.dumps(payload).encode("ascii")


def _error(status: int, code: str) -> tuple[int, bytes]:
    return _reply(status, {"error": {"code": code}})


class Agent:
    """The routes, without the socket: ``handle`` takes a method, a path, the ``Authorization`` header and the body bytes."""

    def __init__(self, sessions: Any, token: str) -> None:
        self.sessions, self._token = sessions, token

    def authorized(self, authorization: str | None) -> bool:
        expected = f"Bearer {self._token}".encode()
        return authorization is not None and hmac.compare_digest(authorization.encode("utf-8", "replace"), expected)

    def handle(self, method: str, path: str, authorization: str | None, body: bytes) -> tuple[int, bytes]:
        if not self.authorized(authorization):
            return _error(401, "unauthorized")
        route = (method, path)
        if route == ("GET", "/status"):
            return _reply(200, self.sessions.status())
        if route not in (("POST", "/execute"), ("POST", "/interrupt")):
            return _error(404, "not_found")
        try:
            document = json.loads(body)
        except ValueError:
            return _error(400, "bad_request")
        try:
            if path == "/interrupt":
                if not isinstance(document, dict) or set(document) != {"session"} or not isinstance(document["session"], str):
                    return _error(400, "bad_request")
                return _reply(200, {"interrupted": self.sessions.interrupt(document["session"])})
            return _reply(200, self.sessions.execute(parse_execute(document)))
        except BadRequest:
            return _error(400, "bad_request")
        except SessionStartError:
            return _error(500, "session_start_failed")
        except MaskingUnavailable:
            return _error(500, "masking_unavailable")
        except PurgeError:
            return _error(500, "purge_failed")
        except Exception as error:      # the class name is all that is logged: a message could hold cell text
            log.error("agent_error route=%s error=%s", path, type(error).__name__)
            return _error(500, "agent_error")


def make_handler(agent: Agent) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            auth, raw = self.headers.get("Authorization"), self.headers.get("Content-Length") or "0"
            if not agent.authorized(auth):
                status, payload = _error(401, "unauthorized")
            elif not raw.isascii() or not raw.isdigit():
                status, payload = _error(400, "bad_request")
            elif int(raw) > MAX_BODY_BYTES:
                status, payload = _error(413, "too_large")
            else:
                status, payload = agent.handle(self.command, self.path, auth, self.rfile.read(int(raw)))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_DELETE = _serve

        def log_message(self, format: str, *args: Any) -> None:     # request lines are not logged
            return None

    return Handler


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stderr)
    token = os.environ.pop("KERNEL_TOKEN", "")
    if not token:
        log.error("startup_refused reason=no_kernel_token")
        return 2
    ops = HostOps()
    sessions = SessionManager(ops=ops)
    reaper = Reaper(ops)        # a local for the life of serve_forever: the process-wide wakeup fd names its socket (L-94)
    server = startup(ops=ops, signal_mod=signal, prctl=libc_prctl(), reaper=reaper,
                     bind=lambda: ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(Agent(sessions, token))))

    def reap_idle() -> None:
        while True:
            time.sleep(1.0)
            try:
                sessions.reap_idle()
            except Exception as error:
                log.error("idle_reaper_failed error=%s", type(error).__name__)

    threading.Thread(target=reap_idle, name="idle-reaper", daemon=True).start()
    log.info("serving port=%d", PORT)
    server.serve_forever()
    return 0
