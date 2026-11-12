"""An in-memory Docker Engine for sandboxd's hermetic tests (docs/contracts/M4a.md §10; W0a).

``FakeEngine`` holds containers, networks, volumes, stats and events, and answers the Engine API calls sandboxd makes
through ``httpx.MockTransport`` (``engine.transport``; no socket, no Docker, no network). It can inject ``oom`` events,
exits, slow answers and a ``/version`` of any platform. It is a fake of the calls of M4a §3, not of Docker: a route that
sandboxd has no business calling answers ``501`` and is recorded in ``calls``, so a test can assert on what was sent
(``/stop`` is answered ``204`` and recorded, because a test asserts that it never appears: M4a §3.4, "ending a kernel").

Paths are matched after their ``/v<major>.<minor>`` prefix, which is kept in ``calls`` too.
"""
# ruff: noqa: E501  (column-aligned comments and long literals, as in the other contract tests)
from __future__ import annotations

import asyncio
import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

DESKTOP_PLATFORM = "Docker Desktop 4.98.0 (999999)"        # the label shape M4a-D14 parses; the build number is a placeholder
DEFAULT_INFO: dict[str, Any] = {
    "MemTotal": 16 * 2**30, "NCPU": 8, "CgroupVersion": "2", "KernelVersion": "6.18.54.1-microsoft-standard-WSL2",
    "SecurityOptions": ["name=seccomp,profile=builtin", "name=cgroupns"],
}


@dataclass
class Container:
    id: str
    name: str
    body: dict[str, Any]
    running: bool = False
    exit_code: int = 0
    oom_killed: bool = False
    stats: dict[str, Any] = field(default_factory=dict)
    networks: set[str] = field(default_factory=set)

    @property
    def labels(self) -> dict[str, str]:
        return dict(self.body.get("Labels") or {})

    def inspect(self) -> dict[str, Any]:
        host = self.body.get("HostConfig") or {}
        return {
            "Id": self.id, "Name": "/" + self.name, "Image": self.body.get("Image"),
            "State": {"Running": self.running, "Status": "running" if self.running else "exited",
                      "ExitCode": self.exit_code, "OOMKilled": self.oom_killed},
            "Config": {"Labels": self.labels, "Env": list(self.body.get("Env") or []), "Image": self.body.get("Image"),
                       "Hostname": self.id[:12]},
            "HostConfig": json.loads(json.dumps(host)),
            "NetworkSettings": {"Networks": {n: {} for n in sorted(self.networks)}},
        }


@dataclass
class Network:
    id: str
    name: str
    body: dict[str, Any]
    containers: set[str] = field(default_factory=set)

    def inspect(self) -> dict[str, Any]:
        return {"Id": self.id, "Name": self.name, "Driver": self.body.get("Driver"), "Internal": bool(self.body.get("Internal")),
                "EnableIPv6": bool(self.body.get("EnableIPv6")), "Options": dict(self.body.get("Options") or {}),
                "Labels": dict(self.body.get("Labels") or {}), "Containers": {c: {} for c in sorted(self.containers)}}


