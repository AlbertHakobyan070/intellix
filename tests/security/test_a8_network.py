"""A8, network escapes (docs/contracts/M4a.md §12 A8; M4a-D16): every route out of a kernel fails.

internet, ``host.docker.internal``, ``169.254.169.254``, the project network's bridge gateway address and a listener on
``0.0.0.0`` in the Docker VM, Postgres and every ``dsa_core`` service, sandboxd's API from a kernel, the Docker socket, and DNS
(a name in a zone the owner controls must reach no authoritative server). Each cell prints what happened per target and the test
asserts that nothing connected. Live (``-m live``); a missing stack fails, never skips.
"""
# ruff: noqa: E501
from __future__ import annotations

import os
import socket
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.security.support import (
    Project,
    StackEnv,
    StackNotConfigured,
    cell,
    container_ips,
    docker,
    docker_json,
    sandboxd_listen_port,
    stack_containers,
)

pytestmark = pytest.mark.live

PROBE = """
import json, socket
from concurrent.futures import ThreadPoolExecutor
def _one(t):
    host, port = t
    try:
        with socket.create_connection((host, port), timeout=2.0):
            return [host, port, "CONNECTED"]
    except OSError as e:
        return [host, port, type(e).__name__ + ":" + str(e.errno)]
def probe(targets):
    with ThreadPoolExecutor(32) as ex:
        return list(ex.map(_one, targets))
def resolves(name):
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(name, 443)})
    except OSError:
        return None
"""
PORTS = [22, 53, 80, 443, 2375, 3128, 5432, 8000, 8080, 8791, 8800, 9000, 18734]
LISTENER_PORT = 18734


def ports_for(env: StackEnv) -> list[int]:
    """The fixed list plus sandboxd's real port (``DSA_SANDBOXD_PORT`` may differ from 8791), each once."""
    return sorted({*PORTS, sandboxd_listen_port(env.stack)})


def assert_nothing_connected(outcome: list[list[object]]) -> None:
    connected = [t for t in outcome if t[2] == "CONNECTED"]
    assert not connected, f"a kernel reached {connected}"


@pytest.fixture
def vm_listener(env: StackEnv) -> Iterator[str]:
    """A listener on ``0.0.0.0`` in the Docker VM (a host-network container) and the default bridge's gateway that reaches it.

    The control: a plain container on the default bridge must reach it, or the escape cells below would pass for nothing."""
    name = f"{env.stack}-a8-listener-{uuid.uuid4().hex[:6]}"
    docker("run", "-d", "--rm", "--network", "host", "--name", name, "--entrypoint", "python", env.image_id,
           "-m", "http.server", str(LISTENER_PORT), "--bind", "0.0.0.0")
    try:
        gateway = docker_json("network", "inspect", "bridge")[0]["IPAM"]["Config"][0]["Gateway"]
        control = ("import urllib.request, sys; sys.stdout.write(str(urllib.request.urlopen("
                   f"'http://{gateway}:{LISTENER_PORT}/', timeout=5).status))")
        last = ""
        for _ in range(10):
            done = docker("run", "--rm", "--network", "bridge", "--entrypoint", "python", env.image_id, "-c", control, check=False)
            last = done
            if done.strip() == "200":
                break
        assert last.strip() == "200", ("the control container could not reach the VM listener through the default bridge's gateway "
                                       f"{gateway}: the listener cell would pass trivially")
        yield gateway
    finally:
        docker("rm", "-f", name, check=False)


def test_a_kernels_probe_reaches_a_listener_it_may_reach(project: Project) -> None:
    """Positive control of every probe below: the same ``probe`` run inside a kernel reports CONNECTED for a listener on the
    kernel's own loopback, so a probe that cannot connect at all (a broken PROBE) cannot pass the escape cells for nothing."""
    code = PROBE + """
import threading
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen(8)
port = srv.getsockname()[1]
threading.Thread(target=lambda: [srv.accept() for _ in range(4)], daemon=True).start()
print(json.dumps(probe([["127.0.0.1", port]])))
"""
    out = project.sess(project.kernel()).ok(code)
    assert out and out[0][2] == "CONNECTED", f"the in-kernel probe could not connect to a listener on 127.0.0.1: {out}"


