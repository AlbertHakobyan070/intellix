"""The OTLP span sink of obs/sink.py (docs/contracts/M8.md R7-9.3 as amended by 21.10 items 2 and 3; M8-3 part 2).

Hermetic: `httpx.MockTransport` is the fake OTLP endpoint and `opentelemetry-proto`'s `ExportTraceServiceRequest` decodes what
it receives. Covers the decode, the ids, parent and times, the resource (exactly section 5.3's keys), every attribute's value
and type, the transport rules (2xx only is success, no redirect followed, no proxy from the environment, an explicit timeout,
no `x-project-name` header) and that the sink's `endpoint` is the URL actually posted to (R7-2)."""
import httpx
import pytest
from google.protobuf.json_format import MessageToDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from ds_agents.obs import sink as sink_module
from ds_agents.obs.export import SpanRecord
from ds_agents.obs.sink import OtlpSink

URL = "http://phoenix:6006/v1/traces"
TRACE = "0123456789abcdef0123456789abcdef"
ROOT = SpanRecord("run", TRACE, "fedcba9876543210", None, 1_000_000_000, 9_000_000_000, "unset",
                  {"dsa.run_id": "run_x", "openinference.span.kind": "CHAIN"})
CHILD = SpanRecord("llm.call", TRACE, "1111222233334444", "fedcba9876543210", 2_500_000_000, 4_000_000_000, "error",
                   {"openinference.span.kind": "LLM", "gen_ai.response.finish_reasons": ("stop",), "dsa.usd": 0.5,
                    "llm.token_count.total": 15, "dsa.data_offloaded": True, "error.type": "llm_error"})


class Endpoint:
    """The fake OTLP endpoint: records every request and answers `status` (with `headers`)."""

    def __init__(self, status: int = 200, headers: dict[str, str] | None = None):
        self.status, self.headers, self.requests = status, headers or {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, headers=self.headers, content=b"")


def make(status: int = 200, headers: dict[str, str] | None = None, url: str = URL) -> tuple[OtlpSink, Endpoint]:
    endpoint = Endpoint(status, headers)
    return OtlpSink(url, transport=httpx.MockTransport(endpoint)), endpoint


def decoded(request: httpx.Request) -> ExportTraceServiceRequest:
    return ExportTraceServiceRequest.FromString(request.content)


def test_a_2xx_is_success_and_the_batch_is_a_decodable_protobuf_request_to_the_endpoint():
    sink, endpoint = make(200)
    assert sink.endpoint == URL
    assert sink.export([ROOT, CHILD]) is True
    [request] = endpoint.requests
    assert request.method == "POST" and str(request.url) == URL
    assert request.headers["content-type"] == "application/x-protobuf"
    assert "x-project-name" not in request.headers                  # it would override the resource's project (21.10 item 2)
    spans = [s for rs in decoded(request).resource_spans for ss in rs.scope_spans for s in ss.spans]
    assert [s.name for s in spans] == ["run", "llm.call"]


def test_the_ids_parent_times_kind_and_status_survive():
    sink, endpoint = make()
    sink.export([ROOT, CHILD])
    root, child = (s for rs in decoded(endpoint.requests[0]).resource_spans for ss in rs.scope_spans for s in ss.spans)
    assert root.trace_id.hex() == child.trace_id.hex() == TRACE
    assert (root.span_id.hex(), child.span_id.hex()) == ("fedcba9876543210", "1111222233334444")
    assert root.parent_span_id == b"" and child.parent_span_id.hex() == "fedcba9876543210"
    assert (root.start_time_unix_nano, root.end_time_unix_nano) == (1_000_000_000, 9_000_000_000)
    assert (child.start_time_unix_nano, child.end_time_unix_nano) == (2_500_000_000, 4_000_000_000)
    assert root.kind == child.kind == 1                                                    # SPAN_KIND_INTERNAL
    assert (root.status.code, child.status.code) == (0, 2)                                 # UNSET, ERROR
    assert child.status.message == ""                                                      # never an error message (5.3)


