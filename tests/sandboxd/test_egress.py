"""M4-4 egress: the squid.conf lint, a model of Squid's ACL evaluation over the real conf and the generated includes, and the
backend's grant, revoke, TTL and log behaviour against a fake Engine (M4a §3.6, §11 M4-4).

``SquidModel`` is a small model of ``http_access`` (first matching rule decides; a rule's ACLs are ANDed left to right and stop at
the first miss; ACLs of one name are ORed) with a resolver that logs every query. It checks the conf's ORDER, which is the
contract; it does not prove Squid's behaviour (A7 does, live).
"""
from __future__ import annotations

import asyncio
import glob
import ipaddress
import json
import re
from pathlib import Path

import httpx
import pytest

from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.app import ApiError
from ds_agents.sandboxd.docker_ops import DockerError, DockerOps
from ds_agents.sandboxd.egress import _BASE_TEXT, SquidEgress, render_project_include

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / "images" / "egress" / "squid.conf"
STACK = "dsa-test"
SUBNET_A, SUBNET_B = "172.30.1.0/24", "172.30.2.0/24"
KERNEL_A, KERNEL_B = "172.30.1.5", "172.30.2.5"
EID = "e" * 64


# --- a fake Engine for the calls the backend makes ------------------------------------------------------------------------------


class Engine:
    def __init__(self, subnets: dict[str, str]) -> None:
        self.subnets = {f"{STACK}_sbx_{p}": s for p, s in subnets.items()}
        self.connected: set[str] = set()
        self.calls: list[tuple[str, str, object]] = []
        self.egress_present = True
        self.extra_egress = 0                                        # more containers matching the labels
        self.lose_connect_answer = 0
        self.running = True
        self.kill_failures = 0                                       # the next N kills answer 500
        self.disconnect_failures = 0
        self.lose_disconnect_answer = 0
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = re.sub(r"^/v[0-9.]+", "", request.url.path)
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path + (f"?{request.url.query.decode()}" if request.url.query else ""), body))
        if m := re.fullmatch(r"/networks/([^/]+)/(connect|disconnect)", path):
            if m.group(2) == "connect":
                if m.group(1) in self.connected:
                    return httpx.Response(403, json={"message": "endpoint exists"})
                self.connected.add(m.group(1))
                if self.lose_connect_answer > 0:                     # Docker applies it, the answer is lost
                    self.lose_connect_answer -= 1
                    raise httpx.ReadTimeout("answer lost")
                return httpx.Response(200)
            if self.lose_disconnect_answer > 0:                      # Docker applies it, the answer is lost
                self.lose_disconnect_answer -= 1
                self.connected.discard(m.group(1))
                raise httpx.ReadTimeout("answer lost")
            if self.disconnect_failures > 0:
                self.disconnect_failures -= 1
                return httpx.Response(500, json={"message": "transient"})
            if m.group(1) not in self.connected:                     # Docker refuses: the container is not on that network
                return httpx.Response(500, json={"message": "container egress is not connected to the network"})
            self.connected.discard(m.group(1))
            return httpx.Response(200)
        if m := re.fullmatch(r"/networks/([^/]+)", path):
            name = m.group(1)
            if name not in self.subnets:
                return httpx.Response(404, json={"message": "no such network"})
            return httpx.Response(200, json={"Name": name, "IPAM": {"Config": [{"Subnet": self.subnets[name]}]}})
        if request.method == "GET" and path == "/networks":
            return httpx.Response(200, json=[{"Name": n} for n in self.subnets])
        if request.method == "GET" and path == "/containers/json":
            want = json.loads(request.url.params.get("filters", "{}")).get("label")
            if want != [f"com.docker.compose.project={STACK}", "com.docker.compose.service=egress"]:
                return httpx.Response(200, json=[])
            n = (1 if self.egress_present else 0) + self.extra_egress
            return httpx.Response(200, json=[{"Id": EID if i == 0 else f"{i:x}" * 64} for i in range(n)])
        if re.fullmatch(f"/containers/{EID}/kill", path):
            if self.kill_failures > 0:
                self.kill_failures -= 1
                return httpx.Response(500, json={"message": "transient"})
            if not self.running:
                return httpx.Response(409, json={"message": "container is not running"})
            return httpx.Response(204 if self.egress_present else 404, json={"message": "no such container"})
        if re.fullmatch(f"/containers/{EID}/json", path):
            info = {"Id": "e" * 64, "State": {"Running": self.running},
                    "NetworkSettings": {"Networks": dict.fromkeys(self.connected, {})}}
            return httpx.Response(200 if self.egress_present else 404, json=info)
        return httpx.Response(501, json={"message": f"{request.method} {path}"})

    def hups(self) -> int:
        return sum(1 for m, p, _ in self.calls if p == f"/containers/{EID}/kill?signal=SIGHUP" and m == "POST")


