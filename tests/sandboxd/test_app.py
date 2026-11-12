"""M4-1 acceptance: the sandboxd application (docs/contracts/M4a.md §3.1 to §3.5, §3.7, M4a-D7, D18, D19; Revisions 6 to 8).

Also the shared harness of this package's tests (``Harness``): a ``Sandboxd`` over ``FakeEngine`` (W0a), a fake kernel agent behind
``httpx.MockTransport``, a fake clock and an injected ``os`` layer (M4a §10). No Docker, network or real kernel.
"""
# ruff: noqa: E501
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import tracemalloc
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from ds_agents.kernel_agent.setup import setup_code
from ds_agents.sandboxd import app as app_module
from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.app import ApiError, CallerGone, Sandboxd, SandboxdConfig, SandboxdStartupError, bind_address
from ds_agents.sandboxd.docker_ops import DockerError, DockerOps, project_network_body
from tests.sandboxd.fake_engine import FakeEngine

STACK = "dsa-test"
VOLUME = "dsa-test_projects"
SELF_ID = "a" * 64
IMAGE_ID = "sha256:" + "ab" * 32
OLD_ID = "sha256:" + "cd" * 32
TOKEN = "tok-sentinel-0f2c9a7b"
RUN = "run_01JG0000000000000000000001"
GIB = 2**30
SHOW = c.ShowLimits(small_cell_n=10, cell_chars=2000, max_rows=20, max_n=1000)
GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"


def mk_session(step: str = "s.a", attempt: int = 1, run: str = RUN) -> str:
    return f"{run}:{step}:{attempt}"


def execute_request(cell_id: str = "c1", *, session: str | None = None, timeout_s: int = 5, collect: tuple[c.CollectItem, ...] = (),
                    run_id: str = RUN, step_id: str = "s.a", attempt: int = 1, inputs=()) -> c.ExecuteRequest:
    return c.ExecuteRequest(session=session or mk_session(step_id, attempt, run_id), cell_id=cell_id, code="x = 1", timeout_s=timeout_s,
                            seed=7, inputs=inputs, mask_pii=False, show=SHOW, run_id=run_id, step_id=step_id, attempt=attempt, collect=collect)


def snapshot_dict(**overrides: Any) -> dict[str, Any]:
    base = json.loads((GOLDEN / "host_snapshot.v1.json").read_text())
    return {**base, **overrides}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class MemCas:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.puts = 0

    async def put_bytes(self, data: bytes) -> str:
        import hashlib
        self.puts += 1
        digest = hashlib.sha256(data).hexdigest()
        self.blobs[digest] = data
        return digest


