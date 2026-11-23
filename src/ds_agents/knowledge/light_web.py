"""Light web: URL identity, the SSRF guard, the native fetch rung, DDGS and arXiv search.
(docs/contracts/M6.md §6; M6-D14, D15, D28, D30).

Contract:
- Only this module opens connections to hosts named by a model or a search result (§1.4 rule 2). Nothing here reads a secret.
- URL identity (§6.1): ``canonical_url`` lower-cases the host, maps IDNA, drops a trailing dot, the default port and the fragment,
  and KEEPS the query, so the same URL with an added query is another identity (§6.6). ``domain``, ``registrable_domain``.
- The guard (§6.2) runs on every hop: the URL is first read the WHATWG way (control characters stripped, a backslash is a slash),
  then refused by scheme, host, port (80 and 443 only), container names, single-label hosts, the stack's own endpoints, and any
  resolved address that is not globally routable (an embedded IPv4 in a mapped, NAT64 or IPv4-compatible IPv6 address is judged as
  that IPv4). The request goes to the checked IP with the original ``Host`` and, for https, the original SNI, so a second DNS
  answer cannot redirect it. Redirects are followed by hand, up to ``WEB_REDIRECTS``, each hop guarded again. Environment
  proxies are never read, connections are closed after each response,
  the body and its decoded form are capped at ``WEB_MAX_BYTES``.
- Extraction runs in a child process (``_extract.extract_text``; M6-D30), never here.
- ``fetch_permitted`` (§6.6) says whether a model-named URL may be fetched: only one a ``web.search`` result of the attempt
  returned and, unless the data policy is ``redacted``, one that appears in a Noetrix result's text or in the request text.
- Search (§6.1): ``ddgs_hits`` and ``arxiv_hits`` are async wrappers; the ported ``_validate_timelimit`` is replaced by the
  ``Literal`` of ``recency`` in ``data_tools.SearchArgs``. A failing provider is listed in ``skipped``, never hidden.
- ``keep_verified`` (§6.4) keeps a digest claim only when its quote is verified against the page text; it never repairs a quote.

Written from the contract's §6.2, §6.3 and its named acceptance cases: the ARGUS source (44f7076) was not at hand, so
byte-for-byte fidelity to ARGUS is not claimed (diff against it when a checkout exists). Not live-verified: the ddgs, arXiv Atom
and trafilatura shapes assumed here.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import itertools
import re
import socket
import zlib
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from ds_agents.knowledge import _extract, evidence
from ds_agents.knowledge._extract import WEB_MAX_CHARS  # noqa: F401  (re-exported: the canonical home is _extract)
from ds_agents.plan.ir import Json
from ds_agents.redact import scrub_text
from ds_agents.tools.builtin import ToolError
from ds_agents.tools.registry import Refusal

WEB_MAX_BYTES = 10_000_000
WEB_FETCH_PER_QUESTION = 3
WEB_TIMEOUT_S = 30
WEB_REDIRECTS = 5
WEB_FETCHES_IN_FLIGHT = 4
WEB_HITS_MAX = 10
PORTS = (80, 443)

_DEFAULT_PORT = {"http": 80, "https": 443}
_REDIRECTS = (301, 302, 303, 307, 308)
_BY_NAME = frozenset({"host.docker.internal", "gateway.docker.internal", "metadata.google.internal"})
_SECOND_LEVEL = frozenset({"co.uk", "ac.uk", "gov.uk", "org.uk", "com.au", "net.au", "org.au", "co.jp", "co.nz", "com.br",
                           "co.in"})
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'()\[\]{}]+")
_OWN_URL_VARS = ("ARGUS_API_URL", "NOETRIX_BASE_URL", "DS_WEBAPP_PUBLIC_URL", "DSA_SANDBOXD_URL")
_ARXIV = "https://export.arxiv.org/api/query"
_ATOM = "{http://www.w3.org/2005/Atom}"
_RECENCY_DAYS = {"d": 1, "w": 7, "m": 30, "y": 365}
_HEADERS = {"Accept-Encoding": "gzip, deflate", "Connection": "close", "User-Agent": "Mozilla/5.0 (compatible; light-fetch/1.0)",
            "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain;q=0.9,*/*;q=0.1"}


class Refused(ToolError):
    """The guard refused the URL (``refused: <reason>``): scheme, host, port, own_endpoint or address."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"refused: {reason}")
        self.reason = reason