# --- a model of Squid over the real conf --------------------------------------------------------------------------------------


class Resolver:
    def __init__(self, zone: dict[str, list[str]]) -> None:
        self.zone, self.queries = zone, []

    def resolve(self, host: str) -> list[str]:
        self.queries.append(host)
        return self.zone.get(host, [])


class SquidModel:
    FAST = {"method", "port", "src", "localport"}

    def __init__(self, conf: Path, grants: Path, resolver: Resolver) -> None:
        self.resolver = resolver
        self.acls: dict[str, list[tuple[str, bool, list[str]]]] = {}
        self.rules: list[tuple[str, list[str]]] = []                  # (action, [term...]) in file order
        self.lines = self._read(conf, grants)
        for words in self.lines:
            if words[0] == "acl":
                flags = [w for w in words[3:] if w == "-n"]
                self.acls.setdefault(words[1], []).append((words[2], bool(flags), [w for w in words[3:] if w != "-n"]))
            elif words[0] == "http_access":
                self.rules.append((words[1], words[2:]))

    @staticmethod
    def _read(conf: Path, grants: Path) -> list[list[str]]:
        out: list[list[str]] = []
        for raw in conf.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            words = line.split()
            if words[0] == "include":
                assert words[1] == "/etc/squid/grants/*.conf"
                files = sorted(glob.glob(str(grants / "*.conf")))
                assert files, "Squid aborts when the include glob matches nothing"
                for f in files:
                    body = Path(f).read_text(encoding="utf-8").splitlines()
                    out += [w.split() for w in (x.split("#", 1)[0].strip() for x in body) if w]
            else:
                out.append(words)
        return out

    def _match_acl(self, name: str, src: str, method: str, host: str, port: int) -> bool:
        for kind, no_lookup, values in self.acls[name]:                  # KeyError: an undefined ACL (Squid refuses)
            if kind == "method" and method in values:
                return True
            if kind == "port" and str(port) in values:
                return True
            if kind == "src" and any(ipaddress.ip_address(src) in ipaddress.ip_network(v) for v in values):
                return True
            if kind == "dstdomain":
                if not no_lookup and _is_ip(host):
                    self.resolver.queries.append(f"PTR {host}")          # the reverse lookup -n exists to prevent
                if any(host == v or (v.startswith(".") and host.endswith(v)) for v in values):
                    return True
            if kind == "dst":
                if not _is_ip(host) and host not in self._cache:
                    self._cache[host] = self.resolver.resolve(host)
                addrs = [host] if _is_ip(host) else self._cache[host]
                for a in addrs:
                    ip = ipaddress.ip_address(a)
                    if any(ip in ipaddress.ip_network(v) for v in values):
                        return True
        return False

    def allowed(self, src: str, host: str, port: int = 443, method: str = "CONNECT") -> bool:
        self._cache: dict[str, list[str]] = {}          # the ipcache: one lookup per name per request
        for action, terms in self.rules:
            hit = True
            for term in terms:
                neg = term.startswith("!")
                if self._match_acl(term.lstrip("!"), src, method, host, port) == neg:
                    hit = False
                    break
            if hit:
                return action == "allow"
        raise AssertionError("no rule matched (squid's default would invert the last rule)")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# --- fixtures ----------------------------------------------------------------------------------------------------------------


def _request(hosts=("api.example.com",), ttl=60, policy="cloud_ok"):
    return c.EgressGrantRequest(allow_hosts=hosts, ttl_s=ttl, gate_id="gate_" + "A" * 26, run_id="run_" + "A" * 26,
                                step_id="fetch.data", attempt=1, data_policy=policy)