def test_the_resource_holds_exactly_section_5_3s_keys():
    sink, endpoint = make()
    sink.export([ROOT])
    [rs] = decoded(endpoint.requests[0]).resource_spans
    attrs = {a.key: a.value.string_value for a in rs.resource.attributes}
    from importlib.metadata import version
    assert attrs == {"service.name": "dsa-orchestrator", "service.version": version("ds-agents"),
                     "openinference.project.name": "ds-agents"}


def test_the_resource_reads_no_otel_variable(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "leak=1")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "leak")
    sink, endpoint = make()
    sink.export([ROOT])
    [rs] = decoded(endpoint.requests[0]).resource_spans
    assert {a.key for a in rs.resource.attributes} == {"service.name", "service.version", "openinference.project.name"}
    assert dict(sink_module.RESOURCE.attributes)["service.name"] == "dsa-orchestrator"


def test_every_attribute_survives_the_encoder():
    """The encoder drops an unsupported value silently; `_Attr`'s types are the only way in, so none may be dropped."""
    sink, endpoint = make()
    sink.export([ROOT, CHILD])
    root, child = (s for rs in decoded(endpoint.requests[0]).resource_spans for ss in rs.scope_spans for s in ss.spans)
    assert {a.key: MessageToDict(a.value) for a in root.attributes} == {
        "dsa.run_id": {"stringValue": "run_x"}, "openinference.span.kind": {"stringValue": "CHAIN"}}
    assert {a.key: MessageToDict(a.value) for a in child.attributes} == {          # each value keeps its type (Phoenix's columns)
        "openinference.span.kind": {"stringValue": "LLM"},
        "gen_ai.response.finish_reasons": {"arrayValue": {"values": [{"stringValue": "stop"}]}},
        "dsa.usd": {"doubleValue": 0.5},
        "llm.token_count.total": {"intValue": "15"},                               # proto3 JSON writes an int64 as a string
        "dsa.data_offloaded": {"boolValue": True},
        "error.type": {"stringValue": "llm_error"}}


def test_a_302_returns_false_after_exactly_one_request_to_the_configured_url():
    sink, endpoint = make(302, {"Location": "http://elsewhere.example.invalid/v1/traces"})
    assert sink.export([ROOT]) is False
    assert [str(r.url) for r in endpoint.requests] == [URL]                  # the redirect is never followed


@pytest.mark.parametrize("status", [199, 300, 301, 307, 400, 401, 403, 404, 413, 415, 422, 429, 500, 502, 503])
def test_anything_but_a_2xx_returns_false(status):
    sink, endpoint = make(status, {"Location": "http://elsewhere.example.invalid/"} if 300 <= status < 400 else None)
    assert sink.export([ROOT]) is False and len(endpoint.requests) == 1


@pytest.mark.parametrize("status", [200, 201, 202, 204])
def test_every_2xx_returns_true(status):
    assert make(status)[0].export([ROOT]) is True


def test_a_transport_error_propagates():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    sink = OtlpSink(URL, transport=httpx.MockTransport(refuse))
    with pytest.raises(httpx.ConnectError):
        sink.export([ROOT])


def test_the_client_takes_no_proxy_from_the_environment_follows_no_redirect_and_has_an_explicit_timeout(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.invalid:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example.invalid:3128")
    sink, endpoint = make()
    client = sink._client
    assert client.trust_env is False and client.follow_redirects is False
    assert client.timeout == httpx.Timeout(sink_module.SINK_TIMEOUT_S) and sink_module.SINK_TIMEOUT_S > 0
    assert sink.export([ROOT]) is True and [str(r.url) for r in endpoint.requests] == [URL]


def test_the_production_client_is_built_with_the_same_rules(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.invalid:3128")
    client = OtlpSink(URL)._client                                   # no transport given: the real one, never used here
    assert client.trust_env is False and client.follow_redirects is False
    assert client.timeout == httpx.Timeout(sink_module.SINK_TIMEOUT_S)
    assert not client._mounts                                        # no proxy mount was taken from the environment
    client.close()


def test_the_endpoint_is_exactly_the_url_given():
    for url in (URL, "http://localhost:6006/v1/traces", "https://collector.example.invalid/v1/traces"):
        sink, endpoint = make(url=url)
        assert sink.endpoint == url
        sink.export([ROOT])
        assert str(endpoint.requests[0].url) == url
