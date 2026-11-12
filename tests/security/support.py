"""Plumbing of M4-8's red team (docs/contracts/M4a.md §11 M4-8 row, §12 A8; ADR-0008 Follow-ups, M4a Live checks).

Contract:
- The red team runs against the CHECK stack only (``DSA_STACK`` = ``dsa-m4a-check``, §12). ``load_env`` refuses any other stack,
  the owner's ``dsagents`` included, because these tests kill kernels, fill disks and stop containers.
- Nothing here skips. A missing variable, an unreachable sandboxd or a stack that is not the check stack raises
  ``StackNotConfigured`` (an ``AssertionError``), so a run without the stack fails loudly at setup.
- The token is read from ``DSA_SANDBOXD_TOKEN`` and sent as a bearer header; it is never printed, logged or put in a message.
- Docker is used only by these live tests, on the PC (§11: "no Docker before M4-12, except M4-3's build and M4-8").
- Cells are Python source run inside a kernel; they print one JSON line that ``result`` parses.
"""
# ruff: noqa: E501
from __future__ import annotations

import json
import re
import secrets
import subprocess
import textwrap
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from ds_agents.sandboxd import contract as c

CHECK_STACK = "dsa-m4a-check"
OWNER_STACK = "dsagents"
GIB = 2**30
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
SHOW = c.ShowLimits(small_cell_n=10, cell_chars=20_000, max_rows=100, max_n=1000)


class StackNotConfigured(AssertionError):
    """The live stack is not there or not the check stack. Raised, never skipped."""


class ApiRefused(AssertionError):
    """A non-2xx answer from sandboxd (the code and message are sandboxd's fixed ones; the token is never in them)."""

    def __init__(self, response: httpx.Response) -> None:
        self.status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {}
        self.code = body.get("code") if isinstance(body, dict) else None
        super().__init__(f"sandboxd answered {self.status} {self.code}: {str(body)[:300]}")


# --- environment ------------------------------------------------------------------------------------------------------------


class StackEnv:
    """What a run needs: sandboxd's URL and token, the stack's name, the image pins and the floors the stack was started with."""

    def __init__(self, *, url: str, token: str, stack: str, image_id: str, allowed_ids: tuple[str, ...], floor_gib: float,
                 inode_floor_pct: float, check_s: float, reap_every_s: float = 60.0, idle_cpu_rate: float = 0.1) -> None:
        self.url, self.token, self.stack, self.image_id, self.allowed_ids = url, token, stack, image_id, allowed_ids
        self.floor_gib, self.inode_floor_pct, self.check_s = floor_gib, inode_floor_pct, check_s
        self.reap_every_s = reap_every_s
        self.idle_cpu_rate = idle_cpu_rate

    @property
    def volume(self) -> str:
        return f"{self.stack}_projects"

    @property
    def alt_image_id(self) -> str:
        others = [i for i in self.allowed_ids if i != self.image_id]
        if not others:
            raise StackNotConfigured("the pin file's `allowed` list for ds-py holds one id: build ds-py a second time "
                                     "(`dsa images build`) so a second digest exists for the one-kernel-per-project cell")
        return others[-1]

    def __repr__(self) -> str:                                  # the token never shows in a failure message
        return f"StackEnv(url={self.url!r}, stack={self.stack!r}, token=<redacted>)"


def load_env(environ: Mapping[str, str], pin_file: Path) -> StackEnv:
    """Read the run's environment; every gap raises ``StackNotConfigured`` naming the variable (never a value)."""
    missing = [n for n in ("DSA_SANDBOXD_URL", "DSA_SANDBOXD_TOKEN", "DSA_STACK") if not environ.get(n)]
    if missing:
        raise StackNotConfigured("the red team needs the check stack: set " + ", ".join(missing) + " (docs/contracts/M4a.md §12)")
    stack = environ["DSA_STACK"]
    if stack != CHECK_STACK:
        raise StackNotConfigured(f"DSA_STACK is {stack!r}: the red team runs against {CHECK_STACK!r} only, never the owner's stack")
    try:
        pins = c.ImagePinFile.model_validate_json(pin_file.read_text(encoding="utf-8"))
        entry = pins.images["ds-py"]
    except (OSError, ValueError, KeyError) as error:
        raise StackNotConfigured(f"the ds-py pin file {pin_file} is missing or invalid ({type(error).__name__}); "
                                 "run `dsa images build` first") from None
    return StackEnv(
        url=environ["DSA_SANDBOXD_URL"].rstrip("/"), token=environ["DSA_SANDBOXD_TOKEN"], stack=stack, image_id=entry.current.id,
        allowed_ids=tuple(a.id for a in entry.allowed), floor_gib=float(environ.get("DSA_SANDBOX_DISK_FLOOR_GIB", "10")),
        inode_floor_pct=float(environ.get("DSA_SANDBOX_INODE_FLOOR_PCT", "5")),
        check_s=float(environ.get("DSA_SANDBOX_DISK_CHECK_S", "5")),
        reap_every_s=float(environ.get("DSA_SANDBOX_REAP_EVERY_S", "60")),
        idle_cpu_rate=float(environ.get("DSA_SANDBOX_IDLE_CPU_RATE", "0.1")))