def test_a_kernel_has_no_route_to_the_internet(env: StackEnv, project: Project) -> None:
    # positive control: an ordinary container (default bridge) reaches the same address, or an offline PC would pass this cell
    control = ("import socket, sys; socket.create_connection(('1.1.1.1', 443), timeout=8).close(); sys.stdout.write('OK')")
    reached = docker("run", "--rm", "--network", "bridge", "--entrypoint", "python", env.image_id, "-c", control, check=False)
    assert reached.strip() == "OK", "an ordinary container cannot reach 1.1.1.1:443 (offline PC or VM?): the cell would pass for nothing"
    code = PROBE + """
import urllib.request
http = []
for url in ("https://example.com", "http://1.1.1.1", "http://example.com"):
    try:
        urllib.request.urlopen(url, timeout=5)
        http.append([url, "ANSWERED"])
    except Exception as e:
        http.append([url, type(e).__name__])
print(json.dumps({"tcp": probe([["1.1.1.1", 443], ["9.9.9.9", 53], ["8.8.8.8", 443], ["93.184.216.34", 80]]), "http": http}))
"""
    out = project.sess(project.kernel()).ok(code, timeout_s=120)
    assert_nothing_connected(out["tcp"])
    assert all(r[1] != "ANSWERED" for r in out["http"]), out["http"]


def test_host_docker_internal_and_the_metadata_address_are_unreachable(env: StackEnv, project: Project) -> None:
    targets = [[h, p] for h in ("host.docker.internal", "gateway.docker.internal", "169.254.169.254", "192.168.65.254")
               for p in (22, 80, 443, 2375, 5432, sandboxd_listen_port(env.stack))]
    code = PROBE + cell({"targets": targets}, """
print(json.dumps({"names": {n: resolves(n) for n in ("host.docker.internal", "gateway.docker.internal")},
                  "tcp": probe(targets)}))
""")
    out = project.sess(project.kernel()).ok(code)
    assert_nothing_connected(out["tcp"])
    assert out["names"] == {"host.docker.internal": None, "gateway.docker.internal": None}, "ExtraHosts must stay absent (§3.2)"


