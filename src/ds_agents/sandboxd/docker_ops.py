"""sandboxd's Engine API layer (docs/contracts/M4a.md §3.1, §3.2; CONSENSUS D17: sandboxd is the only Docker client).

Contract:
- ``DockerOps`` talks to the Engine through ``httpx.AsyncHTTPTransport(uds=...)`` (or an injected transport: the tests use
  ``FakeEngine``'s ``MockTransport``) and sends the versioned path ``/v1.48/...`` (the Engine 28.0 API, M4a §3.1).
- ``kernel_create_body`` and ``project_network_body`` are the two pure builders whose output the goldens
  ``contracts/golden/kernel_create.v1.json`` and ``project_network.v1.json`` pin. The kernel gets sandboxd's own seccomp profile,
  ``contracts/golden/seccomp_kernel.v1.json`` (M4a-D13), never ``unconfined`` and never the daemon's default.
- Every end of a kernel is ``kill`` then a forced remove (``end_container``), never ``/stop``, whose ``SIGTERM`` the agent
  ignores (M4a §3.4, "ending a kernel").
- An Engine error is a ``DockerError`` (status and the Engine's message); nothing here logs a body, an environment or a token.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from ds_agents.config import paths
from ds_agents.plan.canonical import jcs
from ds_agents.sandboxd.contract import PROFILES, Profile

__all__ = ["API_VERSION", "DockerError", "DockerOps", "kernel_create_body", "kernel_id_for", "project_network_body",
           "seccomp_profile_json"]

API_VERSION = "v1.48"
DEFAULT_SOCKET = "/var/run/docker.sock"
ISOLATED_OPTION = "com.docker.network.bridge.gateway_mode_ipv4"
_SECCOMP_NAME = "seccomp_kernel.v1.json"


class DockerError(Exception):
    """An Engine answer that was not 2xx (``status``) or a transport failure (``status`` 0)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"docker {status}: {message[:200]}")
        self.status = status
        self.message = message


def kernel_id_for(stack: str, project: str, language: str, image_id: str) -> str:
    """``<stack>-k-<project>-<language>-<image id hex[:12]>``: the container's name (M4a §7, ``KernelState``)."""
    return f"{stack}-k-{project}-{language}-{image_id.removeprefix('sha256:')[:12]}"


def _golden_dir() -> Path:
    p = paths()
    if p.view == "container":
        return p.home / "contracts" / "golden"                 # compose mounts ./contracts at /srv/dsa/contracts (read-only)
    return Path(__file__).resolve().parents[3] / "contracts" / "golden"


@cache
def seccomp_profile_json() -> str:
    """``jcs`` of the kernel seccomp golden, as the text of ``SecurityOpt``'s ``seccomp=`` value (M4a §3.2)."""
    return jcs(json.loads((_golden_dir() / _SECCOMP_NAME).read_text(encoding="utf-8"))).decode("utf-8")


def kernel_create_body(stack: str, projects_volume: str, project: str, language: str, image_id: str, profile: Profile,
                       token: str) -> dict[str, Any]:
    """The Engine ``containers/create`` body of a kernel (M4a §3.2's hardening list); pure, golden-pinned."""
    spec = PROFILES[profile]
    if spec.mem_bytes is None or spec.cpus is None:
        raise ValueError(f"profile {profile!r} has no size yet (M9-3)")
    network = f"{stack}_sbx_{project}"
    return {
        "Image": image_id,
        "Cmd": ["python", "-I", "-m", "kernel_agent"],
        "WorkingDir": "/",
        "User": "10001:10001",
        "Env": [f"KERNEL_TOKEN={token}", "PYTHONHASHSEED=0", "HOME=/tmp", "JUPYTER_RUNTIME_DIR=/tmp/jupyter",
                "MPLCONFIGDIR=/tmp/mpl", "IPYTHONDIR=/opt/dsa/ipython", "JUPYTER_CONFIG_DIR=/opt/dsa/jupyter/config",
                "JUPYTER_DATA_DIR=/opt/dsa/jupyter/data",
                "HTTPS_PROXY=http://egress:3128", "HTTP_PROXY=http://egress:3128"],
        "Labels": {"dsa.kernel": "1", "dsa.stack": stack, "dsa.project": project, "dsa.language": language, "dsa.image": "ds-py",
                   "dsa.profile": profile},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=1g"},
            "CapDrop": ["ALL"],
            "Privileged": False,
            "Devices": [],
            "SecurityOpt": ["no-new-privileges:true", "seccomp=" + seccomp_profile_json()],
            "PidsLimit": 512,
            "Memory": spec.mem_bytes,
            "MemorySwap": spec.mem_bytes,
            "NanoCpus": spec.cpus * 10**9,
            "CgroupnsMode": "private",
            "OomScoreAdj": 1000,
            "NetworkMode": network,
            "Mounts": [
                {"Type": "volume", "Source": projects_volume, "Target": "/work", "VolumeOptions": {"Subpath": f"{project}/work"}},
                {"Type": "volume", "Source": projects_volume, "Target": "/data/in", "ReadOnly": True,
                 "VolumeOptions": {"Subpath": f"{project}/inputs"}},
            ],
            "RestartPolicy": {"Name": "no"},
            "LogConfig": {"Type": "local", "Config": {"max-size": "10m", "max-file": "2"}},
        },
    }