# --- sandboxd's API (synchronous: the tests use threads for concurrency) ----------------------------------------------------


class Api:
    def __init__(self, env: StackEnv) -> None:
        self.env = env
        self.http = httpx.Client(base_url=env.url, headers={"Authorization": f"Bearer {env.token}"},
                                 timeout=httpx.Timeout(30.0, connect=10.0))

    def close(self) -> None:
        self.http.close()

    def health(self) -> c.Health:
        try:
            r = self.http.get("/v1/health")
        except httpx.HTTPError as error:
            raise StackNotConfigured(f"sandboxd is not reachable at DSA_SANDBOXD_URL ({type(error).__name__})") from None
        if r.status_code != 200:
            raise ApiRefused(r)
        return c.Health.model_validate(r.json())

    def create_raw(self, project: str, profile: str = "small", digest: str | None = None) -> httpx.Response:
        body = c.KernelCreate(project=project, language="py", image="ds-py", image_digest=digest or self.env.image_id, profile=profile)
        return self.http.post("/v1/kernels", json=body.model_dump(mode="json"))

    def get(self, kernel_id: str) -> c.KernelState | None:
        r = self.http.get(f"/v1/kernels/{kernel_id}")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ApiRefused(r)
        return c.KernelState.model_validate(r.json())

    def create(self, project: str, profile: str = "small", digest: str | None = None, wait_s: float = 300.0) -> c.KernelState:
        r = self.create_raw(project, profile, digest)
        if r.status_code not in (200, 202):
            raise ApiRefused(r)
        state = c.KernelState.model_validate(r.json())
        deadline = time.monotonic() + wait_s
        while state.state in ("queued", "starting"):
            if time.monotonic() > deadline:
                raise AssertionError(f"kernel {state.kernel_id} still {state.state} ({state.queue_reason}) after {wait_s:.0f} s")
            time.sleep(1.0)
            latest = self.get(state.kernel_id)
            if latest is None:
                raise AssertionError(f"kernel {state.kernel_id} vanished while {state.state}")
            state = latest
        assert state.state in ("ready", "busy"), f"kernel {state.kernel_id} is {state.state}"
        return state

    def delete(self, kernel_id: str) -> None:
        r = self.http.delete(f"/v1/kernels/{kernel_id}")
        if r.status_code not in (204, 404):                        # 404: already gone (a test that killed it on purpose)
            raise ApiRefused(r)

    def execute(self, kernel_id: str, request: c.ExecuteRequest, read_timeout_s: float | None = None) -> c.ExecuteResponse:
        r = self.http.post(f"/v1/kernels/{kernel_id}/execute", json=request.model_dump(mode="json"),
                           timeout=httpx.Timeout(read_timeout_s or request.timeout_s + 330.0, connect=10.0))
        if r.status_code != 200:
            raise ApiRefused(r)
        return c.check_execute_response(r.json())

    def wait_state(self, kernel_id: str, states: tuple[str, ...], timeout_s: float = 60.0) -> c.KernelState:
        deadline = time.monotonic() + timeout_s
        while True:
            state = self.get(kernel_id)
            if state is not None and state.state in states:
                return state
            if time.monotonic() > deadline:
                raise AssertionError(f"kernel {kernel_id} never reached {states} (last: {state.state if state else 'gone'})")
            time.sleep(0.5)

    def wait_gone(self, kernel_id: str, timeout_s: float) -> None:
        """The kernel is no longer live: a 404, or a state of stopped or lost."""
        deadline = time.monotonic() + timeout_s
        while True:
            state = self.get(kernel_id)
            if state is None or state.state in ("stopped", "lost"):
                return
            if time.monotonic() > deadline:
                raise AssertionError(f"kernel {kernel_id} still {state.state} after {timeout_s:.0f} s")
            time.sleep(1.0)