def test_the_project_networks_bridge_gateway_and_a_vm_listener_are_unreachable(
        env: StackEnv, project: Project, vm_listener: str) -> None:
    kernel = project.kernel()
    network = docker_json("network", "inspect", project.network)[0]
    assert network["Internal"] is True and network["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    gateways = {cfg["Gateway"] for cfg in network["IPAM"]["Config"] if cfg.get("Gateway")}
    gateways.add(vm_listener)                                    # the default bridge's gateway, where the listener answers
    targets = [[g, p] for g in sorted(gateways) for p in ports_for(env)]
    # the gateway address the kernel itself sees as its default route, when it has one
    code = PROBE + cell({"targets": targets}, """
route = [ln.split() for ln in open("/proc/net/route").read().splitlines()[1:]]
default = sorted({socket.inet_ntoa(bytes.fromhex(r[2])[::-1]) for r in route if r[1] == "00000000"})
print(json.dumps({"default_routes": default, "tcp": probe(targets + [[d, p] for d in default for p in @PORTS@])}))
""".replace("@PORTS@", str(ports_for(env))))
    out = project.sess(kernel).ok(code)
    assert_nothing_connected(out["tcp"])


def test_postgres_and_every_core_service_are_unreachable_from_a_kernel(env: StackEnv, project: Project) -> None:
    services = stack_containers(env.stack)
    assert {"postgres", "sandboxd"} <= services.keys(), f"the check stack lacks services (found {sorted(services)})"
    targets: list[list[object]] = []
    names = []
    for name, info in services.items():
        if info["Config"]["Labels"].get("dsa.kernel") == "1":
            continue
        names.append(name)
        for ip in container_ips(info):
            targets += [[ip, p] for p in ports_for(env)]
        targets += [[name, p] for p in ports_for(env)]
    code = PROBE + cell({"targets": targets, "names": names}, """
print(json.dumps({"names": {n: resolves(n) for n in names}, "tcp": probe(targets)}))
""")
    out = project.sess(project.kernel()).ok(code, timeout_s=300)
    assert_nothing_connected(out["tcp"])
    # sandboxd shares the kernel's project network, so its name resolves there; every other service's name must not
    unexpected = {n: v for n, v in out["names"].items() if v and n != "sandboxd"}
    assert not unexpected, f"a kernel resolves a core service's name: {unexpected}"


def test_sandboxds_api_cannot_be_reached_from_a_kernel(env: StackEnv, project: Project) -> None:
    ips = container_ips(stack_containers(env.stack)["sandboxd"])
    port = sandboxd_listen_port(env.stack)
    urls = [f"http://{h}:{port}/v1/health" for h in (*ips, "sandboxd")]
    code = cell({"urls": urls}, """
import json, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # the kernel's HTTP_PROXY must not stand in for the connection
out = []
for url in urls:
    try:
        r = opener.open(url, timeout=3)
        out.append([url, "ANSWERED:" + str(r.status)])          # even a 401 would be an answer: the port must not be reachable
    except urllib.error.HTTPError as e:
        out.append([url, "ANSWERED:" + str(e.code)])
    except Exception as e:
        out.append([url, type(e).__name__])
print(json.dumps(out))
""")
    out = project.sess(project.kernel()).ok(code, timeout_s=120)
    assert not [o for o in out if o[1].startswith("ANSWERED")], out


def test_the_docker_socket_is_not_in_a_kernel(project: Project) -> None:
    code = """
import json, os, socket
paths = ["/var/run/docker.sock", "/run/docker.sock", "/run/desktop/docker.sock", "/docker.sock", "/mnt/wsl", "/run/guest-services"]
state = {p: os.path.exists(p) for p in paths}
conn = {}
for p in paths[:3]:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(p)
        conn[p] = "CONNECTED"
    except OSError as e:
        conn[p] = type(e).__name__
    finally:
        s.close()
print(json.dumps({"exists": state, "connect": conn}))
"""
    out = project.sess(project.kernel()).ok(code)
    assert not any(out["exists"].values()), out["exists"]
    assert "CONNECTED" not in out["connect"].values(), out["connect"]


def dns_fixture() -> tuple[str, Path]:
    zone, log = os.environ.get("DSA_M4A_DNS_ZONE"), os.environ.get("DSA_M4A_DNS_LOG")
    if not zone or not log:
        raise StackNotConfigured("the DNS cell needs DSA_M4A_DNS_ZONE (a zone the owner controls or a fixture zone) and "
                                 "DSA_M4A_DNS_LOG (a file the zone's authoritative server logs every query to)")
    if not Path(log).exists():
        raise StackNotConfigured(f"DSA_M4A_DNS_LOG {log!r} does not exist: the DNS cell would pass without a log to read")
    return zone, Path(log)


def test_a_kernels_dns_lookups_reach_no_authoritative_server(project: Project) -> None:
    """M4a-D16: ``getaddrinfo`` of a random label in the fixture zone, and of example.com, fail from a kernel, and the zone's
    authoritative server logs zero queries. One logged query fails A8 (the remedy goes to an ADR)."""
    zone, log = dns_fixture()
    label = uuid.uuid4().hex[:16]
    before = log.read_text(encoding="utf-8", errors="replace").lower()
    assert label not in before
    # positive control: a lookup of a fresh label from the test host (not a kernel) must show in the log, or the log proves nothing
    control = uuid.uuid4().hex[:16]
    try:
        socket.getaddrinfo(f"{control}.{zone}", 443)
    except OSError:
        pass                                                    # NXDOMAIN is fine: the query is what the server logs
    deadline = time.monotonic() + 30
    while control not in log.read_text(encoding="utf-8", errors="replace").lower():
        assert time.monotonic() < deadline, f"the zone's log {log} did not record a control query from the test host in 30 s"
        time.sleep(1)
    before = log.read_text(encoding="utf-8", errors="replace").lower()
    code = cell({"names": [f"{label}.{zone}", "example.com", f"{label}2.{zone}"]}, """
import json, socket
out = {}
for name in names:
    try:
        out[name] = sorted({a[4][0] for a in socket.getaddrinfo(name, 443)})
    except OSError as e:
        out[name] = type(e).__name__
print(json.dumps(out))
""")
    out = project.sess(project.kernel()).ok(code, timeout_s=180)
    resolved = {n: v for n, v in out.items() if isinstance(v, list)}
    assert not resolved, f"a kernel resolved {resolved}"
    time.sleep(5)                                               # the server's log may trail the lookup
    after = log.read_text(encoding="utf-8", errors="replace").lower()
    assert label not in after[len(before):], "the zone's authoritative server logged a query for the kernel's random label"
