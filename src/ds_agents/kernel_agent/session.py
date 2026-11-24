"""Sessions: one kernel process per step attempt, at most one live (docs/contracts/M4a.md §4.1, §4.2; M4a-D3, D9, D15; M4-2).

Contract:
- ``parse_execute`` turns the ``POST /execute`` body (``AgentExecute``, §4.2) into a frozen ``AgentExecute`` or raises
  ``BadRequest``. It also computes the setup cell with ``setup_code`` (W0a), which validates ``seed``, ``inputs``,
  ``out_root`` and ``show`` in one place. ``timeout_grace_s`` is a required integer (1..3600; Revision 9): sandboxd sends
  ``DSA_SANDBOX_TIMEOUT_GRACE_S`` because the container env carries no ``DSA_*``.
- ``SessionManager.execute`` runs one cell. A session's first execute purges the container (``hardening.purge``), starts a
  kernel from a spec built in code (never looked up by name) with working directory ``/``, stdout and stderr ``DEVNULL`` and the
  agent's environment without ``KERNEL_TOKEN`` and default signal dispositions (``reset_signals``), runs the setup cell, then
  the caller's cell. An execute for another session ends the current one first. A cell that outlives ``timeout_s`` is
  interrupted; after the grace the process is shut down and the session ends (``status: "timeout"``). A kernel that dies
  mid-cell is ``status: "error"`` / ``KernelDied`` and the session ends. Every end of a session shuts the kernel down and
  purges the container.
- A setup cell that fails (``KernelIsolationError`` included) ends the session and answers ``status: "error"`` with
  ``started`` true and the setup source; the caller's cell never runs.
- ``mask_pii`` loads ``dsa_kernel`` and reaches its engine (``pii.spans("")``) before anything runs; when either fails
  (``ImportError``, ``RuntimeError`` for a missing model, ``OSError``), ``MaskingUnavailable`` is raised and no cell runs.
- Logging is fixed-format lines only: session id, cell id, status and error class names; never cell text or output. The
  convenience notebook is read back with ``json`` and checked with ``nbformat.validator.isvalid`` (which logs nothing), because
  the cell can write that file and nbformat's own reader logs the offending value.
"""
from __future__ import annotations

import errno
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cgroup import Cgroup, Sampler
from .hardening import HostOps, purge, reset_signals
from .outputs import MIN_RESULT_BYTES, Masking, OutputBuilder, load_dsa_kernel, withhold_ename
from .setup import setup_code

log = logging.getLogger("kernel_agent")

KERNEL_ARGV = ["python", "-P", "-s", "-m", "ipykernel_launcher", "-f", "{connection_file}"]   # §4.1
_SESSION = re.compile(r"^run_[0-9A-HJKMNP-TV-Z]{26}:[a-z][a-z0-9_.]*:[1-9][0-9]*(?::checks)?$")  # M5b §13.1, Revision 6
_CELL = re.compile(r"^[a-z0-9_-]{1,64}$")
_RUN = re.compile(r"^run_[0-9A-HJKMNP-TV-Z]{26}$")
_STEP = re.compile(r"^[a-z][a-z0-9_.]*$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_FIELDS = ("session", "cell_id", "code", "timeout_s", "seed", "inputs", "out_root", "mask_pii", "show", "run_id", "step_id",
           "attempt", "image_digest", "session_idle_s", "output_bytes", "image_bytes", "result_bytes", "timeout_grace_s")
TRACEBACK_TAIL_CHARS = 2000
# ponytail: the copy is rewritten whole per execute; above this size it is skipped (upgrade: a sidecar built at session end)
NOTEBOOK_MAX_BYTES = 32 * 1024 * 1024


class BadRequest(ValueError):
    """The ``/execute`` body is not a valid ``AgentExecute``."""


class SessionStartError(RuntimeError):
    """A kernel could not be started or did not become ready."""


class MaskingUnavailable(RuntimeError):
    """``mask_pii`` was asked for and ``dsa_kernel`` could not be imported: nothing ran."""


@dataclass(frozen=True)
class Config:
    work: str = "/work"
    cgroup: str = "/sys/fs/cgroup"
    kernel_cwd: str = "/"
    default_grace_s: float = 30.0
    startup_timeout_s: float = 60.0
    setup_timeout_s: float = 60.0
    shell_reply_s: float = 5.0
    poll_s: float = 0.1