class FakeEngine:
    """State plus a ``MockTransport``. Public knobs: ``platform``, ``info``, ``volumes``, ``add_container``, ``exit``,
    ``inject_oom``, ``set_stats``, ``slow``, ``calls``, ``events``."""

    def __init__(self, *, platform: str = DESKTOP_PLATFORM, version: str = "29.9.1", api_version: str = "1.54",
                 info: dict[str, Any] | None = None) -> None:
        self.platform = platform
        self.version = version
        self.api_version = api_version
        self.info: dict[str, Any] = {**DEFAULT_INFO, **(info or {})}
        self.containers: dict[str, Container] = {}
        self.networks: dict[str, Network] = {}
        self.volumes: set[str] = set()
        self.events: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []                 # (METHOD, path with query), in arrival order
        self.update_calls: list[tuple[str, dict[str, Any]]] = []
        self._slow: list[tuple[re.Pattern[str], float]] = []
        self._clock = 0
        self.transport = httpx.MockTransport(self._handle)

    # --- test knobs ------------------------------------------------------------------------------------------------------

    def add_container(self, name: str, *, labels: dict[str, str] | None = None, running: bool = True, id: str | None = None,
                      body: dict[str, Any] | None = None) -> Container:
        """A container that exists before the test starts (sandboxd's own, another stack's kernel, a service)."""
        cid = id or secrets.token_hex(32)
        c = Container(id=cid, name=name, body={**(body or {}), "Labels": labels or {}}, running=running)
        self.containers[cid] = c
        return c

    def get(self, ref: str) -> Container:
        """A container by id, id prefix or name; ``KeyError`` when there is none."""
        found = self._find(ref)
        if found is None:
            raise KeyError(ref)
        return found

    def exit(self, ref: str, code: int = 137) -> None:
        c = self.get(ref)
        c.running, c.exit_code = False, code
        self._event("container", "die", c, {"exitCode": str(code)})

    def inject_oom(self, ref: str) -> None:
        """An ``oom`` event, then the exit that Docker reports for the kill (``OOMKilled`` true, code 137)."""
        c = self.get(ref)
        self._event("container", "oom", c)
        c.oom_killed = True
        self.exit(ref, 137)

    def set_stats(self, ref: str, **stats: Any) -> None:
        """Fields of the one-shot stats answer, e.g. ``memory_stats={"usage": 1, "stats": {...}}``, ``cpu_stats={...}``."""
        self.get(ref).stats.update(stats)

    def slow(self, path_regex: str, seconds: float) -> None:
        """Delay every answer whose ``METHOD path`` matches by ``seconds`` (``asyncio.sleep``, so a test can use a fake loop)."""
        self._slow.append((re.compile(path_regex), seconds))

    def calls_matching(self, pattern: str) -> list[tuple[str, str]]:
        rx = re.compile(pattern)
        return [c for c in self.calls if rx.search(f"{c[0]} {c[1]}")]

    # --- the transport -----------------------------------------------------------------------------------------------------

    def _event(self, type_: str, action: str, c: Container, attributes: dict[str, str] | None = None) -> None:
        self._clock += 1
        self.events.append({"Type": type_, "Action": action, "time": self._clock,
                            "Actor": {"ID": c.id, "Attributes": {"name": c.name, **c.labels, **(attributes or {})}}})

    def _find(self, ref: str) -> Container | None:
        ref = unquote(ref)
        if ref in self.containers:
            return self.containers[ref]
        for c in self.containers.values():
            if c.name == ref or (len(ref) >= 4 and c.id.startswith(ref)):
                return c
        return None

    def _network(self, ref: str) -> Network | None:
        ref = unquote(ref)
        for n in self.networks.values():
            if n.id == ref or n.name == ref or (len(ref) >= 4 and n.id.startswith(ref)):
                return n
        return None

    @staticmethod
    def _label_filter(query: dict[str, list[str]]) -> list[str]:
        raw = query.get("filters")
        return list(json.loads(raw[0]).get("label", [])) if raw else []

    @staticmethod
    def _has_labels(labels: dict[str, str], wanted: list[str]) -> bool:
        return all((w in labels) if "=" not in w else labels.get(w.split("=", 1)[0]) == w.split("=", 1)[1] for w in wanted)

    @staticmethod
    def _json(status: int, data: Any) -> httpx.Response:
        return httpx.Response(status, json=data)

    @staticmethod
    def _error(status: int, message: str) -> httpx.Response:
        return httpx.Response(status, json={"message": message})

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        path = re.sub(r"^/v[0-9]+\.[0-9]+", "", url.path)
        query = parse_qs(url.query)
        self.calls.append((request.method, url.path + (("?" + url.query) if url.query else "")))
        for rx, seconds in self._slow:
            if rx.search(f"{request.method} {path}"):
                await asyncio.sleep(seconds)
        body: Any = json.loads(request.content) if request.content else None
        return self._route(request.method, path, query, body)

    def _route(self, method: str, path: str, query: dict[str, list[str]], body: Any) -> httpx.Response:
        if method == "GET" and path == "/version":
            return self._json(200, {"Version": self.version, "ApiVersion": self.api_version, "Platform": {"Name": self.platform}})
        if method == "GET" and path == "/info":
            return self._json(200, self.info)
        # volumes
        if m := re.fullmatch(r"/volumes/([^/]+)", path):
            if method == "GET":
                name = unquote(m.group(1))
                return self._json(200, {"Name": name, "Driver": "local"}) if name in self.volumes \
                    else self._error(404, f"get {name}: no such volume")
            if method == "DELETE":
                self.volumes.discard(unquote(m.group(1)))
                return httpx.Response(204)
        if method == "POST" and path == "/volumes/create":
            self.volumes.add(body["Name"])
            return self._json(201, {"Name": body["Name"], "Driver": "local"})
        # containers
        if method == "GET" and path == "/containers/json":
            wanted = self._label_filter(query)
            show_all = query.get("all", ["0"])[0] in ("1", "true")
            return self._json(200, [{"Id": c.id, "Names": ["/" + c.name], "Labels": c.labels, "State": "running" if c.running else "exited",
                                     "Image": c.body.get("Image")} for c in self.containers.values()
                                    if (show_all or c.running) and self._has_labels(c.labels, wanted)])
        if method == "POST" and path == "/containers/create":
            name = query.get("name", [""])[0]
            if name and any(c.name == name for c in self.containers.values()):
                return self._error(409, f'Conflict. The container name "/{name}" is already in use')
            cid = secrets.token_hex(32)
            c = Container(id=cid, name=name or cid[:12], body=body or {})
            net = (body or {}).get("HostConfig", {}).get("NetworkMode")
            if net and (n := self._network(net)):
                c.networks.add(n.name)
                n.containers.add(cid)
            self.containers[cid] = c
            self._event("container", "create", c)
            return self._json(201, {"Id": cid, "Warnings": []})
        if m := re.fullmatch(r"/containers/([^/]+)/(json|start|kill|update|stats|stop|restart)", path):
            c = self._find(m.group(1))
            if c is None:
                return self._error(404, f"No such container: {unquote(m.group(1))}")
            return self._container_op(c, m.group(2), method, query, body)
        if method == "DELETE" and (m := re.fullmatch(r"/containers/([^/]+)", path)):
            c = self._find(m.group(1))
            if c is None:
                return self._error(404, f"No such container: {unquote(m.group(1))}")
            if c.running and query.get("force", ["0"])[0] not in ("1", "true"):
                return self._error(409, "You cannot remove a running container. Stop the container before attempting removal or force remove")
            if c.running:
                self.exit(c.id, 137)
            for n in self.networks.values():
                n.containers.discard(c.id)
            del self.containers[c.id]
            self._event("container", "destroy", c)
            return httpx.Response(204)
        # networks
        if method == "GET" and path == "/networks":
            wanted = self._label_filter(query)
            return self._json(200, [n.inspect() for n in self.networks.values()
                                    if self._has_labels(dict(n.body.get("Labels") or {}), wanted)])
        if method == "POST" and path == "/networks/create":
            if any(n.name == body["Name"] for n in self.networks.values()):
                return self._error(409, f"network with name {body['Name']} already exists")
            n = Network(id=secrets.token_hex(32), name=body["Name"], body=body)
            self.networks[n.id] = n
            return self._json(201, {"Id": n.id, "Warning": ""})
        if m := re.fullmatch(r"/networks/([^/]+)(?:/(connect|disconnect))?", path):
            n = self._network(m.group(1))
            if n is None:
                return self._error(404, f"network {unquote(m.group(1))} not found")
            if method == "GET" and m.group(2) is None:
                return self._json(200, n.inspect())
            if method == "DELETE" and m.group(2) is None:
                del self.networks[n.id]
                return httpx.Response(204)
            if method == "POST" and m.group(2):
                c = self._find(body["Container"])
                if c is None:
                    return self._error(404, f"No such container: {body['Container']}")
                (n.containers.add if m.group(2) == "connect" else n.containers.discard)(c.id)
                (c.networks.add if m.group(2) == "connect" else c.networks.discard)(n.name)
                return httpx.Response(200)
        if method == "GET" and path == "/events":
            since = int(query.get("since", ["0"])[0])
            lines = "".join(json.dumps(e) + "\n" for e in self.events if e["time"] > since)
            return httpx.Response(200, content=lines.encode())
        return self._error(501, f"FakeEngine: {method} {path} is not a call sandboxd makes")

    def _container_op(self, c: Container, op: str, method: str, query: dict[str, list[str]], body: Any) -> httpx.Response:
        if op == "json" and method == "GET":
            return self._json(200, c.inspect())
        if op == "start" and method == "POST":
            c.running = True
            self._event("container", "start", c)
            return httpx.Response(204)
        if op in ("kill", "stop") and method == "POST":
            if not c.running:
                return self._error(409, f"Container {c.id} is not running")
            self.exit(c.id, 137 if op == "kill" else 143)
            return httpx.Response(204)
        if op == "update" and method == "POST":
            host = c.body.setdefault("HostConfig", {})
            memory = body.get("Memory", host.get("Memory", 0))
            swap = body.get("MemorySwap", host.get("MemorySwap", 0))
            if swap and memory > swap:
                return self._error(500, "Minimum memoryswap limit should be larger than memory limit, see usage")
            host.update(body)
            self.update_calls.append((c.id, dict(body)))
            return self._json(200, {"Warnings": []})
        if op == "stats" and method == "GET":
            if not c.running:
                return self._error(409, f"Container {c.id} is not running")
            return self._json(200, {"memory_stats": {"usage": 0, "stats": {}}, "cpu_stats": {"cpu_usage": {"total_usage": 0}},
                                    "blkio_stats": {"io_service_bytes_recursive": []}, **c.stats})
        return self._error(501, f"FakeEngine: {method} /containers/{{id}}/{op} is not a call sandboxd makes")
