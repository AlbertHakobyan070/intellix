"""The OTLP/HTTP span sink (docs/contracts/M8.md R7-9.3 as amended by 21.10 items 2 and 3; M8-3 part 2; M8-D26).

Contract:
- `OtlpSink(url).endpoint` is exactly `url`, the URL every batch is posted to, so `export_once`'s local-host rule (M8-D26) is
  checked against the URL actually used (R7-2).
- `export(spans)` turns each `SpanRecord` into the SDK's `ReadableSpan` (hex ids to ints, the parent, kind INTERNAL, status
  ERROR or UNSET with no description, the database times, the record's attributes and `RESOURCE`), encodes the batch with
  `encode_spans(...).SerializeToString()` and POSTs it with `httpx`: `Content-Type: application/x-protobuf`, no
  `x-project-name` header, `trust_env=False` (no proxy, CA bundle or netrc from the environment), `follow_redirects=False` and
  the explicit `SINK_TIMEOUT_S`. It returns True only on a 2xx; any other status returns False (the cursor stays). A transport
  error raises (`export_once` counts it). No OTLP exporter package is used: it counts a 3xx as success (21.10 item 1).
- `RESOURCE` is one explicit `Resource` holding exactly section 5.3's keys: `service.name`, `service.version` (the package
  version) and `openinference.project.name` = `ds-agents`. Never `Resource.create` or `None`, which would add a random
  `service.instance.id` and read `OTEL_*` variables. The project is set nowhere else.
- `export` is synchronous and blocks for up to the timeout; `export_once` calls it through `asyncio.to_thread`."""
from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import version
from typing import TYPE_CHECKING

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode

if TYPE_CHECKING:
    from ds_agents.obs.export import SpanRecord

SINK_TIMEOUT_S = 10.0
RESOURCE = Resource({"service.name": "dsa-orchestrator", "service.version": version("ds-agents"),
                     "openinference.project.name": "ds-agents"})


def to_span(record: SpanRecord) -> ReadableSpan:
    trace = int(record.trace_id, 16)
    return ReadableSpan(
        name=record.name,
        context=SpanContext(trace, int(record.span_id, 16), is_remote=False),
        parent=SpanContext(trace, int(record.parent_id, 16), is_remote=False) if record.parent_id else None,
        resource=RESOURCE,
        attributes=record.attributes,
        kind=SpanKind.INTERNAL,
        status=Status(StatusCode.ERROR if record.status == "error" else StatusCode.UNSET),
        start_time=record.start_ns,
        end_time=record.end_ns,
    )


class OtlpSink:
    def __init__(self, url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self.endpoint = url
        self._client = httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=SINK_TIMEOUT_S)

    def export(self, spans: Sequence[SpanRecord]) -> bool:
        body = encode_spans([to_span(s) for s in spans]).SerializeToString()
        response = self._client.post(self.endpoint, content=body, headers={"Content-Type": "application/x-protobuf"})
        return response.is_success