@dataclass(frozen=True)
class AgentExecute:
    session: str
    cell_id: str
    code: str
    timeout_s: int
    seed: int
    inputs: tuple[tuple[str, str], ...]
    out_root: str
    mask_pii: bool
    show: Mapping[str, int | None]   # ShowLimits' four keys; setup_code validates them (M4a Revision 17)
    run_id: str
    step_id: str
    attempt: int
    image_digest: str
    session_idle_s: int
    output_bytes: int
    image_bytes: int
    result_bytes: int
    timeout_grace_s: int
    out_dir: str
    setup_source: str


def _int(body: Mapping[str, Any], name: str, low: int, high: int | None = None) -> int:
    value = body[name]
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise BadRequest(f"{name} is out of range")
    return value


def parse_execute(body: Any) -> AgentExecute:
    if not isinstance(body, dict):
        raise BadRequest("the body is not an object")
    extra = set(body) - set(_FIELDS)
    missing = set(_FIELDS) - set(body)
    if extra or missing:
        raise BadRequest(f"fields: unexpected {sorted(extra)}, missing {sorted(missing)}")
    for name, pattern in (("session", _SESSION), ("cell_id", _CELL), ("run_id", _RUN), ("step_id", _STEP)):
        if not isinstance(body[name], str) or not pattern.fullmatch(body[name]):
            raise BadRequest(f"{name} is malformed")
    if not isinstance(body["code"], str) or not 1 <= len(body["code"]) <= 100_000:
        raise BadRequest("code is malformed")
    if not isinstance(body["mask_pii"], bool) or not isinstance(body["image_digest"], str) or not isinstance(body["show"], dict):
        raise BadRequest("mask_pii, image_digest or show is malformed")
    values = {
        "timeout_s": _int(body, "timeout_s", 1, 86_400), "seed": _int(body, "seed", 0, 2**32 - 1),
        "attempt": _int(body, "attempt", 1), "session_idle_s": _int(body, "session_idle_s", 1),
        "output_bytes": _int(body, "output_bytes", 1), "image_bytes": _int(body, "image_bytes", 1),
        "result_bytes": _int(body, "result_bytes", MIN_RESULT_BYTES),
        "timeout_grace_s": _int(body, "timeout_grace_s", 1, 3600),
    }
    try:
        inputs = tuple((name, sha) for name, sha in body["inputs"])
        out_dir = f"{body['out_root']}/{body['cell_id']}"
        source = setup_code(values["seed"], inputs, out_dir, body["show"])
    except (ValueError, TypeError) as error:
        raise BadRequest(f"setup cell: {error}") from None
    return AgentExecute(
        session=body["session"], cell_id=body["cell_id"], code=body["code"], inputs=inputs, out_root=body["out_root"],
        mask_pii=body["mask_pii"], show=dict(body["show"]), run_id=body["run_id"], step_id=body["step_id"],
        image_digest=body["image_digest"], out_dir=out_dir, setup_source=source, **values)


def jupyter_manager() -> Any:
    """A ``jupyter_client`` ``KernelManager`` whose spec is built here: no kernelspec is looked up by name, so no ``kernel.json``
    on any search path is read. ``kernel_spec`` is overridden (a public property in 8.x) and a spec manager that refuses every
    lookup is installed as well, so a change in ``jupyter_client`` that starts looking something up fails loudly."""
    from jupyter_client.kernelspec import KernelSpec, KernelSpecManager
    from jupyter_client.manager import KernelManager

    spec = KernelSpec(argv=list(KERNEL_ARGV), display_name="Python 3", language="python", name="python3")

    class NoLookup(KernelSpecManager):
        def find_kernel_specs(self) -> dict:
            raise RuntimeError("a kernelspec lookup was attempted")

        def get_kernel_spec(self, kernel_name: str) -> Any:
            raise RuntimeError("a kernelspec lookup was attempted")

        def get_all_specs(self) -> dict:
            raise RuntimeError("a kernelspec lookup was attempted")

    class InCodeManager(KernelManager):
        @property
        def kernel_spec(self) -> Any:
            return spec

    return InCodeManager(kernel_spec_manager=NoLookup())


@dataclass
class _Session:
    id: str
    manager: Any
    client: Any
    idle_limit: int
    last_activity: float
    out_dir: str
    busy: bool = False
    interrupt_requested: bool = False


@dataclass
class _Run:
    status: str                      # ok | error | timeout | died
    reply: dict | None


def _strip(lines: list[str]) -> str:
    return _ANSI.sub("", "\n".join(lines))