class Skipped(ToolError):
    """A source that could not be used (``web_source_skipped: <reason>``): http_<n>, timeout, too_large, no_text, ..."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"web_source_skipped: {reason}")
        self.reason = reason


class GuardConfigError(ToolError):
    """An own-endpoint variable cannot be parsed: the guard fails closed. The message names the variable, never its value."""


class AllSourcesSkipped(Exception):
    """Every fetched page of a sub-question was skipped (§6.4); the route raises it so §2.3 step 6 takes the next route."""

    def __init__(self, urls: list[str]) -> None:
        super().__init__(f"all {len(urls)} web sources were skipped")
        self.urls = urls


# --- URL identity ----------------------------------------------------------------------------------------------------------


def _whatwg(url: str) -> str:
    s = re.sub(r"[\t\n\r]", "", url.strip("".join(map(chr, range(0x21)))))
    scheme = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", s)
    if scheme is None or scheme.group(1).lower() not in ("http", "https"):
        raise ValueError("scheme")
    return s.replace("\\", "/")


def _parse(url: str) -> tuple[httpx.URL, str]:
    """(the parsed URL, its ASCII lower-case host without a trailing dot); ValueError when scheme or host is unusable."""
    try:
        parsed = httpx.URL(_whatwg(url))
    except httpx.InvalidURL as error:
        raise ValueError("host") from error
    host = parsed.raw_host.decode("ascii").lower().rstrip(".")
    if not host:
        raise ValueError("host")
    return parsed, host


def canonical_url(url: str) -> str:
    parsed, host = _parse(url)
    host = f"[{host}]" if ":" in host else host
    port = f":{parsed.port}" if parsed.port and parsed.port != _DEFAULT_PORT[parsed.scheme] else ""
    return f"{parsed.scheme}://{host}{port}{parsed.raw_path.decode('ascii')}"


def domain(url: str) -> str:
    host = _parse(url)[1]
    return host.removeprefix("www.")


def registrable_domain(url: str) -> str:
    # ponytail: no public-suffix list; swap in a PSL when web_authority misclassifies a domain
    host = domain(url)
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:
        pass
    labels = host.split(".")
    keep = 3 if ".".join(labels[-2:]) in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


# --- the guard -------------------------------------------------------------------------------------------------------------

Resolver = Callable[[str, int], Awaitable[list[str]]]


async def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise Skipped("resolve") from None
    return [info[4][0] for info in infos]


def _endpoint(value: str, what: str) -> tuple[str, int]:
    try:
        parsed = httpx.URL(value)
        host = parsed.raw_host.decode("ascii").lower().rstrip(".")
        port = parsed.port or {"http": 80, "https": 443}[parsed.scheme]
    except (httpx.InvalidURL, KeyError, UnicodeError):
        raise GuardConfigError(f"{what} is not a usable URL") from None
    if re.fullmatch(r"[a-z0-9._:-]+", host) is None:
        raise GuardConfigError(f"{what} is not a usable URL")
    return host, port


def provider_url(provider: Any, env: Mapping[str, str]) -> str:
    """A provider's effective base URL: its ``base_url_env`` value when set, else ``base_url`` (so the guard fails closed)."""
    return (env.get(provider.base_url_env) if provider.base_url_env else None) or provider.base_url


def own_endpoints(env: Mapping[str, str], provider_urls: Iterable[str]) -> frozenset[tuple[str, int]]:
    """(host, port) of every endpoint the stack itself serves or calls: a model-named URL pointing at one is refused."""
    own: set[tuple[str, int]] = set()
    for name in _OWN_URL_VARS:
        if env.get(name):
            own.add(_endpoint(env[name], name))
    for url in provider_urls:
        own.add(_endpoint(url, "a provider base_url"))
    if env.get("DSA_DB_URL"):
        from psycopg.conninfo import conninfo_to_dict
        try:
            info = conninfo_to_dict(env["DSA_DB_URL"])
            for host in (info.get("host") or "").split(","):
                if host:
                    own.add((host.lower().rstrip("."), int(str(info.get("port") or "5432").split(",")[0])))
        except Exception:
            raise GuardConfigError("DSA_DB_URL is not a usable connection string") from None
    return frozenset(own)