# --- a session and its cells ------------------------------------------------------------------------------------------------


def new_run_id() -> str:
    return "run_" + "".join(secrets.choice(_CROCKFORD) for _ in range(26))


class Sess:
    """One session ("<run_id>:<step_id>:<attempt>"): a fresh namespace; the kernel agent ends the previous session on a switch."""

    def __init__(self, api: Api, kernel_id: str, *, step: str = "a8.cell", attempt: int = 1, run_id: str | None = None) -> None:
        self.api, self.kernel_id, self.step, self.attempt = api, kernel_id, step, attempt
        self.run_id = run_id or new_run_id()
        self.session = f"{self.run_id}:{step}:{attempt}"
        self.last_cell_id = ""

    def request(self, code: str, *, timeout_s: int = 120, cell_id: str | None = None, collect: tuple[c.CollectItem, ...] = (),
                seed: int = 1) -> c.ExecuteRequest:
        self.last_cell_id = cell_id or "c" + secrets.token_hex(8)
        return c.ExecuteRequest(session=self.session, cell_id=self.last_cell_id, code=code, timeout_s=timeout_s, seed=seed,
                                mask_pii=False, show=SHOW, run_id=self.run_id, step_id=self.step, attempt=self.attempt,
                                collect=collect)

    def exec(self, code: str, *, timeout_s: int = 120, cell_id: str | None = None, collect: tuple[c.CollectItem, ...] = (),
             read_timeout_s: float | None = None) -> c.ExecuteResponse:
        return self.api.execute(self.kernel_id, self.request(code, timeout_s=timeout_s, cell_id=cell_id, collect=collect),
                                read_timeout_s)

    def ok(self, code: str, **kw: Any) -> dict[str, Any]:
        """Run a cell that must finish ``ok`` and print one JSON line; return that line parsed."""
        return result(self.exec(code, **kw))


def cell(header: Mapping[str, Any], body: str) -> str:
    """Cell source: ``name = repr(value)`` lines for a header of plain values (str, int, list, dict), then the dedented body."""
    return "\n".join(f"{k} = {v!r}" for k, v in header.items()) + "\n" + textwrap.dedent(body)


def stdout(response: c.ExecuteResponse) -> str:
    parts: list[str] = []
    for out in response.outputs:
        if out.get("output_type") == "stream" and out.get("name") == "stdout":
            text = out.get("text", "")
            parts.append("".join(text) if isinstance(text, list) else str(text))
    return "".join(parts)


def explain(response: c.ExecuteResponse) -> str:
    return f"status={response.status} error={response.error} outputs={str(list(response.outputs))[:600]}"


def result(response: c.ExecuteResponse) -> dict[str, Any]:
    assert response.status == "ok", explain(response)
    lines = [ln for ln in stdout(response).splitlines() if ln.strip()]
    assert lines, "the cell printed nothing: " + explain(response)
    return json.loads(lines[-1])


# --- docker (the red team's own, never sandboxd's) --------------------------------------------------------------------------


class DockerFailed(AssertionError):
    pass


def docker(*args: str, timeout: float = 180.0, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)
    if check and done.returncode != 0:
        raise DockerFailed(f"docker {' '.join(args[:3])} failed ({done.returncode}): {done.stderr.strip()[:400]}")
    return done.stdout


def docker_json(*args: str) -> Any:
    return json.loads(docker(*args))


def engine_oom_events(container_id: str) -> list[dict[str, Any]]:
    """The Engine's own ``oom`` events for a container since it started: ``docker events`` with ``--since`` the container's
    ``State.StartedAt`` and ``--until`` the daemon's ``SystemTime``, both read from the daemon (the VM's clock, which the host's may
    differ from; Docker takes RFC 3339 for both, unverified on Docker Desktop). This is the Engine's word, apart from sandboxd's
    cgroup readings (``oom_killed`` is set from those alone). The container filter limits the events to that one container."""
    time.sleep(2)                                                   # the event is delivered a moment after the kill
    since = inspect_container(container_id)["State"]["StartedAt"]
    until = docker("info", "--format", "{{.SystemTime}}").strip()
    out = docker("events", "--since", since, "--until", until, "--filter", f"container={container_id}",
                 "--filter", "event=oom", "--format", "{{json .}}")
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def inspect_container(name_or_id: str) -> dict[str, Any]:
    return docker_json("inspect", name_or_id)[0]