def _cut(text: str, limit: int) -> str:
    raw = text.encode("utf-8", "surrogatepass")
    return text if len(raw) <= limit else raw[:limit].decode("utf-8", "ignore")


class SessionManager:
    def __init__(self, *, config: Config | None = None, ops: HostOps | None = None,
                 manager_factory: Callable[[], Any] = jupyter_manager, environ: Mapping[str, str] | None = None,
                 masking_loader: Callable[[], tuple[Any, Any]] = load_dsa_kernel,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.config = config or Config()
        self.ops = ops or HostOps()
        self._factory = manager_factory
        self._environ = dict(os.environ if environ is None else environ)
        self._masking_loader = masking_loader
        self._clock = clock
        self._exec_lock = threading.Lock()
        self._cur: _Session | None = None
        self._cgroup = Cgroup(self.config.cgroup)

    # -- the routes -------------------------------------------------------------------------------------------------------------

    def status(self) -> dict:
        cur = self._cur
        session = None
        if cur is not None:
            session = {"session": cur.id, "idle_s": 0.0 if cur.busy else self._clock() - cur.last_activity, "busy": cur.busy}
        return {"session": session, "cgroup_ok": self._cgroup.ok()}

    def interrupt(self, session: str) -> bool:
        cur = self._cur
        if cur is None or cur.id != session or not cur.busy:
            return False
        cur.interrupt_requested = True
        cur.manager.interrupt_kernel()
        return True

    def reap_idle(self) -> bool:
        if not self._exec_lock.acquire(blocking=False):
            return False
        try:
            cur = self._cur
            if cur is None or cur.busy or self._clock() - cur.last_activity < cur.idle_limit:
                return False
            self._end(cur, "idle")
            return True
        finally:
            self._exec_lock.release()

    def close(self) -> None:
        with self._exec_lock:
            if self._cur is not None:
                self._end(self._cur, "close")

    # -- one execute ------------------------------------------------------------------------------------------------------------

    def execute(self, req: AgentExecute) -> dict:
        masking = None
        if req.mask_pii:
            try:
                pii, aggregate_ok = self._masking_loader()
                pii.spans("")           # the engine is lazy: a missing model must show here, before a cell has run
                masking = (pii, aggregate_ok, req.show)
            except (ImportError, RuntimeError, OSError):
                raise MaskingUnavailable("masking is not available") from None
        with self._exec_lock:
            if self._cur is not None and (self._cur.id != req.session or req.session.endswith(":checks")):
                self._end(self._cur, "switch")
            started = self._cur is None
            if started:
                self._begin(req)
            session = self._cur
            assert session is not None
            session.busy, session.interrupt_requested, session.idle_limit = True, False, req.session_idle_s
            try:
                if started:
                    failed = self._setup(session, req, masking)
                    if failed is not None:
                        return failed
                return self._cell(session, req, started, masking)
            except BaseException as error:      # every end of a session shuts the kernel down: never leave one running unattended
                if self._cur is session:
                    log.error("execute_failed session=%s error=%s", req.session, type(error).__name__)
                    self._end(session, "agent_error")
                raise
            finally:
                session.busy = False
                session.last_activity = self._clock()

    def _kernel_env(self) -> dict[str, str]:
        return {key: value for key, value in self._environ.items() if key != "KERNEL_TOKEN"}

    def _begin(self, req: AgentExecute) -> None:
        purge(self.ops)
        manager = client = None
        try:
            manager = self._factory()
            manager.start_kernel(env=self._kernel_env(), cwd=self.config.kernel_cwd, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, preexec_fn=reset_signals)
            client = manager.client()
            client.start_channels()
            client.wait_for_ready(timeout=self.config.startup_timeout_s)
        except Exception as error:
            log.error("session_start_failed session=%s error=%s", req.session, type(error).__name__)
            self._shutdown(manager, client)
            purge(self.ops)
            raise SessionStartError(type(error).__name__) from None
        self._cur = _Session(req.session, manager, client, req.session_idle_s, self._clock(), req.out_dir)
        log.info("session_started session=%s", req.session)

    def _shutdown(self, manager: Any, client: Any) -> None:
        for what, call in (("stop_channels", getattr(client, "stop_channels", None)),
                           ("shutdown_kernel", (lambda: manager.shutdown_kernel(now=True)) if manager is not None else None)):
            try:
                if call is not None:
                    call()
            except Exception as error:      # the purge that follows kills whatever is left; the class name is all we log
                log.warning("%s_failed error=%s", what, type(error).__name__)

    def _end(self, session: _Session, reason: str) -> None:
        self._cur = None
        self._shutdown(session.manager, session.client)
        purge(self.ops)
        log.info("session_ended session=%s reason=%s", session.id, reason)

    # -- running cells ----------------------------------------------------------------------------------------------------------

    def _run_cell(self, session: _Session, code: str, timeout_s: float, grace_s: float,
                  on_output: Callable[[dict], None] | None) -> _Run:
        client, config = session.client, self.config
        msg_id = client.execute(code, store_history=True, allow_stdin=False, stop_on_error=True)
        deadline = time.monotonic() + timeout_s
        hard: float | None = None
        idle = False
        while True:
            now = time.monotonic()
            if hard is None and now >= deadline:
                session.manager.interrupt_kernel()
                hard = now + grace_s
            if hard is not None and now >= hard:
                break
            try:
                msg = client.get_iopub_msg(timeout=config.poll_s)
            except queue.Empty:
                if not session.manager.is_alive():
                    return _Run("died", None)
                continue
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            kind, content = msg["msg_type"], msg["content"]
            if kind == "status":
                if content.get("execution_state") == "idle":
                    idle = True
                    break
            elif on_output is not None and (out := _nbformat(kind, content)) is not None:
                on_output(out)
        if not idle:
            return _Run("timeout", None)
        reply = None
        try:
            while reply is None:
                msg = client.get_shell_msg(timeout=config.shell_reply_s)
                if msg["parent_header"].get("msg_id") == msg_id:
                    reply = msg["content"]
        except queue.Empty:
            pass
        return _Run("timeout" if hard is not None else ("ok" if reply and reply.get("status") == "ok" else "error"), reply)

    def _error(self, ename: str, evalue: str, traceback: list[str], req: AgentExecute, masking: Any) -> dict:
        ename, evalue, traceback = withhold_ename(ename, evalue, traceback)       # at every policy (Revision 10)
        traceback = [_ANSI.sub("", line) for line in traceback]         # before masking: an escape cannot split a value
        if masking is not None:
            mask = Masking(*masking).text         # windows of at most MASK_CHUNK_CHARS: spaCy refuses 1,000,000 characters
            ename, evalue, traceback = mask(ename), mask(evalue), [mask(line) for line in traceback]
        tail = _strip(traceback)[-TRACEBACK_TAIL_CHARS:]
        return {"ename": _cut(ename, 200), "evalue": _cut(evalue, req.output_bytes),
                "traceback_tail": _cut(tail, req.output_bytes)}

    def _setup(self, session: _Session, req: AgentExecute, masking: Any) -> dict | None:
        run = self._run_cell(session, req.setup_source, self.config.setup_timeout_s, self.config.default_grace_s, None)
        if run.status == "ok":
            return None
        reply = run.reply or {}
        if run.status == "died":
            error = {"ename": "KernelDied", "evalue": "the kernel ended during the setup cell", "traceback_tail": ""}
        elif run.status == "timeout":
            error = {"ename": "KernelSetupTimeout", "evalue": "the setup cell did not finish", "traceback_tail": ""}
        else:
            error = self._error(str(reply.get("ename", "KernelSetupError")), str(reply.get("evalue", "")),
                                list(reply.get("traceback", [])), req, masking)
        log.error("setup_failed session=%s ename=%s", req.session, error["ename"])
        self._end(session, "setup_failed")
        return self._answer("error", [], error, None, True, req, None, None, None, None, None)

    def _cell(self, session: _Session, req: AgentExecute, started: bool, masking: Any) -> dict:
        builder = OutputBuilder(cell_id=req.cell_id, out_dir=self._host(session.out_dir), output_bytes=req.output_bytes,
                                image_bytes=req.image_bytes, result_bytes=req.result_bytes, masking=masking)
        events_before = self._cgroup.events()
        sampler = Sampler(self._cgroup)
        sampler.start()
        t0 = time.monotonic()
        try:
            run = self._run_cell(session, req.code, req.timeout_s, req.timeout_grace_s, builder.add)
        finally:
            mem_peak, mem_need_peak, mem_need_start = sampler.stop()
        duration_ms = int((time.monotonic() - t0) * 1000)
        events_after = self._cgroup.events()
        outputs = builder.finish()
        reply = run.reply or {}
        error = None
        if run.status == "died":
            status = "error"
            error = {"ename": "KernelDied", "evalue": "the kernel process ended during the cell", "traceback_tail": ""}
        elif run.status == "timeout":
            status = "timeout"
        elif run.status == "ok":
            status = "ok"
        else:
            ename = str(reply.get("ename", "KernelNoReply"))
            status = "interrupted" if session.interrupt_requested and ename == "KeyboardInterrupt" else "error"
            error = self._error(ename, str(reply.get("evalue", "")), list(reply.get("traceback", [])), req, masking)
        count = reply.get("execution_count")
        self._notebook(req, outputs, count, duration_ms)
        if run.status in ("timeout", "died"):
            self._end(session, run.status)
        log.info("execute_done session=%s cell=%s status=%s", req.session, req.cell_id, status)
        return self._answer(status, outputs, error, count if isinstance(count, int) else None, started, req,
                            mem_peak, mem_need_peak, mem_need_start, events_before, events_after, duration_ms)

    def _answer(self, status: str, outputs: list[dict], error: dict | None, count: int | None, started: bool, req: AgentExecute,
                mem_peak: int | None, mem_need_peak: int | None, mem_need_start: int | None, events_before: dict | None,
                events_after: dict | None = None, duration_ms: int | None = None) -> dict:
        return {
            "status": status, "outputs": outputs, "error": error, "execution_count": count, "started": started,
            "setup_code": req.setup_source if started else None, "mem_peak": mem_peak, "mem_need_peak": mem_need_peak,
            "mem_need_start": mem_need_start, "agent_duration_ms": duration_ms, "memory_events_before": events_before,
            "memory_events_after": events_after,
        }

    # -- files ------------------------------------------------------------------------------------------------------------------

    def _host(self, path: str) -> Path:
        """``/work/...`` as the agent sees it (a test points ``Config.work`` elsewhere)."""
        return Path(self.config.work + path[len("/work"):])

    def _notebook(self, req: AgentExecute, outputs: list[dict], count: Any, duration_ms: int) -> None:
        """The convenience copy (§4.2): best effort. A failure is logged by class name and never fails the execute.

        ponytail: a cell can swap a path component for a link between this check and the write; the copy is read back only
        through ``json`` and ``isvalid``, and the agent's uid already owns everything a link could reach.
        Upgrade path: descriptor-relative writes."""
        try:
            import nbformat

            run_dir = Path(self.config.work) / "notebooks" / req.run_id
            for part in (run_dir.parent, run_dir):
                if part.is_symlink():
                    raise OSError(errno.ELOOP, "link")
            run_dir.mkdir(parents=True, exist_ok=True)
            path = run_dir / f"{req.step_id}.ipynb"
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise OSError(errno.ELOOP, "link")
            if path.exists() and path.stat().st_size > NOTEBOOK_MAX_BYTES:
                log.warning("notebook_too_large session=%s", req.session)
                return
            if path.exists():
                nb = nbformat.from_dict(json.loads(path.read_text(encoding="utf-8")))
                if nb.get("nbformat") != 4 or not nbformat.validator.isvalid(nb):
                    log.warning("notebook_invalid session=%s", req.session)
                    return
            else:
                nb = nbformat.v4.new_notebook()
            nb.cells.append(nbformat.v4.new_code_cell(
                source=req.code, outputs=[nbformat.from_dict(o) for o in outputs], execution_count=count,
                metadata={"step_id": req.step_id, "attempt": req.attempt, "cell_id": req.cell_id, "seed": req.seed,
                          "image_digest": req.image_digest, "agent_duration_ms": duration_ms}))
            if not nbformat.validator.isvalid(nb):      # nbformat.write would log the cell's text on a failure
                log.warning("notebook_invalid session=%s", req.session)
                return
            nbformat.write(nb, str(path))
        except Exception as error:
            log.warning("notebook_write_failed session=%s error=%s", req.session, type(error).__name__)


def _nbformat(kind: str, content: dict) -> dict | None:
    if kind == "stream":
        if content["name"] not in ("stdout", "stderr"):     # a cell can forge the name: never pass it on
            return None
        return {"output_type": "stream", "name": content["name"], "text": content["text"]}
    if kind == "display_data":
        return {"output_type": "display_data", "data": content["data"], "metadata": content.get("metadata", {})}
    if kind == "execute_result":
        count = content["execution_count"]
        count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
        return {"output_type": "execute_result", "execution_count": count, "data": content["data"],
                "metadata": content.get("metadata", {})}
    if kind == "error":
        return {"output_type": "error", "ename": content["ename"], "evalue": content["evalue"],
                "traceback": list(content["traceback"])}
    return None            # execute_input, clear_output, update_display_data: not outputs of this cell