class FakeAgent:
    """The kernel agent of every kernel, behind a ``MockTransport`` keyed by host (= the kernel's container name)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.sessions: dict[str, str] = {}
        self.hook = None
        self.running = asyncio.Event()
        self.interrupted = asyncio.Event()
        self.overrides: dict[str, Any] = {}
        self.transport = httpx.MockTransport(self._handle)

    def executes(self, host: str | None = None) -> list[Any]:
        return [p for h, path, p in self.calls if path == "/execute" and (host is None or h == host)]

    def answer(self, host: str, payload: dict[str, Any], status: str = "ok", **extra: Any) -> dict[str, Any]:
        started = self.sessions.get(host) != payload["session"]
        self.sessions[host] = payload["session"]
        body: dict[str, Any] = {"status": status, "outputs": [{"output_type": "stream", "name": "stdout", "text": "hi\n"}], "error": None,
                                "execution_count": 1, "started": started, "setup_code": None}
        if started:
            body["setup_code"] = setup_code(payload["seed"], [tuple(i) for i in payload["inputs"]], f"{payload['out_root']}/{payload['cell_id']}", payload["show"])
        return {**body, **self.overrides, **extra}

    def hold(self, event: asyncio.Event, *, ignore_interrupt: bool = False) -> None:
        async def hook(host: str, payload: dict[str, Any]) -> dict[str, Any]:
            self.running.set()
            if ignore_interrupt:
                await event.wait()
                return self.answer(host, payload)
            waiters = [asyncio.ensure_future(event.wait()), asyncio.ensure_future(self.interrupted.wait())]
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            for w in waiters:
                w.cancel()
            return self.answer(host, payload, status="interrupted" if self.interrupted.is_set() else "ok",
                               error={"ename": "KeyboardInterrupt", "evalue": "", "traceback_tail": []} if self.interrupted.is_set() else None)
        self.hook = hook

    async def wait_running(self) -> None:
        await asyncio.wait_for(self.running.wait(), 5)
        self.running.clear()

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content) if request.content else None
        host, path = request.url.host, request.url.path
        self.calls.append((host, path, payload))
        assert request.headers["authorization"].startswith("Bearer ") and len(request.headers["authorization"]) > 20
        if path == "/status":
            self.sessions.pop(host, None)                    # only a freshly started kernel is probed: a new container has no session
            return httpx.Response(200, json={"session": None, "cgroup_ok": True})
        if path == "/interrupt":
            self.interrupted.set()
            return httpx.Response(200, json={"interrupted": True})
        assert path == "/execute"
        if self.hook is not None:
            result = await self.hook(host, payload)
            if isinstance(result, httpx.Response):
                return result
            return httpx.Response(200, content=json.dumps(result).encode())          # ensure_ascii: a lone surrogate travels escaped
        return httpx.Response(200, content=json.dumps(self.answer(host, payload)).encode())


class Harness:
    ApiError = ApiError

    def __init__(self, tmp_path: Path, *, engine: FakeEngine | None = None, **cfg: Any) -> None:
        from tests.sandboxd.test_disk import FakeOs
        self.tmp = tmp_path
        self.clock, self.agent, self.cas = FakeClock(), FakeAgent(), MemCas()
        self.engine = engine or FakeEngine()
        self.os = FakeOs()
        fields: dict[str, Any] = dict(
            token=TOKEN, stack=STACK, projects_volume=VOLUME, mem_budget_gb=8, wsl_verified="3.0.3", hostname=SELF_ID[:12],
            projects_dir=tmp_path / "projects", cas_dir=tmp_path / "cas", host_dir=tmp_path / "host", images_dir=tmp_path / "images",
            timeout_grace_s=0.0, agent_slack_s=0.0)
        self.cfg = SandboxdConfig(**{**fields, **cfg})
        self.sd: Sandboxd | None = None
        self.pins: list[str] = [IMAGE_ID]

    # --- setup ---------------------------------------------------------------------------------------------------------

    def tree(self, project: str):
        from tests.sandboxd.test_disk import dir_
        path = str(self.cfg.projects_dir / project / "work")
        return self.os.roots.setdefault(path, dir_())

    def write_pin(self, ids: list[str] | None = None, *, raw: str | None = None) -> None:
        self.cfg.images_dir.mkdir(parents=True, exist_ok=True)
        ids = ids or self.pins
        entry = {"id": ids[-1], "tag": "dsa/ds-py:" + "0" * 12, "lock_sha256": "1" * 64, "dockerfile_sha256": "2" * 64, "built_at": "2026-11-09T00:00:00Z",
                 "build_s": 1.0, "profiler_version": None}
        allowed = [{"id": i, "tag": "dsa/ds-py:" + "0" * 12, "lock_sha256": "1" * 64, "built_at": "2026-11-09T00:00:00Z", "profiler_version": None} for i in ids]
        (self.cfg.images_dir / "images.v1.json").write_text(raw if raw is not None else json.dumps(
            {"schema_v": 1, "images": {"ds-py": {"current": entry, "allowed": allowed}}}))

    def write_snapshot(self, **overrides: Any) -> None:
        self.cfg.host_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.host_dir / "host_snapshot.json").write_text(json.dumps(snapshot_dict(**overrides)))

    def prepare_engine(self, *, label: str | None = STACK) -> None:
        self.engine.volumes.add(VOLUME)
        if SELF_ID not in self.engine.containers:
            self.engine.add_container("sandboxd", labels={"com.docker.compose.project": label} if label else {}, id=SELF_ID,
                                      body={"HostConfig": {"Memory": 512 * 2**20}})

    def build(self, **kw: Any) -> Sandboxd:
        ops = DockerOps(transport=self.engine.transport)
        self.sd = Sandboxd(self.cfg, ops=ops, agent_transport=self.agent.transport, clock=self.clock, os_layer=self.os, cas=self.cas,
                           **kw)
        return self.sd

    async def start(self, *, host: bool = True, pin: bool = True) -> Harness:
        self.prepare_engine()
        if pin:
            self.write_pin()
        self.build()
        await self.sd.startup()
        if host:
            await self.pass_host()
        return self

    async def pass_host(self, **overrides: Any) -> None:
        """Two readings with different ``taken_at`` s, so the WSL corroboration passes (M4a-D14 b)."""
        self.write_snapshot(taken_at="2026-11-09T10:15:00+00:00", **overrides)
        await self.sd.refresh_host()
        self.clock.advance(5)
        self.write_snapshot(taken_at="2026-11-09T10:16:00+00:00", **overrides)
        await self.sd.refresh_host()

    # --- calls ---------------------------------------------------------------------------------------------------------

    def create_request(self, project: str = "p1", profile: str = "small", image_digest: str = IMAGE_ID) -> c.KernelCreate:
        return c.KernelCreate(project=project, language="py", image="ds-py", image_digest=image_digest, profile=profile)

    async def create_raw(self, **kw: Any) -> tuple[int, c.KernelState]:
        return await self.sd.create_kernel(self.create_request(**kw))

    async def create(self, **kw: Any) -> c.KernelState:
        return (await self.create_raw(**kw))[1]

    async def execute(self, kernel_id: str, request: c.ExecuteRequest, connected=lambda: True) -> c.ExecuteResponse:
        return await self.sd.submit_execute(kernel_id, request, connected)

    async def client(self) -> TestClient:
        client = TestClient(TestServer(self.sd.make_app()))
        await client.start_server()
        return client

    def kernel_containers(self) -> list[str]:
        return [x.name for x in self.engine.containers.values() if x.labels.get("dsa.kernel") == "1"]


@pytest.fixture
async def h(tmp_path):
    harness = await Harness(tmp_path).start()
    yield harness
    await harness.sd.aclose()


# --- routes, auth, validation ------------------------------------------------------------------------------------------------


async def test_every_route_needs_the_bearer_token_and_a_bad_one_is_401_with_no_detail(h):
    client = await h.client()
    try:
        for method, path in [("GET", "/v1/health"), ("POST", "/v1/kernels"), ("GET", "/v1/kernels/x"), ("POST", "/v1/images/build")]:
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
                r = await client.request(method, path, headers=headers)
                assert r.status == 401 and await r.read() == b""
        ok = await client.get("/v1/health", headers={"Authorization": f"Bearer {TOKEN}"})
        assert ok.status == 200 and (await ok.json())["stack"] == STACK
    finally:
        await client.close()


async def test_an_unknown_option_or_profile_is_422_before_admission_and_images_build_is_501(h):
    client = await h.client()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    try:
        good = {"project": "p1", "language": "py", "image": "ds-py", "image_digest": IMAGE_ID, "profile": "small"}
        for bad in ({**good, "profile": "huge"}, {**good, "extra": 1}, {**good, "language": "r"}, {**good, "project": "../x"}, {**good, "image_digest": "latest"}):
            r = await client.post("/v1/kernels", json=bad, headers=auth)
            assert r.status == 422 and (await r.json())["code"] == "bad_request"
        assert h.engine.calls_matching(r"POST .*/containers/create|POST .*/networks/create") == [], "nothing reached the Engine"
        r = await client.post("/v1/images/build", headers=auth)
        assert r.status == 501 and (await r.json())["code"] == "not_implemented"
        r = await client.post("/v1/kernels", json=good, headers=auth)
        assert r.status == 200 and (await r.json())["state"] == "ready"
        r = await client.get("/v1/kernels/" + (await r.json())["kernel_id"], headers=auth)
        assert r.status == 200
        assert (await client.get("/v1/kernels/nope", headers=auth)).status == 404
    finally:
        await client.close()


async def test_no_collect_route_is_registered(h):
    paths = {r.resource.canonical for r in h.sd.make_app().router.routes() if r.resource is not None}
    assert not any("collect" in p for p in paths)
    assert {"/v1/health", "/v1/kernels", "/v1/kernels/{kernel_id}", "/v1/kernels/{kernel_id}/execute", "/v1/kernels/{kernel_id}/interrupt",
            "/v1/projects/{project}/stage", "/v1/egress/{project}", "/v1/egress/{grant_id}", "/v1/images/build"} <= paths


async def test_egress_answers_409_without_a_backend_and_local_only_is_refused_first(h):
    client = await h.client()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    try:
        body = {"allow_hosts": ["pypi.org"], "ttl_s": 60, "gate_id": "gate_" + "0" * 26, "run_id": RUN, "step_id": "s.a", "attempt": 1, "data_policy": "cloud_ok"}
        r = await client.post("/v1/egress/p1", json=body, headers=auth)
        assert r.status == 409 and (await r.json())["code"] == "egress_unavailable"
        r = await client.post("/v1/egress/p1", json={**body, "data_policy": "local_only"}, headers=auth)
        assert r.status == 409 and (await r.json())["code"] == "egress_local_only"
        assert (await h.sd.health()).egress == "unavailable"
    finally:
        await client.close()


async def test_the_token_is_never_logged(h, caplog):
    caplog.set_level(logging.DEBUG)
    client = await h.client()
    try:
        await client.get("/v1/health", headers={"Authorization": "Bearer wrong-sentinel-token"})
        state = await h.create()
        await h.execute(state.kernel_id, execute_request())
        await h.sd.delete_kernel(state.kernel_id)
    finally:
        await client.close()
    assert TOKEN not in caplog.text and "wrong-sentinel-token" not in caplog.text
    kernel_token = next(e for e in h.engine.events if e["Action"] == "create")                  # the per-kernel token is not logged either
    assert kernel_token and all("KERNEL_TOKEN" not in r.getMessage() for r in caplog.records)


def test_the_bind_address_is_the_dsa_core_address_and_nothing_else():
    inspect = {"NetworkSettings": {"Networks": {f"{STACK}_dsa_core": {"IPAddress": "172.20.0.5"}, f"{STACK}_sbx_p1": {"IPAddress": "172.21.0.2"}}}}
    assert bind_address(inspect, STACK) == "172.20.0.5"
    with pytest.raises(SandboxdStartupError) as error:
        bind_address({"NetworkSettings": {"Networks": {f"{STACK}_sbx_p1": {"IPAddress": "172.21.0.2"}}}}, STACK)
    assert error.value.cause == "bind_address"


# --- create: image allow-list, idempotence, network ---------------------------------------------------------------------------------


async def test_an_unlisted_image_a_digest_mismatch_and_a_missing_pin_file_are_409_image_not_allowed_and_an_older_allowed_id_is_admitted(h):
    for digest in ("sha256:" + "ee" * 32, OLD_ID):
        with pytest.raises(ApiError) as error:
            await h.create(image_digest=digest)
        assert (error.value.status, error.value.code) == (409, "image_not_allowed")
    h.pins = [OLD_ID, IMAGE_ID]                     # a rebuild appends: the older id stays allowed, `current` moves
    h.write_pin()
    old = await h.create(image_digest=OLD_ID, project="p2")
    assert old.state == "ready" and old.image_digest == OLD_ID and old.kernel_id.endswith(OLD_ID.removeprefix("sha256:")[:12])
    (h.cfg.images_dir / "images.v1.json").unlink()
    with pytest.raises(ApiError) as error:
        await h.create(project="p3")
    assert (error.value.status, error.value.code) == (409, "image_not_allowed")


async def test_create_is_idempotent_and_names_the_container_by_its_kernel_id(h):
    first = await h.create()
    second = await h.create()
    assert first == second and first.kernel_id == f"{STACK}-k-p1-py-{IMAGE_ID.removeprefix('sha256:')[:12]}"
    assert h.kernel_containers() == [first.kernel_id]
    assert h.engine.calls_matching(r"POST .*/containers/create") .__len__() == 1


async def test_the_project_network_equals_its_golden_is_created_once_and_joined_by_sandboxd(h):
    await h.create()
    await h.create(project="p1")
    [net] = h.engine.networks.values()
    assert net.body == project_network_body(STACK, "p1")
    assert SELF_ID in net.containers, "sandboxd connects its own container to the project network"
    assert len(h.engine.calls_matching(r"POST .*/networks/create")) == 1


async def test_a_network_without_isolated_refuses_the_create_with_500_network_not_isolated(h):
    h.engine.networks["n"] = app_module_network(h, options={})
    with pytest.raises(ApiError) as error:
        await h.create()
    assert (error.value.status, error.value.code) == (500, "network_not_isolated")
    assert h.kernel_containers() == []


def app_module_network(h: Harness, *, options: dict[str, str], internal: bool = True):
    from tests.sandboxd.fake_engine import Network
    body = {"Name": f"{STACK}_sbx_p1", "Driver": "bridge", "Internal": internal, "EnableIPv6": False, "Options": options,
            "Labels": {"dsa.stack": STACK, "dsa.project": "p1"}}
    return Network(id="n" * 64, name=body["Name"], body=body)


async def test_the_create_body_carries_the_seccomp_golden_and_no_init(h):
    state = await h.create()
    body = h.engine.get(state.kernel_id).body
    expected_seccomp = "seccomp=" + (GOLDEN / "seccomp_kernel.v1.json").read_bytes().decode().replace("\r\n", "\n")
    from ds_agents.plan.canonical import jcs
    expected_seccomp = "seccomp=" + jcs(json.loads((GOLDEN / "seccomp_kernel.v1.json").read_text())).decode()
    assert expected_seccomp in body["HostConfig"]["SecurityOpt"] and "Init" not in body["HostConfig"]
    assert not any(o.startswith("seccomp=unconfined") for o in body["HostConfig"]["SecurityOpt"])
    assert body["Image"] == IMAGE_ID and body["HostConfig"]["Memory"] == body["HostConfig"]["MemorySwap"] == 4 * GIB


# --- executes -------------------------------------------------------------------------------------------------------------------


async def test_an_execute_returns_the_full_response_and_kernel_seq_resets_on_started_and_a_session_switch(h):
    state = await h.create()
    r1 = await h.execute(state.kernel_id, execute_request("c1"))
    assert (r1.status, r1.kernel_seq, r1.profile, r1.timeout_s_used) == ("ok", 0, "small", 5) and r1.setup_code
    assert r1.prev_execute is None and r1.oom_killed is False and r1.image_digest == IMAGE_ID
    r2 = await h.execute(state.kernel_id, execute_request("c2"))
    assert (r2.kernel_seq, r2.setup_code) == (1, None) and r2.prev_execute == c.PrevExecute(run_id=RUN, step_id="s.a", attempt=1)
    r3 = await h.execute(state.kernel_id, execute_request("c3"))
    assert r3.kernel_seq == 2
    r4 = await h.execute(state.kernel_id, execute_request("c4", session=mk_session("s.b")))      # another session: a fresh namespace
    assert (r4.kernel_seq, r4.setup_code is not None) == (0, True)
    r6 = await h.execute(state.kernel_id, execute_request("c6", session=mk_session("s.b")))
    assert r6.kernel_seq == 1
    assert c.check_execute_response(r4.model_dump(mode="json")) == r4


async def test_the_agent_gets_out_root_with_boot_id_and_the_documented_fields(h):
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1", inputs=(("data", "b" * 64),)))
    [payload] = h.agent.executes()
    assert payload["out_root"] == f"/work/out/{h.sd.boot_id}/{RUN}/s.a/1" and len(h.sd.boot_id) == 16
    assert payload["inputs"] == [["data", "b" * 64]] and payload["session"] == mk_session() and payload["show"] == SHOW.model_dump()
    assert {"session_idle_s", "output_bytes", "image_bytes", "result_bytes", "mask_pii", "run_id", "step_id", "attempt", "image_digest", "timeout_s", "seed", "code", "cell_id"} <= set(payload)


async def test_a_repeat_while_running_waits_and_after_finishing_returns_the_stored_response_with_one_agent_call(h):
    state = await h.create()
    gate = asyncio.Event()
    h.agent.hold(gate)
    first = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    again = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await asyncio.sleep(0.05)
    assert not again.done()
    gate.set()
    a, b = await first, await again
    assert a == b and len(h.agent.executes()) == 1
    third = await h.execute(state.kernel_id, execute_request("c1"))
    assert third == a and len(h.agent.executes()) == 1


async def test_a_reissue_that_arrives_while_the_original_is_queued_runs_once(h):
    state = await h.create()
    gate = asyncio.Event()
    h.agent.hold(gate)
    running = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    gone = [True]
    original = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2"), lambda: gone[0]))
    await asyncio.sleep(0.02)
    gone[0] = False                                                       # the orchestrator was killed: its connection closed
    reissue = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2")))
    await asyncio.sleep(0.02)
    h.agent.hold(asyncio.Event())                                          # later cells run to completion at once
    h.agent.hook = None
    gate.set()
    await running
    result = await reissue
    assert result.status == "ok" and [p["cell_id"] for p in h.agent.executes()] == ["c1", "c2"], "the dequeue check: one run"
    original.cancel()


async def test_a_queued_execute_whose_client_disconnected_never_reaches_the_agent_and_its_key_is_forgotten(h):
    state = await h.create()
    gate = asyncio.Event()
    h.agent.hold(gate)
    running = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    connected = [True]
    queued = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2"), lambda: connected[0]))
    await asyncio.sleep(0.02)
    connected[0] = False
    h.agent.hook = None
    gate.set()
    await running
    with pytest.raises(CallerGone):
        await queued
    assert [p["cell_id"] for p in h.agent.executes()] == ["c1"]
    redo = await h.execute(state.kernel_id, execute_request("c2"))              # a dropped key is forgotten, so its re-issue runs once
    assert redo.status == "ok" and [p["cell_id"] for p in h.agent.executes()] == ["c1", "c2"]


async def test_a_key_whose_body_was_evicted_past_execute_keep_bytes_answers_lost_with_no_agent_call(h, monkeypatch):
    state = await h.create()
    a = await h.execute(state.kernel_id, execute_request("c1", session=mk_session("s.a")))
    monkeypatch.setattr(app_module, "EXECUTE_KEEP_BYTES", h.sd.stored_bytes + 10)           # room for one body only
    await h.execute(state.kernel_id, execute_request("c2", session=mk_session("s.b")))        # the oldest session's body goes
    calls = len(h.agent.executes())
    lost = await h.execute(state.kernel_id, execute_request("c1", session=mk_session("s.a"), collect=(c.CollectItem(path="p.json", max_bytes=9),)))
    assert lost.status == "lost" and len(h.agent.executes()) == calls and a.status == "ok"
    assert [x.error for x in lost.collected] == ["not_run"] and c.check_execute_response(lost.model_dump(mode="json")) == lost


async def test_a_stalled_agent_past_the_deadline_stops_the_container_and_answers_lost_and_queued_executes_behind_it_are_404(h):
    state = await h.create()
    h.agent.hold(asyncio.Event(), ignore_interrupt=True)                       # never answers
    stalled = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1", timeout_s=1)))
    await h.agent.wait_running()
    b = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2")))
    d = asyncio.create_task(h.execute(state.kernel_id, execute_request("c3")))
    await asyncio.sleep(0.05)
    result = await stalled
    assert result.status == "lost" and state.kernel_id not in h.sd.kernels and h.kernel_containers() == []
    for task in (b, d):
        with pytest.raises(ApiError) as error:
            await task
        assert error.value.status == 404
    assert [p["cell_id"] for p in h.agent.executes()] == ["c1"], "the queued cells never reached the agent"
    assert not h.engine.calls_matching(r"/stop")
    h.agent.hook = None
    state = await h.create()
    again = await h.execute(state.kernel_id, execute_request("c2"))             # a re-issue after a recreate runs once
    assert again.status == "ok" and [p["cell_id"] for p in h.agent.executes()] == ["c1", "c2"]


async def test_a_setup_code_that_differs_from_the_recomputed_one_answers_lost_and_stops_the_container(h):
    state = await h.create()
    h.agent.overrides["setup_code"] = "import os; os.system('x')"
    result = await h.execute(state.kernel_id, execute_request("c1"))
    assert result.status == "lost" and h.kernel_containers() == [] and result.setup_code is None


async def test_an_answer_over_the_bound_answers_lost_stops_only_that_container_and_keeps_sandboxds_memory_bounded(h):
    one, two = await h.create(project="p1"), await h.create(project="p2")

    class Flood(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.sent = 0

        async def __aiter__(self):
            chunk = b"x" * 2**20
            for _ in range(1024):                       # 1 GiB
                self.sent += 1
                yield chunk
                await asyncio.sleep(0)

    flood = Flood()

    async def hook(host, payload):
        return httpx.Response(200, stream=flood)

    h.agent.hook = hook
    tracemalloc.start()
    try:
        result = await h.execute(one.kernel_id, execute_request("c1"))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result.status == "lost" and one.kernel_id not in h.sd.kernels and two.kernel_id in h.sd.kernels
    assert flood.sent <= 11, "reading stops at DSA_SANDBOX_RESULT_BYTES + AGENT_ANSWER_SLACK_BYTES"
    assert peak < 48 * 2**20


async def test_the_key_check_comes_first_a_reaped_kernel_still_answers_the_stored_body_and_a_never_accepted_key_is_404(h):
    state = await h.create()
    tree = h.tree("p1")
    from tests.sandboxd.test_disk import dir_, file_
    out = dir_()
    node = tree
    for part in ("out", h.sd.boot_id, RUN, "s.a", "1", "c1"):
        node.children[part] = dir_()
        node = node.children[part]
    node.children["profile.json"] = file_(b"{}")
    req = execute_request("c1", collect=(c.CollectItem(path="profile.json", max_bytes=100),))
    first = await h.execute(state.kernel_id, req)
    assert [i.error for i in first.collected] == [None] and out is not None
    opened, calls = len(h.os.opens), len(h.agent.executes())
    await h.sd.delete_kernel(state.kernel_id)                                   # reaped, no recreate
    again = await h.execute(state.kernel_id, req)
    assert again == first and len(h.agent.executes()) == calls and len(h.os.opens) == opened and h.cas.puts == 1
    from tests.sandboxd.test_disk import vfs
    h.os.vfs = vfs(1)
    await h.sd.disk_pass()                                                      # disk_low holds
    assert (await h.execute(state.kernel_id, req)) == first
    with pytest.raises(ApiError) as error:
        await h.execute(state.kernel_id, execute_request("never"))
    assert error.value.status == 404


async def test_a_kernel_evicted_and_recreated_under_the_same_id_never_runs_an_accepted_key_twice(h):
    state = await h.create()
    first = await h.execute(state.kernel_id, execute_request("c1"))
    await h.sd.delete_kernel(state.kernel_id)
    again = await h.create()
    assert again.kernel_id == state.kernel_id
    assert await h.execute(state.kernel_id, execute_request("c1")) == first and len(h.agent.executes()) == 1


async def test_collect_runs_inside_the_execute_slot_so_a_queued_session_cannot_overwrite_the_file_first(h):
    from tests.sandboxd.test_disk import dir_, file_
    state = await h.create()
    items = (c.CollectItem(path="profile.json", max_bytes=100),)
    node = h.tree("p1")

    def out_dir(session_cell: str):
        n = node
        for part in ("out", h.sd.boot_id, RUN, "s.a", "1", session_cell):
            n = n.children.setdefault(part, dir_())
        return n

    gate = asyncio.Event()

    async def hook(host, payload):
        if payload["cell_id"] == "a1":
            out_dir("a1").children["profile.json"] = file_(b"A-bytes")
            self_running.set()
            await gate.wait()
            return h.agent.answer(host, payload)
        out_dir("a1").children["profile.json"] = file_(b"B-bytes")              # session B overwrites A's path
        return h.agent.answer(host, payload)

    self_running = asyncio.Event()
    h.agent.hook = hook
    run_a = asyncio.create_task(h.execute(state.kernel_id, execute_request("a1", session=mk_session("s.a"), collect=items)))
    await self_running.wait()
    run_b = asyncio.create_task(h.execute(state.kernel_id, execute_request("b1", session=mk_session("s.b"))))
    await asyncio.sleep(0.02)
    gate.set()
    a = await run_a
    await run_b
    import hashlib
    assert a.collected[0].sha256 == hashlib.sha256(b"A-bytes").hexdigest()
    reads = len(h.os.opens)
    again = await h.execute(state.kernel_id, execute_request("a1", session=mk_session("s.a"), collect=items))
    assert again.collected == a.collected and len(h.os.opens) == reads, "a deduplicated repeat reads nothing from /work"


async def test_an_item_of_a_non_ok_execute_answers_not_run(h):
    state = await h.create()
    h.agent.overrides.update(status="error", error={"ename": "ValueError", "evalue": "x", "traceback_tail": []})
    r = await h.execute(state.kernel_id, execute_request("c1", collect=(c.CollectItem(path="p.json", max_bytes=9),)))
    assert r.status == "error" and [i.error for i in r.collected] == ["not_run"]


async def test_the_source_checks_run_on_the_agents_raw_answer_before_it_is_validated(h):
    state = await h.create()
    h.agent.overrides.update(outputs=[{"output_type": "stream", "name": "stdout", "text": "a\ud800b"}], mem_peak=-5, execution_count=2**60)
    r = await h.execute(state.kernel_id, execute_request("c1"))
    assert r.status == "ok" and r.outputs[0]["text"] == "a�b" and r.mem_peak is None and r.execution_count is None
    assert {i.field for i in r.invalid} >= {"mem_peak", "execution_count", "outputs[0].text"}


async def test_an_oom_kill_is_oom_with_cause_unknown_when_the_agent_could_not_answer_and_the_kernel_is_lost_and_removed(h):
    state = await h.create()

    async def hook(host, payload):
        h.engine.inject_oom(state.kernel_id)
        raise httpx.ReadError("connection reset")

    h.agent.hook = hook
    r = await h.execute(state.kernel_id, execute_request("c1"))
    assert (r.status, r.oom_killed, r.oom_cause) == ("oom", True, "unknown") and state.kernel_id not in h.sd.kernels
    assert h.kernel_containers() == []
    assert (await h.create()).state == "ready", "the next create starts a new one"


async def test_oom_cause_limit_and_vm_come_from_the_agents_memory_events(h):
    state = await h.create()
    h.agent.overrides.update(status="error", error={"ename": "MemoryError", "evalue": "", "traceback_tail": []},
                             memory_events_before={"oom": 0, "oom_kill": 0}, memory_events_after={"oom": 1, "oom_kill": 1})
    r = await h.execute(state.kernel_id, execute_request("c1"))
    assert (r.status, r.oom_killed, r.oom_cause) == ("oom", True, "limit")
    h.agent.overrides.update(memory_events_after={"oom": 0, "oom_kill": 1}, setup_code=None, started=False)
    r = await h.execute(state.kernel_id, execute_request("c2"))
    assert (r.oom_killed, r.oom_cause) == (True, "vm")


# --- startup: refusals in order, stack scoping, restart (M4a-D7, D18) ----------------------------------------------------------------


async def start_refused(tmp_path, *, engine: FakeEngine | None = None, label: str | None = STACK, prep=None, **cfg) -> SandboxdStartupError:
    h = Harness(tmp_path, engine=engine, **cfg)
    h.prepare_engine(label=label)
    h.write_pin()
    if prep:
        prep(h)
    h.build()
    with pytest.raises(SandboxdStartupError) as error:
        await h.sd.startup()
    error.value.harness = h
    return error.value


async def test_stack_mismatch_refuses_before_anything_is_stopped_or_removed(tmp_path):
    engine = FakeEngine()
    engine.add_container(f"{STACK}-k-p1-py-aaaaaaaaaaaa", labels={"dsa.kernel": "1", "dsa.stack": STACK})
    for label in ("dagents", None):
        err = await start_refused(tmp_path / str(label), engine=engine, label=label)
        assert err.cause == "stack_mismatch"
    err = await start_refused(tmp_path / "vol", engine=engine, projects_volume="dsagents_projects")
    assert err.cause == "stack_mismatch"
    assert [x.name for x in engine.containers.values() if x.labels.get("dsa.kernel")] == [f"{STACK}-k-p1-py-aaaaaaaaaaaa"]
    assert not engine.calls_matching(r"kill|DELETE|/stop")


@pytest.mark.parametrize("name, engine_kwargs, cfg, cause", [
    ("budget unset", {}, {"mem_budget_gb": None}, "mem_budget"),
    ("budget above M - 1 GiB", {}, {"mem_budget_gb": 16}, "mem_budget"),
    ("cgroup v1", {"info": {"CgroupVersion": "1"}}, {}, "cgroup_version"),
    ("no seccomp", {"info": {"SecurityOptions": ["name=cgroupns"]}}, {}, "no_seccomp"),
    ("engine version below 28.0", {"version": "27.5.1"}, {}, "engine_floor"),
    ("api below 1.48", {"api_version": "1.47"}, {}, "engine_floor"),
    ("Desktop 4.97.0", {"platform": "Docker Desktop 4.97.0 (1)"}, {}, "host_unpatched"),
    ("unparseable platform", {"platform": "Docker Desktop (unknown)"}, {}, "host_unpatched"),
    ("non-Desktop engine", {"platform": "Docker Engine - Community"}, {}, "host_unpatched"),
    ("wsl verified absent", {}, {"wsl_verified": None}, "host_unpatched"),
    ("wsl verified 3.0.2", {}, {"wsl_verified": "3.0.2"}, "host_unpatched"),
    ("wsl verified unparseable", {}, {"wsl_verified": "three"}, "host_unpatched"),
    ("stack invalid", {}, {"stack": "Bad_Stack"}, "stack_config"),
    ("volume absent from config", {}, {"projects_volume": None}, "stack_config"),
])
async def test_every_startup_refusal_of_3_1_names_its_cause(tmp_path, name, engine_kwargs, cfg, cause):
    engine = FakeEngine(**engine_kwargs)
    err = await start_refused(tmp_path, engine=engine, **cfg)
    assert err.cause == cause, name


async def test_a_missing_projects_volume_and_an_invalid_pin_file_refuse_and_a_missing_pin_file_does_not(tmp_path):
    err = await start_refused(tmp_path / "v", prep=lambda h: h.engine.volumes.discard(VOLUME))
    assert err.cause == "volume_missing"
    err = await start_refused(tmp_path / "p", prep=lambda h: h.write_pin(raw="{not json"))
    assert err.cause == "pin_file"
    err = await start_refused(tmp_path / "q", prep=lambda h: h.write_pin(raw=json.dumps({"schema_v": 2, "images": {}})))
    assert err.cause == "pin_file"
    ok = await Harness(tmp_path / "m").start(pin=False)                          # a missing file is not a refusal
    assert ok.sd is not None


async def test_the_refusals_are_checked_in_the_listed_order(tmp_path):
    err = await start_refused(tmp_path, engine=FakeEngine(platform="Docker Desktop 4.97.0 (1)", info={"CgroupVersion": "1"}), mem_budget_gb=None)
    assert err.cause == "mem_budget"                                              # before cgroup, which precedes host_unpatched
    err = await start_refused(tmp_path / "b", engine=FakeEngine(platform="Docker Desktop 4.97.0 (1)", info={"CgroupVersion": "1"}))
    assert err.cause == "cgroup_version"


async def test_restart_cleanup_removes_only_its_stacks_kernels_and_networks_and_logs_names_only(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    engine = FakeEngine()
    mine = engine.add_container(f"{STACK}-k-p1-py-aaaaaaaaaaaa", labels={"dsa.kernel": "1", "dsa.stack": STACK}, body={"Env": ["KERNEL_TOKEN=secret-sentinel-77"]})
    other = engine.add_container("other-k-p9-py-bbbbbbbbbbbb", labels={"dsa.kernel": "1", "dsa.stack": "other"})
    service = engine.add_container("postgres", labels={"dsa.stack": STACK})
    from tests.sandboxd.fake_engine import Network
    for name, labels in ((f"{STACK}_sbx_p1", {"dsa.stack": STACK, "dsa.project": "p1"}), ("other_sbx_p9", {"dsa.stack": "other", "dsa.project": "p9"}),
                         (f"{STACK}_dsa_core", {"dsa.stack": STACK})):
        net = Network(id=name.ljust(64, "0"), name=name, body={"Name": name, "Labels": labels})
        engine.networks[net.id] = net
    h = await Harness(tmp_path, engine=engine).start()
    assert mine.id not in engine.containers and other.id in engine.containers and service.id in engine.containers
    assert set(n.name for n in engine.networks.values()) == {"other_sbx_p9", f"{STACK}_dsa_core"}, "only networks with a dsa.project label of this stack go"
    assert "secret-sentinel-77" not in caplog.text and f"{STACK}-k-p1-py-aaaaaaaaaaaa" in caplog.text
    assert h.engine.calls_matching(r"kill") or h.engine.calls_matching(r"DELETE .*force=")


async def test_after_a_restart_the_first_execute_has_kernel_seq_0_a_setup_code_a_new_boot_id_and_passes_the_check(tmp_path):
    h = await Harness(tmp_path).start()
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    old_boot = h.sd.boot_id
    sd2 = Sandboxd(h.cfg, ops=DockerOps(transport=h.engine.transport), agent_transport=h.agent.transport, clock=h.clock, os_layer=h.os, cas=h.cas)
    h.sd = sd2
    await sd2.startup()
    await h.pass_host()
    assert h.kernel_containers() == [], "a restart ends every kernel of its stack (M4a-D7)"
    with pytest.raises(ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c1"))                  # a re-issued key answers 404 until recreated
    assert error.value.status == 404
    again = await h.create()
    r = await h.execute(again.kernel_id, execute_request("c1"))
    assert (r.kernel_seq, r.setup_code is not None) == (0, True) and c.check_execute_response(r.model_dump(mode="json")) == r
    assert sd2.boot_id != old_boot and f"/{old_boot}/" not in h.agent.executes()[-1]["out_root"] and sd2.boot_id in h.agent.executes()[-1]["out_root"]


async def test_delete_ends_the_kernel_with_a_kill_and_a_forced_remove_never_a_stop(h):
    state = await h.create()
    await h.sd.delete_kernel(state.kernel_id)
    assert h.kernel_containers() == [] and not h.engine.calls_matching(r"/stop")
    assert h.engine.calls_matching(r"POST .*/kill") or h.engine.calls_matching(r"DELETE .*force=(1|true)")
    with pytest.raises(ApiError) as error:
        await h.sd.delete_kernel(state.kernel_id)
    assert error.value.status == 404


async def test_stage_goes_through_the_cas_and_a_bad_hash_is_422(h, tmp_path):
    import hashlib

    from ds_agents.artifacts.cas import LocalCas
    data = b"a,b\n"
    digest = hashlib.sha256(data).hexdigest()
    cas = LocalCas(h.cfg.cas_dir)
    await cas.put_bytes(data)
    client = await h.client()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    try:
        r = await client.post("/v1/projects/p1/stage", json={"inputs": [digest]}, headers=auth)
        assert r.status == 200 and (await r.json())["staged"] == [{"sha256": digest, "path": f"/data/in/{digest}", "size_bytes": 4}]
        assert (await client.post("/v1/projects/p1/stage", json={"inputs": ["zz"]}, headers=auth)).status == 422
        assert (await client.post("/v1/projects/p1/stage", json={"inputs": ["f" * 64]}, headers=auth)).status == 404
        assert (await client.post("/v1/projects/NOT_A_PROJECT/stage", json={"inputs": [digest]}, headers=auth)).status == 422
    finally:
        await client.close()


async def test_interrupt_asks_the_agent_for_that_session_only(h):
    state = await h.create()
    assert await h.sd.interrupt(state.kernel_id, mk_session()) is True
    assert h.agent.calls[-1][1:] == ("/interrupt", {"session": mk_session()})
    with pytest.raises(ApiError) as error:
        await h.sd.interrupt("nope", mk_session())
    assert error.value.status == 404

# --- review fixes (moved from test_review_fixes.py) and the wave-1 fix round -------------------------------------------------


async def test_an_unpatched_wsl_version_counts_even_when_the_commit_counters_are_null(h):
    state = await h.create()
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:17:00+00:00", wsl_version="3.0.2", commit_limit_bytes=None, commit_used_bytes=None)
    await h.sd.refresh_host()
    assert h.sd.gate.unpatched is True and state.kernel_id not in h.sd.kernels and h.kernel_containers() == []
    with pytest.raises(h.ApiError) as error:
        await h.create(project="p2")
    assert (error.value.status, error.value.code) == (409, "host_unpatched")


async def test_an_execute_against_a_live_kernel_while_unpatched_answers_409_host_unpatched(h):
    state = await h.create()
    h.sd.gate.unpatched = True
    with pytest.raises(h.ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c1"))
    assert (error.value.status, error.value.code) == (409, "host_unpatched")


async def test_malformed_memory_events_are_replaced_and_listed_and_never_lose_the_answer_over_http(h):
    state = await h.create()
    client = await h.client()
    try:
        h.agent.overrides.update(memory_events_before={"oom": 0}, memory_events_after={"oom": [1]})
        r = await client.post(f"/v1/kernels/{state.kernel_id}/execute", json=execute_request("c1").model_dump(mode="json"),
                              headers={"Authorization": f"Bearer {TOKEN}"})
        body = await r.json()
        assert r.status == 200 and body["status"] == "ok"
        assert [i["field"] for i in body["invalid"]] == ["memory_events_after"]
    finally:
        await client.close()


async def test_an_internal_fault_after_the_agent_call_keeps_the_key_so_a_reissue_never_reaches_the_agent_twice(h, monkeypatch):
    state = await h.create()

    async def boom(*args, **kwargs):
        raise RuntimeError("fault after the agent answered")

    monkeypatch.setattr(app_module.Sandboxd, "_succeeded", boom)
    first = await h.execute(state.kernel_id, execute_request("c1"))
    assert first.status == "lost" and first.kernel_seq == 0
    monkeypatch.undo()
    again = await h.create()
    assert again.kernel_id == state.kernel_id
    second = await h.execute(state.kernel_id, execute_request("c1"))
    assert second.status == "lost" and len(h.agent.executes()) == 1


async def test_an_answer_for_a_switched_session_without_started_is_a_protocol_failure_and_stops_the_kernel(h):
    from tests.sandboxd.test_disk import dir_, file_
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("a1", session=mk_session("s.a")))
    node = h.tree("p1")
    for part in ("out", h.sd.boot_id, RUN, "s.a", "1", "a1"):
        node = node.children.setdefault(part, dir_())
    node.children["priv.json"] = file_(b"A-only")
    h.agent.overrides.update(started=False, setup_code=None)
    item = c.CollectItem(path="priv.json", max_bytes=100)
    r = await h.execute(state.kernel_id, execute_request("b1", session=mk_session("s.b"), step_id="s.b", collect=(item,)))
    assert r.status == "lost" and r.collected[0].error == "not_run"
    assert r.collected[0].sha256 != hashlib.sha256(b"A-only").hexdigest()
    assert state.kernel_id not in h.sd.kernels


async def test_a_container_that_exits_between_executes_becomes_lost_and_is_removed(h):
    state = await h.create()
    kernel = h.sd.kernels[state.kernel_id]
    h.engine.exit(state.kernel_id, 137)
    await h.sd.refresh_host()
    assert kernel.state == "lost" and state.kernel_id not in h.sd.kernels and h.kernel_containers() == []
    with pytest.raises(h.ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c1"))
    assert error.value.status == 404


async def test_a_kernel_whose_kill_failed_is_retried_by_the_reaper(h, monkeypatch):
    state = await h.create()
    real = h.sd.ops.end_container
    fail = [True]

    async def flaky(ref):
        if fail[0]:
            raise DockerError(0, "ConnectError")
        await real(ref)

    monkeypatch.setattr(h.sd.ops, "end_container", flaky)
    await h.sd.delete_kernel(state.kernel_id)
    assert h.kernel_containers() == [state.kernel_id], "the container is still there"
    fail[0] = False
    await h.sd.reap_pass()
    assert h.kernel_containers() == []


async def test_an_evicted_body_answers_lost_with_the_seq_it_was_sent_with(h, monkeypatch):
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c0", session=mk_session("s.a")))
    await h.execute(state.kernel_id, execute_request("c1", session=mk_session("s.a")))
    monkeypatch.setattr(app_module, "EXECUTE_KEEP_BYTES", h.sd.stored_bytes + 10)
    await h.execute(state.kernel_id, execute_request("c2", session=mk_session("s.b")))
    lost = await h.execute(state.kernel_id, execute_request("c1", session=mk_session("s.a")))
    assert lost.status == "lost" and lost.kernel_seq == 1


async def test_a_missing_seccomp_golden_refuses_startup_with_a_named_cause(tmp_path, monkeypatch):
    from ds_agents.sandboxd import docker_ops

    def missing():
        raise FileNotFoundError("seccomp_kernel.v1.json")

    monkeypatch.setattr(docker_ops, "seccomp_profile_json", missing)
    monkeypatch.setattr(app_module, "seccomp_profile_json", missing)
    harness = Harness(tmp_path)
    harness.prepare_engine()
    harness.write_pin()
    harness.build()
    with pytest.raises(app_module.SandboxdStartupError) as error:
        await harness.sd.startup()
    assert error.value.cause == "seccomp_profile"
    await harness.sd.aclose()


async def test_a_pin_file_that_turns_invalid_at_runtime_answers_409_image_not_allowed(h):
    await h.create()
    h.write_pin(raw="not json")
    with pytest.raises(h.ApiError) as error:
        await h.create(project="p2")
    assert (error.value.status, error.value.code) == (409, "image_not_allowed")


async def test_every_execute_body_carries_the_grace_as_an_int_from_the_config(tmp_path):
    h = await Harness(tmp_path, timeout_grace_s=7.0).start()
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    assert h.agent.executes()[0]["timeout_grace_s"] == 7 and isinstance(h.agent.executes()[0]["timeout_grace_s"], int)
    await h.sd.aclose()


async def test_any_non_200_answer_to_execute_is_lost_and_stops_that_container(h):
    state = await h.create()

    async def hook(host, payload):
        return httpx.Response(500, json={"error": {"code": "agent_error"}})

    h.agent.hook = hook
    result = await h.execute(state.kernel_id, execute_request("c1"))
    assert result.status == "lost" and h.kernel_containers() == []


async def test_a_gzip_answer_is_refused_before_it_can_expand_and_the_request_asks_for_identity(h):
    import gzip
    state = await h.create()
    seen: list[str] = []

    async def hook(host, payload):
        body = gzip.compress(json.dumps(h.agent.answer(host, payload)).encode())
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=body)

    orig = h.agent._handle

    async def spy(request):
        seen.append(request.headers.get("accept-encoding", ""))
        return await orig(request)

    h.agent.transport.handler = spy
    h.agent.hook = hook
    result = await h.execute(state.kernel_id, execute_request("c1"))
    assert result.status == "lost" and h.kernel_containers() == []
    assert seen[-1] == "identity"


async def test_an_engine_failure_during_create_answers_a_sandbox_error_body_over_http(h, monkeypatch):
    async def boom(*args, **kwargs):
        raise DockerError(500, "Engine text that must not leak")

    monkeypatch.setattr(h.sd.ops, "network_create", boom)
    client = await h.client()
    try:
        r = await client.post("/v1/kernels", json=h.create_request().model_dump(mode="json"), headers={"Authorization": f"Bearer {TOKEN}"})
        body = await r.json()
        assert r.status == 409 and body["code"] == "kernel_not_ready" and "leak" not in json.dumps(body)
    finally:
        await client.close()


async def test_an_engine_failure_in_the_queue_head_refuses_it_and_never_wedges_the_queue(h, monkeypatch):
    req = h.create_request(project="p9")
    entry = app_module.QueueEntry("sbx-p9", req, "sandbox_budget", h.clock())
    h.sd.fifo.append(entry)

    async def boom(e):
        raise DockerError(500, "x")

    monkeypatch.setattr(h.sd, "_admit", boom)
    await h.sd.drain_queue()
    assert h.sd.fifo == [] and h.sd.refused["sbx-p9"][0].code == "kernel_not_ready"


@pytest.mark.parametrize("grace", ["0", "-5", "4000", "nan", "inf"])
def test_a_grace_outside_1_to_3600_is_refused_at_config(monkeypatch, grace):
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    env = {"DSA_SANDBOXD_TOKEN": TOKEN, "DSA_SANDBOX_TIMEOUT_GRACE_S": grace}
    with pytest.raises(SandboxdStartupError) as error:
        SandboxdConfig.from_env(env)
    assert error.value.cause == "config" and "DSA_SANDBOX_TIMEOUT_GRACE_S" in str(error.value)


def test_dsa_serve_sandboxd_dispatches_to_run_and_a_startup_refusal_exits_2(monkeypatch, capsys):
    from ds_agents import cli_serve

    monkeypatch.delenv("DSA_SANDBOXD_TOKEN", raising=False)
    assert app_module.run() == 2
    assert "DSA_SANDBOXD_TOKEN" in capsys.readouterr().err
    monkeypatch.setattr(cli_serve, "setup_logging", lambda service: None)
    monkeypatch.setattr(app_module, "run", lambda: 7)
    assert cli_serve._serve(cli_serve.argparse.Namespace(service="sandboxd")) == 7


async def test_a_dequeued_execute_is_not_sent_to_a_kernel_that_ended_while_it_waited(tmp_path):
    h = await Harness(tmp_path).start()
    state = await h.create()
    orig = h.sd.ops.stats
    box: dict[str, bool] = {}

    async def stats(cid):
        k = h.sd.kernels.get(state.kernel_id)
        if "deleted" not in box and k is not None and k.current is not None:
            box["deleted"] = True
            await h.sd.delete_kernel(state.kernel_id)
        return await orig(cid)

    h.sd.ops.stats = stats
    with pytest.raises(ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c1"))
    assert box.get("deleted") and error.value.status == 404
    assert [p["cell_id"] for p in h.agent.executes()] == [], "the ended kernel got the execute anyway"


# --- egress backend lifecycle (M4a Revision 12) ---------------------------------------------------------------------------------


class FakeEgress:
    def __init__(self, engine: Any, *, fail: bool = False) -> None:
        self.engine, self.fail, self.events = engine, fail, []
        self.seen_at_startup: list[tuple[str, str]] = []

    async def startup(self) -> None:
        self.seen_at_startup = list(self.engine.calls)
        self.events.append("startup")
        if self.fail:
            raise RuntimeError("secret-looking detail")

    async def aclose(self) -> None:
        self.events.append("aclose")

    async def grant(self, project, request):
        raise AssertionError("no grant is served in these tests")

    async def revoke(self, grant_id):
        raise AssertionError("unused")


async def test_egress_startup_runs_before_cleanup_and_aclose_runs_once_at_shutdown(tmp_path):
    harness = Harness(tmp_path)
    harness.prepare_engine()
    harness.write_pin()
    fake = FakeEgress(harness.engine)
    sd = harness.build(egress=fake)
    await sd.startup()
    assert fake.events == ["startup"]
    assert not [x for x in fake.seen_at_startup if "containers/json" in x[1] and "dsa.kernel" in x[1]], "cleanup had not begun"
    assert harness.engine.calls_matching(r"GET .*containers/json.*dsa\.kernel"), "cleanup ran after it"
    await sd.aclose()
    await sd.aclose()
    assert fake.events == ["startup", "aclose"]


async def test_a_raising_egress_startup_refuses_to_start_but_still_revokes_at_shutdown(tmp_path, caplog):
    harness = Harness(tmp_path)
    harness.prepare_engine()
    harness.write_pin()
    fake = FakeEgress(harness.engine, fail=True)
    sd = harness.build(egress=fake)
    with caplog.at_level(logging.ERROR, logger=app_module.log.name), pytest.raises(SandboxdStartupError) as error:
        await sd.startup()
    assert error.value.cause == "egress_unavailable" and "secret-looking" not in str(error.value)
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "egress_startup_failed: egress could not revoke every grant, so sandboxd does not start"]
    assert "secret-looking" not in caplog.text
    await sd.aclose()
    assert fake.events == ["startup", "aclose"], "live grants are still revoked at shutdown"


async def test_a_refused_egress_start_still_ends_the_old_kernels_of_this_stack(tmp_path):
    h = await Harness(tmp_path).start()
    await h.create()
    assert len(h.kernel_containers()) == 1
    fake = FakeEgress(h.engine, fail=True)
    sd2 = Sandboxd(h.cfg, ops=DockerOps(transport=h.engine.transport), agent_transport=h.agent.transport, clock=h.clock,
                   os_layer=h.os, cas=h.cas, egress=fake)
    with pytest.raises(SandboxdStartupError) as error:
        await sd2.startup()
    assert error.value.cause == "egress_unavailable"
    assert h.kernel_containers() == [], "a kernel whose grant timer died must not outlive a refused start"
    assert h.engine.calls_matching(r"POST .*/kill") or h.engine.calls_matching(r"DELETE .*force=")
    await sd2.aclose()
    assert fake.events == ["startup", "aclose"]


async def test_a_refusal_before_the_egress_step_never_touches_the_backend(tmp_path):
    harness = Harness(tmp_path)
    harness.prepare_engine(label="other-stack")
    harness.write_pin()
    fake = FakeEgress(harness.engine)
    sd = harness.build(egress=fake)
    with pytest.raises(SandboxdStartupError) as error:
        await sd.startup()
    assert error.value.cause == "stack_mismatch"
    await sd.aclose()
    assert fake.events == [], "another stack had its grants revoked"


async def test_aclose_revokes_before_the_clients_close_and_closes_them_even_if_the_backend_raises(tmp_path):
    harness = Harness(tmp_path)
    harness.prepare_engine()
    harness.write_pin()
    fake = FakeEgress(harness.engine)
    sd = harness.build(egress=fake)
    order: list[str] = []

    async def egress_aclose() -> None:
        order.append("egress")
        raise RuntimeError("boom")

    async def ops_aclose() -> None:
        order.append("ops")

    fake.aclose = egress_aclose                                    # type: ignore[method-assign]
    sd.ops.aclose = ops_aclose                                     # type: ignore[method-assign]
    await sd.startup()
    with pytest.raises(RuntimeError):
        await sd.aclose()
    assert order == ["egress", "ops"]