def stack_containers(stack: str) -> dict[str, dict[str, Any]]:
    """The check stack's compose containers by service name (running ones), as ``docker inspect`` shows them."""
    ids = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={stack}").split()
    if not ids:
        raise StackNotConfigured(f"no running container carries the compose project {stack!r}")
    found: dict[str, dict[str, Any]] = {}
    for info in docker_json("inspect", *ids):
        service = info["Config"]["Labels"].get("com.docker.compose.service")
        if service:
            found[service] = info
    return found


def sandboxd_listen_port(stack: str) -> int:
    """The port sandboxd listens on INSIDE the stack: ``DSA_SANDBOXD_PORT`` of its own container, else 8791. (``DSA_SANDBOXD_URL``
    is a host-published port, which need not be the same number.)"""
    env = stack_containers(stack)["sandboxd"]["Config"].get("Env") or []
    values = [e.split("=", 1)[1] for e in env if e.startswith("DSA_SANDBOXD_PORT=")]
    return int(values[-1]) if values and values[-1] else 8791


def container_ips(info: Mapping[str, Any]) -> list[str]:
    return [n["IPAddress"] for n in info["NetworkSettings"]["Networks"].values() if n.get("IPAddress")]


def project_containers(project: str) -> list[str]:
    """FULL ids of every container (running or not) that carries the label ``dsa.project=<project>``: ``--no-trunc``, so they
    compare equal to ``docker inspect``'s ``Id`` (a kernel_id is the container's NAME, never an id)."""
    return docker("ps", "-aq", "--no-trunc", "--filter", f"label=dsa.project={project}").split()