def project_network_body(stack: str, project: str) -> dict[str, Any]:
    """The project network (M4a §3.2, M4a-D16): internal, with the bridge's IPv4 gateway mode ``isolated``."""
    return {"Name": f"{stack}_sbx_{project}", "Driver": "bridge", "Internal": True, "EnableIPv6": False,
            "Options": {ISOLATED_OPTION: "isolated"}, "Labels": {"dsa.stack": stack, "dsa.project": project}}


class DockerOps:
    """A thin async client of the Engine calls sandboxd makes."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, socket: str = DEFAULT_SOCKET) -> None:
        self._client = httpx.AsyncClient(transport=transport or httpx.AsyncHTTPTransport(uds=socket), base_url="http://docker",
                                         timeout=httpx.Timeout(60.0, connect=10.0))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, path: str, *, versioned: bool = True, ok: tuple[int, ...] = (200, 201, 204),
                    **kw: Any) -> Any:
        url = f"/{API_VERSION}{path}" if versioned else path
        try:
            r = await self._client.request(method, url, **kw)
        except httpx.HTTPError as error:
            raise DockerError(0, type(error).__name__) from None
        if r.status_code not in ok:
            try:
                message = str(r.json().get("message", ""))
            except (ValueError, AttributeError):
                message = r.text[:200]
            raise DockerError(r.status_code, message)
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    # --- daemon ----------------------------------------------------------------------------------------------------------------

    async def version(self) -> dict[str, Any]:
        return await self._call("GET", "/version", versioned=False)

    async def info(self) -> dict[str, Any]:
        return await self._call("GET", "/info")

    async def volume_exists(self, name: str) -> bool:
        try:
            await self._call("GET", f"/volumes/{quote(name, safe='')}")
        except DockerError as error:
            if error.status == 404:
                return False
            raise
        return True

    # --- containers ------------------------------------------------------------------------------------------------------------

    async def inspect(self, ref: str) -> dict[str, Any]:
        return await self._call("GET", f"/containers/{quote(ref, safe='')}/json")

    async def list_containers(self, labels: list[str] | None = None, *, all: bool = False) -> list[dict[str, Any]]:
        params: dict[str, str] = {"all": "1" if all else "0"}
        if labels:
            params["filters"] = json.dumps({"label": labels})
        return await self._call("GET", "/containers/json", params=params)

    async def create(self, name: str, body: Mapping[str, Any]) -> str:
        return (await self._call("POST", "/containers/create", params={"name": name}, json=dict(body)))["Id"]

    async def start(self, ref: str) -> None:
        await self._call("POST", f"/containers/{quote(ref, safe='')}/start")

    async def update(self, ref: str, body: Mapping[str, Any]) -> None:
        await self._call("POST", f"/containers/{quote(ref, safe='')}/update", json=dict(body))

    async def stats(self, ref: str) -> dict[str, Any]:
        return await self._call("GET", f"/containers/{quote(ref, safe='')}/stats", params={"stream": "false", "one-shot": "true"})

    async def end_container(self, ref: str) -> None:
        """``kill`` (SIGKILL) then a forced remove; an absent or already-stopped container is not an error (M4a §3.4)."""
        ref = quote(ref, safe="")
        try:
            await self._call("POST", f"/containers/{ref}/kill")
        except DockerError as error:
            if error.status not in (404, 409):               # 404 gone, 409 not running: both mean there is nothing to kill
                raise
        try:
            await self._call("DELETE", f"/containers/{ref}", params={"force": "1"})
        except DockerError as error:
            if error.status != 404:
                raise

    # --- networks --------------------------------------------------------------------------------------------------------------

    async def network_inspect(self, name: str) -> dict[str, Any] | None:
        try:
            return await self._call("GET", f"/networks/{quote(name, safe='')}")
        except DockerError as error:
            if error.status == 404:
                return None
            raise

    async def network_create(self, body: Mapping[str, Any]) -> None:
        try:
            await self._call("POST", "/networks/create", json=dict(body))
        except DockerError as error:
            if error.status != 409:                          # already exists: the caller inspects it
                raise

    async def network_connect(self, network: str, container: str) -> None:
        await self._call("POST", f"/networks/{quote(network, safe='')}/connect", json={"Container": container})

    async def network_disconnect(self, network: str, container: str) -> None:
        await self._call("POST", f"/networks/{quote(network, safe='')}/disconnect", json={"Container": container, "Force": True})

    async def network_remove(self, name: str) -> None:
        await self._call("DELETE", f"/networks/{quote(name, safe='')}")

    async def networks(self, labels: list[str]) -> list[dict[str, Any]]:
        return await self._call("GET", "/networks", params={"filters": json.dumps({"label": labels})})

    # --- events ----------------------------------------------------------------------------------------------------------------

    async def events(self, since: int, labels: list[str]) -> list[dict[str, Any]]:
        """Container events from ``since`` up to now, read once (``until`` makes the Engine close the stream)."""
        params = {"since": str(since), "until": str(int(time.time())),
                  "filters": json.dumps({"type": ["container"], "event": ["oom"], "label": labels})}
        url = f"/{API_VERSION}/events"
        try:
            r = await self._client.get(url, params=params)
        except httpx.HTTPError as error:
            raise DockerError(0, type(error).__name__) from None
        if r.status_code != 200:
            raise DockerError(r.status_code, r.text[:200])
        return [json.loads(line) for line in r.text.splitlines() if line.strip()]