class Sleeper:
    """A sleep the test releases: ``await sleeper(n)`` waits until ``fire()``."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.asked: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)
        await self.event.wait()

    def fire(self) -> None:
        self.event.set()


@pytest.fixture
def env(tmp_path):
    engine = Engine({"pa": SUBNET_A, "pb": SUBNET_B})
    grants, log = tmp_path / "grants", tmp_path / "access.log"
    log.write_text("", encoding="utf-8")
    grants.mkdir()
    (grants / "00-base.conf").write_text(_BASE_TEXT, encoding="utf-8")       # as the image seeds the volume
    sleeper = Sleeper()
    clock = {"t": 1000.0}
    eg = SquidEgress(DockerOps(engine.transport), stack=STACK, grants_dir=grants, log_path=log, max_ttl_s=3600, log_lines=3,
                     wall=lambda: clock["t"], sleep=sleeper)
    resolver = Resolver({"api.example.com": ["93.184.216.34"], "other.example.org": ["93.184.216.35"],
                         "evil.example.net": ["10.0.0.7"], "mapped.example.net": ["::ffff:169.254.169.254"],
                         "mixed.example.net": ["93.184.216.36", "169.254.169.254"]})
    return type("Env", (), {"engine": engine, "eg": eg, "grants": grants, "log": log, "sleeper": sleeper, "clock": clock,
                            "resolver": resolver, "squid": lambda self: SquidModel(CONF, grants, resolver)})()


# --- the conf lint (M4a §3.6) -------------------------------------------------------------------------------------------------


def _conf_lines() -> list[list[str]]:
    return [w.split() for w in (x.split("#", 1)[0].strip() for x in CONF.read_text(encoding="utf-8").splitlines()) if w]


def test_conf_has_the_to_blocked_acl_and_dns_nameservers():
    blocked = [v for w in _conf_lines() if w[:3] == ["acl", "to_blocked", "dst"] for v in w[3:]]
    assert {"::/128", "::ffff:0:0/96", "::1", "fc00::/7", "fe80::/10", "169.254.0.0/16", "10.0.0.0/8", "127.0.0.0/8",
            "172.16.0.0/12",            "192.168.0.0/16", "100.64.0.0/10", "0.0.0.0/8", "224.0.0.0/4"} <= set(blocked)
    assert any(w[0] == "dns_nameservers" and len(w) >= 2 for w in _conf_lines())
    assert ["http_access", "deny", "CONNECT", "to_blocked"] in _conf_lines()


def test_rule_order_has_only_fast_acls_before_the_guard_and_deny_before_every_allow(env):
    asyncio.run(_grant_two(env))
    model = env.squid()
    guard = next(i for i, (a, t) in enumerate(model.rules) if (a, t) == ("deny", ["CONNECT", "to_blocked"]))
    for _action, terms in model.rules[:guard]:
        for term in terms:
            for kind, no_lookup, _ in model.acls[term.lstrip("!")]:
                assert kind in SquidModel.FAST or (kind == "dstdomain" and no_lookup), (term, kind, no_lookup)
    seen_deny = False
    for action, _ in model.rules:
        assert action in ("allow", "deny")
        if action == "allow":
            assert seen_deny, "an allow before any deny"
        else:
            seen_deny = True
    assert model.rules[-1] == ("deny", ["all"])
    assert guard > 0 and all(a == "deny" for a, _ in model.rules[:guard])
    # every grant include's dstdomain carries -n
    for f in env.grants.glob("*.conf"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if " dstdomain " in line:
                assert " dstdomain -n " in line


async def _grant_two(env, hosts_a=("api.example.com",), hosts_b=("other.example.org",)):
    await env.eg.grant("pa", _request(hosts_a))
    await env.eg.grant("pb", _request(hosts_b))


# --- behaviour of the rules ----------------------------------------------------------------------------------------------------


async def test_a_host_is_refused_without_a_grant_granted_host_allowed_another_refused(env):
    squid = env.squid()
    assert squid.allowed(KERNEL_A, "api.example.com") is False       # no grant yet
    await env.eg.grant("pa", _request())
    squid = env.squid()
    assert squid.allowed(KERNEL_A, "api.example.com") is True
    assert squid.allowed(KERNEL_A, "other.example.org") is False
    assert squid.allowed(KERNEL_A, "api.example.com", port=80) is False
    assert squid.allowed(KERNEL_A, "api.example.com", method="GET") is False
    assert squid.allowed(KERNEL_B, "api.example.com") is False       # another project's subnet has no grant


async def test_an_ungranted_name_is_denied_with_zero_dns_queries_from_a_project_with_and_without_a_grant(env):
    await env.eg.grant("pa", _request())
    squid = env.squid()
    for src in (KERNEL_A, KERNEL_B):                                  # pa holds a grant; pb does not
        for host in ("zz9plural.exfil.example.org", "169.254.169.254", "10.1.2.3", "other.example.org"):
            assert squid.allowed(src, host) is False
    # the granted name from the project without a grant is also denied before any lookup
    assert squid.allowed(KERNEL_B, "api.example.com") is False
    assert env.resolver.queries == []
    assert squid.allowed(KERNEL_A, "api.example.com") is True         # and only a granted name is ever resolved
    assert env.resolver.queries == ["api.example.com"]


async def test_a_granted_name_that_resolves_to_an_internal_address_is_not_connected(env):
    await env.eg.grant("pa", _request(("evil.example.net", "mapped.example.net", "mixed.example.net", "api.example.com")))
    squid = env.squid()
    assert squid.allowed(KERNEL_A, "evil.example.net") is False
    assert squid.allowed(KERNEL_A, "mapped.example.net") is False     # ::ffff:0:0/96
    assert squid.allowed(KERNEL_A, "mixed.example.net") is False      # any internal answer denies the name
    assert squid.allowed(KERNEL_A, "api.example.com") is True


async def test_two_projects_grants_do_not_cross(env):
    await _grant_two(env)
    squid = env.squid()
    assert squid.allowed(KERNEL_A, "api.example.com") and squid.allowed(KERNEL_B, "other.example.org")
    assert not squid.allowed(KERNEL_A, "other.example.org") and not squid.allowed(KERNEL_B, "api.example.com")


async def test_grant_connects_egress_with_its_alias_and_reloads_squid(env):
    g = await env.eg.grant("pa", _request(ttl=90))
    assert g.expires_in_s == 90 and g.grant_id
    assert f"{STACK}_sbx_pa" in env.engine.connected
    connect = next(b for m, p, b in env.engine.calls if p.endswith("/connect"))
    assert connect["Container"] == EID and connect["EndpointConfig"]["Aliases"] == ["egress"]
    assert env.engine.hups() == 1
    text = (env.grants / "p-pa.conf").read_text(encoding="utf-8")
    assert render_project_include("pa", SUBNET_A, ["api.example.com"]) == text


async def test_grant_refusals(env):
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request(policy="local_only"))
    assert (e.value.status, e.value.code) == (409, "egress_local_only")
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request(ttl=3601))
    assert e.value.status == 422
    with pytest.raises(ApiError) as e:
        await env.eg.grant("nope", _request())
    assert (e.value.status, e.value.code) == (404, "not_found")
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa/../x", _request())
    assert e.value.status in (400, 422)
    assert not list(env.grants.glob("*.conf")) or all(f.name == "00-base.conf" for f in env.grants.glob("*.conf"))
    assert env.engine.connected == set()


# --- revocation, TTL and the log ------------------------------------------------------------------------------------------------


async def test_delete_revokes_disconnects_when_the_project_holds_no_live_grant(env):
    g1 = await env.eg.grant("pa", _request(("api.example.com",)))
    g2 = await env.eg.grant("pa", _request(("other.example.org",)))
    assert env.squid().allowed(KERNEL_A, "api.example.com") and env.squid().allowed(KERNEL_A, "other.example.org")
    await env.eg.revoke(g1.grant_id)
    assert not env.squid().allowed(KERNEL_A, "api.example.com") and env.squid().allowed(KERNEL_A, "other.example.org")
    assert f"{STACK}_sbx_pa" in env.engine.connected                  # one live grant left
    await env.eg.revoke(g2.grant_id)
    assert not env.squid().allowed(KERNEL_A, "other.example.org")
    assert env.engine.connected == set()
    assert not (env.grants / "p-pa.conf").exists()
    cut_then_reload = [p for _, p, _ in env.engine.calls if "kill" in p or "disconnect" in p]
    assert cut_then_reload[-2:] == [f"/networks/{STACK}_sbx_pa/disconnect", f"/containers/{EID}/kill?signal=SIGHUP"]


async def test_ttl_revokes_and_keeps_the_log_until_the_next_delete(env):
    g = await env.eg.grant("pa", _request(ttl=30))
    await asyncio.sleep(0)
    assert env.sleeper.asked == [30]
    env.log.write_text(f"1001.250|{KERNEL_A}|CONNECT|api.example.com:443|200|512\n", encoding="utf-8")
    env.clock["t"] = 1100.0
    env.sleeper.fire()
    for _ in range(20):
        await asyncio.sleep(0)
    assert not env.squid().allowed(KERNEL_A, "api.example.com")
    assert env.engine.connected == set()
    out = await env.eg.revoke(g.grant_id)                             # DELETE after the TTL returns the kept log
    assert out["log"] == [{"ts": 1001.25, "host": "api.example.com", "method": "CONNECT", "status": 200, "bytes": 512}]
    assert out["truncated"] == 0
    with pytest.raises(ApiError) as e:
        await env.eg.revoke(g.grant_id)                               # returned once
    assert (e.value.status, e.value.code) == (404, "not_found")


async def test_the_log_is_scoped_to_the_project_and_the_grant_window_capped_and_returned_once(env):
    g = await env.eg.grant("pa", _request())
    env.clock["t"] = 1100.0
    lines = [f"999.000|{KERNEL_A}|CONNECT|api.example.com:443|200|1",          # before the grant
             f"1001.000|{KERNEL_A}|CONNECT|api.example.com:443|200|10",
             f"1002.000|{KERNEL_B}|CONNECT|api.example.com:443|403|0",         # another project's source
             f"1003.000|{KERNEL_A}|CONNECT|other.example.org:443|403|0",
             f"1004.000|{KERNEL_A}|CONNECT|api.example.com:443|200|20",
             f"1005.000|{KERNEL_A}|CONNECT|api.example.com:443|200|30",
             "garbage"]
    env.log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = await env.eg.revoke(g.grant_id)
    assert [x["bytes"] for x in out["log"]] == [0, 20, 30] and out["truncated"] == 2       # the last 3 entries; +1 unparsed
    assert out["log"][0] == {"ts": 1003.0, "host": "other.example.org", "method": "CONNECT", "status": 403, "bytes": 0}
    assert "unparsed" not in out and "log_missing" not in out        # the frozen answer is {log, truncated}
    c.EgressLogLine.model_validate(out["log"][0])
    with pytest.raises(ApiError):
        await env.eg.revoke(g.grant_id)


async def test_startup_drops_every_grant_and_disconnects_egress_from_this_stacks_networks(env):
    await _grant_two(env)
    (env.grants / "stale.conf").write_text("acl sbx_x src 1.2.3.0/24\n", encoding="utf-8")
    fresh = SquidEgress(DockerOps(env.engine.transport), stack=STACK, grants_dir=env.grants, log_path=env.log, max_ttl_s=3600,
                        log_lines=3, wall=lambda: 5.0, sleep=env.sleeper)
    await fresh.startup()
    assert env.engine.connected == set()
    assert sorted(f.name for f in env.grants.glob("*.conf")) == ["00-base.conf"]
    assert not SquidModel(CONF, env.grants, env.resolver).allowed(KERNEL_A, "api.example.com")
    assert env.engine.hups() >= 3                                      # two grants, then the startup reload
    with pytest.raises(ApiError):
        await fresh.revoke("anything")


async def test_startup_without_a_running_egress_container_only_clears_the_files(env):
    await env.eg.grant("pa", _request())
    env.engine.egress_present = False
    env.engine.calls.clear()
    await env.eg.startup()
    assert [f.name for f in env.grants.glob("*.conf")] == ["00-base.conf"]
    assert not any(p.endswith("/kill?signal=SIGHUP") for _, p, _ in env.engine.calls)


# --- the image files ---------------------------------------------------------------------------------------------------------


def test_the_image_files_run_unprivileged_and_copy_the_fixed_conf():
    text = (ROOT / "images" / "egress" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^USER proxy$", text, re.M) and "squid.conf" in text
    assert "ADD http" not in text and "curl" not in text and "wget" not in text
    ep = (ROOT / "images" / "egress" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "exec squid -N" in ep and "DSA_EGRESS_DNS" in ep


def test_base_image_is_pinned_by_digest():
    text = (ROOT / "images" / "egress" / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"^FROM \S+@sha256:([0-9a-f]{64})$", text, re.M)
    assert m and set(m.group(1)) != {"0"}


# --- review fixes: fail-closed revocation, startup, bounded log, names --------------------------------------------------------


async def _spin(n=30):
    for _ in range(n):
        await asyncio.sleep(0)


async def _kept(env, grant_id):
    """Wait (the log scan runs in a thread) until the TTL task has stored the grant kept log."""
    for _ in range(300):
        if env.eg._grants[grant_id].kept is not None:
            return env.eg._grants[grant_id].kept
        await asyncio.sleep(0.01)
    raise AssertionError("the TTL task never stored a kept log")


async def test_delete_with_a_failing_reload_is_retryable_and_cuts_the_network_first(env):
    g = await env.eg.grant("pa", _request())
    env.engine.kill_failures = 1
    with pytest.raises(ApiError) as e:
        await env.eg.revoke(g.grant_id)
    assert (e.value.status, e.value.code) == (409, "egress_unavailable")
    assert env.engine.connected == set()                              # disconnect ran first, even though the reload failed
    out = await env.eg.revoke(g.grant_id)                             # retry: no AssertionError, the grant is revoked
    assert out["truncated"] == 0
    assert env.engine.hups() == 3                                     # the grant's reload, the failed one, the successful retry
    with pytest.raises(ApiError):
        await env.eg.revoke(g.grant_id)


async def test_delete_with_a_failing_disconnect_still_reloads_and_can_be_retried(env):
    g = await env.eg.grant("pa", _request())
    env.engine.disconnect_failures = 1
    with pytest.raises(ApiError):
        await env.eg.revoke(g.grant_id)
    assert not (env.grants / "p-pa.conf").exists() and env.engine.hups() == 2     # reload still ran
    assert env.engine.connected == {f"{STACK}_sbx_pa"}
    await env.eg.revoke(g.grant_id)
    assert env.engine.connected == set()


async def test_ttl_revocation_retries_after_a_failed_reload_and_logs_it(env, caplog):
    g = await env.eg.grant("pa", _request(ttl=30))
    await asyncio.sleep(0)
    env.engine.kill_failures = 1
    env.sleeper.fire()
    with caplog.at_level("ERROR", logger="ds_agents.sandboxd.egress"):
        await _spin()
    assert any("egress_revoke_failed" in r.getMessage() for r in caplog.records)
    assert env.engine.connected == set()
    assert env.engine.hups() == 3                                      # the grant's, the failed one, the retry
    out = await env.eg.revoke(g.grant_id)                              # the kept log is available afterwards
    assert out["truncated"] == 0


async def test_a_disconnect_whose_answer_was_lost_is_not_repeated_and_the_delete_succeeds(env):
    g = await env.eg.grant("pa", _request())
    env.engine.lose_disconnect_answer = 1
    with pytest.raises(ApiError) as e:
        await env.eg.revoke(g.grant_id)
    assert e.value.code == "egress_unavailable" and env.engine.connected == set()
    out = await env.eg.revoke(g.grant_id)                              # egress is already detached: no second disconnect
    assert out["truncated"] == 0


async def test_ttl_revocation_survives_an_oserror_from_the_file_write_and_retries(env, caplog, monkeypatch):
    g1 = await env.eg.grant("pa", _request(ttl=30))
    await env.eg.grant("pa", _request(hosts=("other.example.org",), ttl=3000))        # the project file is rewritten, not removed
    await asyncio.sleep(0)
    real, fails = env.eg._write, {"n": 1}

    def flaky(name, text):
        if fails["n"]:
            fails["n"] -= 1
            raise OSError(28, "no space left on device")
        real(name, text)

    monkeypatch.setattr(env.eg, "_write", flaky)
    env.sleeper.fire()
    with caplog.at_level("ERROR", logger="ds_agents.sandboxd.egress"):
        await _spin()
    assert any("egress_revoke_failed" in r.getMessage() for r in caplog.records)
    assert env.eg._grants[g1.grant_id].revoked                         # retried after the failed write, not abandoned


async def test_a_failed_grant_reload_disconnects_egress_again(env):
    env.engine.kill_failures = 1
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request())
    assert (e.value.status, e.value.code) == (409, "egress_unavailable")
    assert env.engine.connected == set()
    assert not (env.grants / "p-pa.conf").exists()


async def test_startup_disconnects_only_the_networks_egress_is_attached_to(env):
    await env.eg.grant("pa", _request())                                # pb is never attached: Docker would refuse its disconnect
    fresh = SquidEgress(DockerOps(env.engine.transport), stack=STACK, grants_dir=env.grants, log_path=env.log, sleep=env.sleeper)
    await fresh.startup()
    assert env.engine.connected == set()


async def test_startup_disconnects_a_stopped_egress_container_too(env):
    await env.eg.grant("pa", _request())
    env.engine.running = False
    env.engine.calls.clear()
    await env.eg.startup()
    assert env.engine.connected == set()
    assert not any(p.endswith("/kill?signal=SIGHUP") for _, p, _ in env.engine.calls)


async def test_the_log_scan_builds_at_most_log_lines_objects_and_starts_at_the_grant_offset(env, monkeypatch):
    env.log.write_text(f"1001.000|{KERNEL_A}|CONNECT|old.example.org:443|200|1\n", encoding="utf-8")   # before the grant
    g = await env.eg.grant("pa", _request())
    built = []
    real = c.EgressLogLine
    monkeypatch.setattr(c, "EgressLogLine", lambda **kw: built.append(kw) or real(**kw))
    with env.log.open("a", encoding="utf-8") as f:
        for i in range(2000):
            f.write(f"1002.000|{KERNEL_A}|CONNECT|{'h' * 4000}{i}.example.org:443|403|0\n")
    env.clock["t"] = 1100.0
    out = await env.eg.revoke(g.grant_id)
    assert len(out["log"]) == 3 and 1 <= out["truncated"] <= 1997      # a byte-capped window; the pre-grant line is not counted
    assert len(built) == 3
    assert out["truncated"] < 400                                      # a 1 MB window holds ~260 of these lines; uncapped is 1997
    assert [x["host"].startswith("h") for x in out["log"]] == [True] * 3


async def test_a_project_named_granted_is_refused_and_00_base_cannot_overwrite_the_base_file(env):
    with pytest.raises(ApiError) as e:
        await env.eg.grant("granted", _request())
    assert e.value.status == 422
    await env.eg.startup()                                              # writes the base file
    env.engine.subnets[f"{STACK}_sbx_00-base"] = "172.30.9.0/24"
    await env.eg.grant("00-base", _request())
    assert (env.grants / "00-base.conf").read_text(encoding="utf-8").startswith("# DS Agents")
    assert (env.grants / "p-00-base.conf").exists()


async def test_a_host_with_a_hyphen_edge_label_is_refused(env):
    for host in ("-i.example.com", "a-.example.com"):
        with pytest.raises(ApiError) as e:
            await env.eg.grant("pa", _request((host,)))
        assert e.value.status == 422


# --- wave 2 fixes: labels, lost connect, unreadable log, kept-log notice, fail-closed writes, tail read ------------------------


async def test_the_egress_container_is_found_by_the_stacks_compose_labels(env):
    await env.eg.grant("pa", _request())
    assert any(p.startswith("/containers/json") for _, p, _ in env.engine.calls)   # the fake answers only for the exact labels
    assert not any("/containers/egress/" in p for _, p, _ in env.engine.calls)


@pytest.mark.parametrize("present,extra", [(False, 0), (True, 1)])
async def test_none_or_several_egress_containers_refuse_the_grant_500_egress_unavailable(env, present, extra):
    env.engine.egress_present, env.engine.extra_egress = present, extra
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request())
    assert (e.value.status, e.value.code) == (500, "egress_unavailable")
    assert env.engine.connected == set() and not list(env.grants.glob("p-*.conf"))


async def test_startup_with_several_egress_containers_raises(env):
    env.engine.extra_egress = 1
    with pytest.raises(ApiError) as e:
        await env.eg.startup()
    assert e.value.code == "egress_unavailable"


async def test_a_lost_connect_answer_is_cut_and_a_later_grant_works(env):
    env.engine.lose_connect_answer = 1
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request())
    assert (e.value.status, e.value.code) == (409, "egress_unavailable")
    assert env.engine.connected == set()
    await env.eg.grant("pa", _request())
    assert env.engine.connected == {f"{STACK}_sbx_pa"}


async def test_an_unreadable_access_log_is_logged_and_does_not_undo_the_revocation(env, caplog, monkeypatch):
    g = await env.eg.grant("pa", _request())
    real = Path.open

    def deny(self, *a, **kw):
        if self == env.log:
            raise PermissionError(13, "denied")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "open", deny)
    with caplog.at_level("ERROR", logger="ds_agents.sandboxd.egress"):
        out = await env.eg.revoke(g.grant_id)
    assert out == {"log": [], "truncated": 1}                          # 1 = "lost", not "none"
    assert any("egress_log_unreadable" in r.getMessage() and "errno=13" in r.getMessage() for r in caplog.records)
    assert env.engine.connected == set() and g.grant_id not in env.eg._grants


async def test_an_unreadable_access_log_after_a_ttl_still_records_the_kept_log(env, monkeypatch):
    g = await env.eg.grant("pa", _request(ttl=30))
    await asyncio.sleep(0)
    real = Path.open

    def deny(self, *a, **kw):
        if self == env.log:
            raise PermissionError(13, "denied")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "open", deny)
    env.sleeper.fire()
    assert await _kept(env, g.grant_id) == {"log": [], "truncated": 1}


async def test_aclose_logs_each_kept_log_size_without_hosts(env, caplog):
    g = await env.eg.grant("pa", _request(ttl=30))
    await asyncio.sleep(0)
    env.log.write_text(f"1001.250|{KERNEL_A}|CONNECT|api.example.com:443|200|512\n", encoding="utf-8")
    env.clock["t"] = 1100.0
    env.sleeper.fire()
    await _kept(env, g.grant_id)
    with caplog.at_level("WARNING", logger="ds_agents.sandboxd.egress"):
        await env.eg.aclose()
    rec = [r.getMessage() for r in caplog.records if "egress_kept_log_dropped" in r.getMessage()]
    assert len(rec) == 1 and "project=pa" in rec[0] and "lines=1" in rec[0] and "api.example.com" not in rec[0]


async def test_a_failed_file_write_still_disconnects_reloads_and_drops_the_projects_file(env, monkeypatch):
    g1 = await env.eg.grant("pa", _request(("api.example.com",)))
    await env.eg.grant("pa", _request(("other.example.org",)))
    real = env.eg._write

    def no_space(*a):
        raise OSError(28, "no space left")

    monkeypatch.setattr(env.eg, "_write", no_space)
    hups = env.engine.hups()
    with pytest.raises(ApiError):
        await env.eg.revoke(g1.grant_id)
    assert not (env.grants / "p-pa.conf").exists()                    # fails closed: every grant of the project is cut
    assert env.engine.hups() == hups + 1
    monkeypatch.setattr(env.eg, "_write", real)
    await env.eg.revoke(g1.grant_id)                                  # the retry succeeds


async def test_a_failed_file_write_with_the_last_grant_disconnects_first(env, monkeypatch):
    g = await env.eg.grant("pa", _request())

    async def no_space(project):
        raise OSError(28, "no space left")

    monkeypatch.setattr(env.eg, "_sync_project", no_space)
    with pytest.raises(ApiError):
        await env.eg.revoke(g.grant_id)
    assert env.engine.connected == set() and not (env.grants / "p-pa.conf").exists()


async def test_startup_keeps_going_and_raises_after_a_failed_disconnect(env, caplog):
    await env.eg.grant("pa", _request())
    env.engine.disconnect_failures = 1
    with caplog.at_level("ERROR", logger="ds_agents.sandboxd.egress"), pytest.raises(Exception):  # noqa: B017
        await env.eg.startup()
    assert [f.name for f in env.grants.glob("*.conf")] == ["00-base.conf"]
    assert any("egress_revoke_failed" in r.getMessage() for r in caplog.records)


async def test_the_log_is_read_from_its_end_within_a_byte_cap(env, monkeypatch):
    import ds_agents.sandboxd.egress as mod
    monkeypatch.setattr(mod, "_LOG_TAIL_BYTES", 400, raising=False)
    g = await env.eg.grant("pa", _request())
    env.clock["t"] = 1100.0
    with env.log.open("a", encoding="utf-8") as f:
        for i in range(50):
            f.write(f"1002.000|{KERNEL_A}|CONNECT|h{i:02d}.example.org:443|200|{i}\n")
    out = await env.eg.revoke(g.grant_id)
    assert [x["bytes"] for x in out["log"]] == [47, 48, 49]            # the very last lines, whole lines only
    assert 1 <= out["truncated"] <= 8                                  # an uncapped read would count 47


# --- wave 2, second fix wave ---------------------------------------------------------------------------------------------------


async def test_startup_with_a_failed_reload_still_disconnects_every_network_and_raises(env):
    await _grant_two(env)
    fresh = SquidEgress(DockerOps(env.engine.transport), stack=STACK, grants_dir=env.grants, log_path=env.log, sleep=env.sleeper)
    env.engine.kill_failures = 1
    with pytest.raises(DockerError):
        await fresh.startup()
    assert env.engine.connected == set()
    assert [f.name for f in env.grants.glob("*.conf")] == ["00-base.conf"]


async def test_a_grant_after_a_lost_disconnect_answer_connects_egress_again(env):
    g1 = await env.eg.grant("pa", _request())
    env.engine.lose_disconnect_answer = 1
    with pytest.raises(ApiError):
        await env.eg.revoke(g1.grant_id)
    assert env.engine.connected == set()
    await env.eg.grant("pa", _request(("other.example.org",)))
    assert env.engine.connected == {f"{STACK}_sbx_pa"}


async def test_a_stopped_egress_container_does_not_make_delete_fail_forever(env):
    g = await env.eg.grant("pa", _request())
    env.engine.running = False
    out = await env.eg.revoke(g.grant_id)                               # no reload of a container that is not running
    assert out["truncated"] == 0 and env.engine.connected == set()


async def test_a_docker_or_os_error_in_a_grant_is_409_egress_unavailable(env, monkeypatch):
    env.engine.kill_failures = 1
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request())
    assert (e.value.status, e.value.code) == (409, "egress_unavailable")

    def no_space(*a):
        raise OSError(28, "no space left")

    monkeypatch.setattr(env.eg, "_write", no_space)
    with pytest.raises(ApiError) as e:
        await env.eg.grant("pa", _request())
    assert (e.value.status, e.value.code) == (409, "egress_unavailable")
    assert env.engine.connected == set() and not (env.grants / "p-pa.conf").exists()


async def test_aclose_revokes_every_live_grant(env):
    await _grant_two(env)
    await env.eg.aclose()
    assert env.engine.connected == set()
    assert [f.name for f in env.grants.glob("*.conf")] == ["00-base.conf"]


async def test_an_unparsed_log_line_is_counted_in_truncated(env):
    g = await env.eg.grant("pa", _request())
    env.clock["t"] = 1100.0
    env.log.write_text(f"1001.000|{KERNEL_A}|CONNECT|api.example.com:443|200|1\nnot a log line\n", encoding="utf-8")
    out = await env.eg.revoke(g.grant_id)
    assert len(out["log"]) == 1 and out["truncated"] == 1


def test_the_image_seeds_the_base_include_so_squid_can_start_on_an_empty_volume():
    text = (ROOT / "images" / "egress" / "Dockerfile").read_text(encoding="utf-8")
    assert "/etc/squid/grants/00-base.conf" in text and _BASE_TEXT.strip() in text