def _embedded_v4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The IPv4 an IPv6 address carries (mapped, NAT64 64:ff9b::/96, IPv4-compatible), else the address itself."""
    if ip.version == 4:
        return ip
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    n = int(ip)
    if n >> 32 == 0x0064FF9B << 64 or (n >> 32 == 0 and n > 1):
        return ipaddress.IPv4Address(n & 0xFFFFFFFF)
    return ip


@dataclass(frozen=True)
class Target:
    url: httpx.URL
    host: str
    port: int
    ip: str

    @property
    def netloc(self) -> str:
        """The ``Host`` header value: the host, with the port only when it is not the scheme's default."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == _DEFAULT_PORT[self.url.scheme] else f"{host}:{self.port}"


async def guard(url: str, *, own: frozenset[tuple[str, int]], resolve: Resolver) -> Target:
    try:
        parsed, host = _parse(url)
    except ValueError as error:
        raise Refused("scheme" if str(error) == "scheme" else "host") from None
    port = parsed.port or _DEFAULT_PORT[parsed.scheme]
    if port not in PORTS:
        raise Refused("port")
    try:
        ipaddress.ip_address(host.split("%")[0])
        literal = True
    except ValueError:
        literal = False
    if host in _BY_NAME or (not literal and "." not in host) or (host, port) in own:
        raise Refused("own_endpoint")
    addresses = [host] if literal else await resolve(host, port)
    if not addresses:
        raise Skipped("resolve")
    for address in addresses:
        if not _embedded_v4(ipaddress.ip_address(address.split("%")[0])).is_global:
            raise Refused("address")
    return Target(parsed, host, port, addresses[0].split("%")[0])


# --- fetch -----------------------------------------------------------------------------------------------------------------


def _client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=WEB_TIMEOUT_S,
                             limits=httpx.Limits(max_keepalive_connections=0))