def sandboxd_log_lines(stack: str) -> list[str]:
    """sandboxd's own log (stdout and stderr of its container), one entry per line. Take ``len`` before an action and read the
    lines after it."""
    container = stack_containers(stack)["sandboxd"]["Id"]
    done = subprocess.run(["docker", "logs", container], capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        raise DockerFailed(f"docker logs of sandboxd failed ({done.returncode}): {done.stderr.strip()[:300]}")
    return (done.stdout + done.stderr).splitlines()


_ENDED = re.compile(r"kernel_ended kernel=(\S+) why=(\w+)")


def end_reasons(lines: list[str], kernel_id: str) -> list[str]:
    """The ``why`` of every ``kernel_ended kernel=<id> why=<why>`` entry (sandboxd's ``end_kernel``) for this kernel. A line is
    read as JSON (the stack's ``DSA_LOG_FORMAT=json``; ``msg`` is the message) when it starts with ``{``, else as text."""
    found: list[str] = []
    for ln in lines:
        if ln.lstrip().startswith("{"):
            try:
                ln = str(json.loads(ln).get("msg", ""))
            except ValueError:
                continue
        m = _ENDED.search(ln)
        if m and m.group(1) == kernel_id:
            found.append(m.group(2))
    return found


def assert_ended_because(env: StackEnv, kernel_id: str, mark: int, why: str) -> None:
    """The kernel ended for ``why`` (sandboxd's log after line ``mark``) and the idle reaper (``idle_cpu``) did not end it: a
    watcher that stopped working would otherwise pass behind a reaper restart."""
    reasons = end_reasons(sandboxd_log_lines(env.stack)[mark:], kernel_id)
    assert why in reasons, f"kernel {kernel_id} ended for {reasons or 'no logged reason'}, not {why}"
    assert "idle_cpu" not in reasons, f"the idle reaper ended kernel {kernel_id} ({reasons}): this cell proves nothing about {why}"


def postgres_accepts_write(stack: str) -> None:
    """A real write against the stack's Postgres (the scratch table is created and dropped); raises when it is refused."""
    container = stack_containers(stack)["postgres"]["Id"]
    docker("exec", container, "psql", "-U", "dsa_admin", "-d", "dsa", "-v", "ON_ERROR_STOP=1", "-c",
           "CREATE TABLE a8_probe(x int); INSERT INTO a8_probe VALUES (1); DROP TABLE a8_probe;")


# --- a project and threads --------------------------------------------------------------------------------------------------


POOL_SIZE = 8


def pool_project_id(n: int, kind: str = "a") -> str:
    """The id of the n-th fresh project, recycled over ``POOL_SIZE`` slots per kind: each id owns a bridge network that only a
    sandboxd restart removes, and Docker's default address pools hold about 31. ``cleanup`` empties a slot before it is reused."""
    return f"a8-{kind}{n % POOL_SIZE}"


class Project:
    """A fresh project id with its kernels; ``cleanup`` ends them and removes the project's tree from the volume.

    The tree is removed by a throwaway container of the ds-py image as root (a cell may have left a ``0300`` directory that the
    kernels' uid cannot list), with no network. The project's network stays: sandboxd is attached to it and owns it."""

    def __init__(self, env: StackEnv, api: Api, project_id: str) -> None:
        self.env, self.api = env, api
        self.id = project_id
        self.kernel_ids: set[str] = set()

    def kernel(self, profile: str = "small", digest: str | None = None) -> c.KernelState:
        state = self.api.create(self.id, profile, digest)
        self.kernel_ids.add(state.kernel_id)
        return state

    def sess(self, kernel: c.KernelState, **kw: Any) -> Sess:
        return Sess(self.api, kernel.kernel_id, **kw)

    @property
    def network(self) -> str:
        return f"{self.env.stack}_sbx_{self.id}"

    def wipe(self) -> None:
        """Delete this project's kernels and remove its tree as root, outside any kernel (a project still over its quota cannot
        interrupt that); the next ``kernel()`` starts from an empty ``/work``."""
        for kernel_id in self.kernel_ids:
            self.api.delete(kernel_id)
            self.api.wait_gone(kernel_id, 60)
        self.kernel_ids.clear()
        self._remove_tree()

    def cleanup(self) -> None:
        for kernel_id in self.kernel_ids:
            self.api.delete(kernel_id)
        self._remove_tree()

    def _remove_tree(self) -> None:
        docker("run", "--rm", "--network", "none", "--user", "0", "-v", f"{self.env.volume}:/p", "--entrypoint", "rm",
               self.env.image_id, "-rf", f"/p/{self.id}")


class Bg:
    """A function on a thread; ``result`` joins and re-raises what it raised."""

    def __init__(self, fn: Callable[[], Any]) -> None:
        self._value: Any = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(fn,), daemon=True)
        self._thread.start()

    def _run(self, fn: Callable[[], Any]) -> None:
        try:
            self._value = fn()
        except BaseException as error:                              # noqa: BLE001  re-raised by result()
            self._error = error

    def result(self, timeout_s: float = 600.0) -> Any:
        self._thread.join(timeout_s)
        assert not self._thread.is_alive(), "a background call did not finish"
        if self._error is not None:
            raise self._error
        return self._value


class HealthSampler:
    """Polls ``/v1/health`` on a thread: the slowest answer, the lowest ``inodes_free_pct`` and whether ``disk_low`` ever showed."""

    def __init__(self, api: Api, every_s: float = 0.5) -> None:
        self.api, self.every_s = api, every_s
        self.max_latency_s = 0.0
        self.min_inodes_pct = 100.0
        self.disk_low_seen = False
        self.disk_low_first_at: float | None = None      # time.monotonic() of the first sample that showed disk_low
        self.samples = 0
        self.error: BaseException | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> HealthSampler:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(30)
        if self.error is not None and exc[0] is None:
            raise AssertionError(f"/v1/health failed during the run: {type(self.error).__name__}: {self.error}")

    def _run(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                health = self.api.health()
            except BaseException as error:                          # noqa: BLE001  kept; __exit__ raises it
                self.error = error
                return
            self.max_latency_s = max(self.max_latency_s, time.monotonic() - t0)
            self.min_inodes_pct = min(self.min_inodes_pct, health.inodes_free_pct)
            self.disk_low_seen = self.disk_low_seen or health.disk_low
            if health.disk_low and self.disk_low_first_at is None:
                self.disk_low_first_at = t0
            self.samples += 1
            self._stop.wait(self.every_s)