def _inflate(raw: bytes, encoding: str) -> bytes:
    cap = WEB_MAX_BYTES
    for wbits in (16 + zlib.MAX_WBITS,) if encoding in ("gzip", "x-gzip") else (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        inflater = zlib.decompressobj(wbits)
        try:
            out = inflater.decompress(raw, cap)
        except zlib.error:
            continue
        if inflater.unconsumed_tail or (len(out) >= cap and not inflater.eof):
            raise Skipped("too_large")
        return out
    raise Skipped("encoding")


def _page(ctype: str, body: bytes) -> str:
    head = body[:1024].lstrip().lower()
    if ctype == "application/pdf" or body.startswith(b"%PDF-"):
        return "pdf"
    sniffed = not ctype and (head.startswith(b"<!doctype html") or b"<html" in head)
    if ctype in ("text/html", "application/xhtml+xml") or sniffed:
        return "html"
    if ctype == "text/plain":
        return "text"
    raise Skipped("content_type")


def _retrieved_at(date: str | None) -> str:
    if date:
        try:
            when = parsedate_to_datetime(date)
            return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()
        except (TypeError, ValueError):
            pass
    return datetime.now(UTC).isoformat()


async def fetch(url: str, *, own: frozenset[tuple[str, int]], resolve: Resolver = _resolve,
                transport: httpx.AsyncBaseTransport | None = None) -> dict:
    current = url
    try:
        async with asyncio.timeout(WEB_TIMEOUT_S), _client(transport) as client:      # one deadline for every hop, not per phase
            for hop in range(WEB_REDIRECTS + 1):
                target = await guard(current, own=own, resolve=resolve)
                extensions = {"sni_hostname": target.host} if target.url.scheme == "https" else {}
                headers = {**_HEADERS, "Host": target.netloc}
                nxt = None
                try:
                    async with client.stream("GET", target.url.copy_with(host=target.ip, userinfo=b""), headers=headers,
                                             extensions=extensions) as response:
                        status = response.status_code
                        if status in _REDIRECTS and response.headers.get("location"):
                            nxt = str(target.url.join(response.headers["location"]))
                        else:
                            if not 200 <= status < 300:
                                raise Skipped(f"http_{status}")
                            encoding = response.headers.get("content-encoding", "").strip().lower()
                            if encoding not in ("", "identity", "gzip", "x-gzip", "deflate"):
                                raise Skipped("encoding")
                            raw = bytearray()
                            async for chunk in response.aiter_raw():
                                raw += chunk
                                if len(raw) > WEB_MAX_BYTES:
                                    raise Skipped("too_large")
                            ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
                            date = response.headers.get("date")
                except httpx.TimeoutException:
                    raise Skipped("timeout") from None
                except httpx.HTTPError:
                    raise Skipped("connect") from None
                if nxt is None:
                    break
                if hop == WEB_REDIRECTS:
                    raise Skipped("redirects")
                current = nxt
    except TimeoutError:
        raise Skipped("timeout") from None
    body = _inflate(bytes(raw), encoding) if encoding in ("gzip", "x-gzip", "deflate") else bytes(raw)
    extracted = await _extract.extract_text(body, _page(ctype, body))      # through the module so a test can patch it
    if not extracted.text.strip():
        raise Skipped("no_text")
    return {"tool": "web.fetch", "url": url, "final_url": str(target.url), "canonical_url": canonical_url(current),
            "title": extracted.title[:evidence.TITLE_MAX] if extracted.title else None, "published": extracted.published,
            "text": extracted.text, "chars": len(extracted.text), "fetcher": "native", "retrieved_at": _retrieved_at(date),
            "content_sha256": hashlib.sha256(extracted.text.encode("utf-8")).hexdigest()}


def fetch_permitted(url: str, *, results: Mapping[int, Json], request_text: str, data_policy: str) -> Refusal | None:
    """§6.6: None when the URL may be fetched. An ``argus.research`` URL is not accepted until M6-5 names its field (fails
    closed)."""
    def refuse(why: str) -> Refusal:
        return Refusal("url_not_from_results", f"tool web.fetch: {why}")
    try:
        target = canonical_url(url)
    except ValueError:
        return refuse("the url is not a valid http(s) url")
    allowed: set[str] = set()
    texts: list[str] = [] if data_policy == "redacted" else [request_text]
    for body in results.values():
        data = body.get("data") if isinstance(body, dict) else None
        tool = data.get("tool") if isinstance(data, dict) else None
        if tool == "web.search":
            for hit in data.get("hits") or ():
                try:
                    allowed.add(canonical_url(hit["url"]))
                except (ValueError, KeyError, TypeError):
                    pass
        elif isinstance(tool, str) and tool.startswith("noetrix.") and data_policy != "redacted":
            texts.append(body.get("text") or "")
    for text in texts:
        for match in _URL_IN_TEXT.findall(text):
            try:
                allowed.add(canonical_url(match.rstrip(".,;:!?")))
            except ValueError:
                pass
    if target in allowed:
        return None
    return refuse("the url came from no web.search result of this attempt (under cloud_ok also a Noetrix result or the request)")


# --- search ----------------------------------------------------------------------------------------------------------------


def _hit(url: Any, title: Any, snippet: Any, provider: str, published: str | None) -> dict | None:
    if not isinstance(url, str) or re.fullmatch(evidence.HTTP_URL, url) is None:
        return None
    try:
        canonical = canonical_url(url)
    except ValueError:
        return None
    return {"url": url, "canonical_url": canonical, "title": " ".join(str(title or "").split())[:evidence.TITLE_MAX],
            "snippet": snippet or "", "provider": provider, "published": published}


async def ddgs_hits(q: str, *, recency: str | None, max_results: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        raise ToolError("web_search_unavailable: ddgs is not installed") from None
    def query() -> Any:
        return DDGS().text(q, max_results=max_results, timelimit=recency)
    rows = await asyncio.wait_for(asyncio.to_thread(query), WEB_TIMEOUT_S)
    hits = (_hit(r.get("href"), r.get("title"), r.get("body"), "ddgs", None) for r in rows or ())
    return [h for h in hits if h is not None]


async def arxiv_hits(q: str, *, recency: str | None, max_results: int,
                     transport: httpx.AsyncBaseTransport | None = None) -> tuple[list[dict], str | None]:
    params: dict[str, Any] = {"search_query": f"all:{q}", "start": 0, "max_results": max_results}
    if recency:
        params |= {"sortBy": "submittedDate", "sortOrder": "descending"}
    body = bytearray()
    try:
        async with (asyncio.timeout(WEB_TIMEOUT_S), _client(transport) as client,
                    client.stream("GET", _ARXIV, params=params) as response):
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > WEB_MAX_BYTES:
                    raise Skipped("too_large")
            date = response.headers.get("date")
    except TimeoutError:
        raise Skipped("timeout") from None
    now = datetime.fromisoformat(_retrieved_at(date))
    cutoff = now - timedelta(days=_RECENCY_DAYS[recency]) if recency else None
    hits = []
    for e in ElementTree.fromstring(bytes(body)).findall(f"{_ATOM}entry"):
        published = (e.findtext(f"{_ATOM}published") or "").strip() or None
        if cutoff is not None:
            try:
                if datetime.fromisoformat(published or "") < cutoff:
                    continue
            except ValueError:
                continue                                   # no readable date under a recency filter: dropped, not guessed
        links = [lk.get("href") for lk in e.findall(f"{_ATOM}link") if lk.get("rel") == "alternate"]
        url = (links[0] if links else None) or (e.findtext(f"{_ATOM}id") or "").strip()
        summary = " ".join((e.findtext(f"{_ATOM}summary") or "").split())
        hit = _hit(url, e.findtext(f"{_ATOM}title"), summary, "arxiv", published)
        if hit is not None:
            hits.append(hit)
    return hits, date


async def search(q: str, *, recency: str | None, max_results: int, providers: tuple[str, ...],
                 transport: httpx.AsyncBaseTransport | None = None) -> tuple[dict, int]:
    """(``{tool, retrieved_at, hits, skipped}``, providers queried). Each provider is queried once; hits are interleaved,
    deduplicated by canonical URL and cut to ``max_results``."""
    limit = min(max_results, WEB_HITS_MAX)
    lists: list[list[dict]] = []
    skipped: list[dict] = []
    for provider in providers:
        try:
            if provider == "ddgs":
                lists.append(await ddgs_hits(q, recency=recency, max_results=limit))
            else:
                lists.append((await arxiv_hits(q, recency=recency, max_results=limit, transport=transport))[0])
        except Exception as error:
            skipped.append({"provider": provider, "error": scrub_text(f"{type(error).__name__}: {error}")[:200]})
    hits: list[dict] = []
    seen: set[str] = set()
    for group in itertools.zip_longest(*lists):
        for hit in group:
            if hit is not None and hit["canonical_url"] not in seen:
                seen.add(hit["canonical_url"])
                hits.append(hit)
    data = {"tool": "web.search", "retrieved_at": datetime.now(UTC).isoformat(), "hits": hits[:limit], "skipped": skipped}
    return data, len(providers)


# --- section 6.4 -----------------------------------------------------------------------------------------------------------


def keep_verified(pages: Mapping[str, tuple[str | None, Json | None]]) -> dict[str, list[dict]]:
    """Canonical URL -> (page text or None, digest reply or None). Keeps each ``{text, quote}`` whose quote is verified against
    the page; a failed page or one with no kept claim is a skipped source. Raises ``AllSourcesSkipped`` when none remain."""
    kept: dict[str, list[dict]] = {}
    for url, (text, reply) in pages.items():
        if text is None or not isinstance(reply, dict):
            continue
        index = evidence.QuoteIndex(text)
        claims = [{"text": c["text"], "quote": c["quote"]} for c in reply.get("claims") or ()
                  if evidence.quote_verified(c["quote"], index) is True]
        if claims:
            kept[url] = claims
    if not kept:
        raise AllSourcesSkipped(sorted(pages))
    return kept
