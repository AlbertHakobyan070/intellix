"""The models and display rules several M2a packages share (docs/contracts/M2a.md §11, transcribed at W0).

Contract:
- Every model is a `Frozen` (frozen, `extra="forbid"`, NFC); each has a JSON Schema in `contracts/schemas/<name>.v1.json`
  (written by `tests/test_payloads.py`, ADR-0007).
- The helpers are pure: `tg_len`/`tg_cut` count Telegram's UTF-16 code units (an emoji is 2), `cut_chars` counts code points,
  `fmt_duration` and `fmt_usd` round half up, `short_ref` is the form of a run id the bot shows and accepts back (§4.3).
- Telegram texts are plain text (M2a-D2): nothing here escapes or marks anything up.
- Fields added after a model's first release (`StartRun.files`, `Ingest.tier`; M5b §5, §12; `StartRun` and `RunRequest`'s
  `cookbook` and `params`, the owner's pin, M7 §32.6) are left out of a dump at their
  default. A payload written before them then validates and hashes as before (M5b.md:140-141); api/routes/core.py's
  idempotency replay compares those digests.
"""
from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ds_agents.plan.ir import CookbookIdStr, Frozen, GateIdStr, Json, NameStr, ProjectIdStr, RunIdStr, Sha256Str, Tier

__all__ = [
    "RUN_GLYPH", "RUN_LABEL", "STALE_AFTER_S", "TG_LIMIT", "AnswerCommand", "Button", "Cancel", "CommandPayload", "CommandResult",
    "Continue", "DROP_MEDIA_TYPES", "DROP_PATH", "GateDecisionCommand", "HeartbeatDetail", "Ingest", "ProbeResult",
    "RunCreatedData", "RunFile", "RunRequest", "RunStatusData", "SendArtifact", "SetProject", "SetSetting", "StartRun",
    "TgDocument", "TgEdit", "TgRef", "TgSend", "TgTarget", "Tier", "Track", "UPLOAD_PATH", "cut_chars", "fmt_duration",
    "fmt_usd", "short_ref", "tg_cut", "tg_len"]

TG_LIMIT = 4096
STALE_AFTER_S = 45                                      # §10.2
MAX_UPLOAD = 20 * 1024 * 1024                           # §9.6 MAX_DOWNLOAD

_CUT_MARK = "\n…(cut)"
CALLBACK_DATA = re.compile(r"[a-z]{1,8}:[a-z_]{1,16}:[A-Za-z0-9_-]{1,40}")        # §9.5 grammar
ACTOR = r"^(?:telegram:[0-9]+|console:[0-9]+|cli|system)$"
INBOX_PATH = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]+_[^/\\]+$"
# "drop/" + 1..9 components; none empty, none starting with "." (so no ".", "..", or hidden name), no "/" or "\" inside, no C0
# control (M4b §2, Revision 8)
DROP_PATH = r"^drop(?:/[^/\\.\x00-\x1f][^/\\\x00-\x1f]*){1,9}$"
# "uploads/" + the upload's id + the stored name, one component of 1..255 characters: safe_name's (M7 §7.2, §12.2)
UPLOAD_PATH = r"^uploads/up_[0-9A-HJKMNP-TV-Z]{26}/[^/\\.\x00-\x1f][^/\\\x00-\x1f]{0,254}$"
DROP_MEDIA_TYPES = {".csv": "text/csv", ".tsv": "text/tab-separated-values",
                    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ".parquet": "application/vnd.apache.parquet", ".json": "application/json", ".txt": "text/plain",
                    ".pdf": "application/pdf"}          # by the lower-cased suffix; any other suffix: "application/octet-stream"


def tg_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _head(text: str, units: int) -> str:
    # at most `units` UTF-16 code units; a surrogate pair cut in half is dropped, never left lone
    return text.encode("utf-16-le")[: 2 * units].decode("utf-16-le", errors="ignore")


def tg_cut(text: str, limit: int = TG_LIMIT) -> str:
    if limit <= 0:
        return ""
    if tg_len(text) <= limit:
        return text
    room = limit - tg_len(_CUT_MARK)
    return _head(text, room) + _CUT_MARK if room > 0 else _head(text, limit)


def cut_chars(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


RUN_GLYPH: dict[str, str] = {
    "created": "⏳", "planning": "🧠", "awaiting_gate": "📋", "running": "🔄", "draining": "⏹", "paused": "⏸",
    "paused_quota": "⏸", "completed": "✅", "failed": "❌", "cancelled": "🚫"}
RUN_LABEL: dict[str, str] = {
    "created": "queued", "planning": "planning", "awaiting_gate": "waiting for your approval", "running": "running",
    "draining": "cancelling", "paused": "paused", "paused_quota": "paused: out of quota", "completed": "done",
    "failed": "failed", "cancelled": "cancelled"}


def short_ref(run_id: str) -> str:
    return "…" + run_id[-6:]


def fmt_duration(s: float) -> str:
    n = math.floor(s + 0.5)
    if n < 60:
        return f"{n} s"
    m = (n + 30) // 60
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


def fmt_usd(usd: Decimal | None) -> str | None:
    if usd is None or usd == 0:
        return None
    if 0 < usd < Decimal("0.005"):
        return "<$0.01"
    return "$" + str(usd.quantize(Decimal("0.01"), ROUND_HALF_UP))


# --- Telegram ---------------------------------------------------------------------------------------------------------------


class TgRef(Frozen):                       # tg_ref.v1.json
    chat_id: int
    message_id: int


class Button(Frozen):                      # button.v1.json: exactly one target
    text: str = Field(min_length=1, max_length=64)
    callback_data: str | None = None
    url: str | None = None                 # https:// only
    web_app_url: str | None = None         # https:// only

    @model_validator(mode="after")
    def _one_target(self) -> Button:
        targets = [t for t in (self.callback_data, self.url, self.web_app_url) if t is not None]
        if len(targets) != 1:
            raise ValueError("a button has exactly one of callback_data, url and web_app_url")
        if self.callback_data is not None and not CALLBACK_DATA.fullmatch(self.callback_data):
            raise ValueError("callback_data does not match <ns>:<action>:<arg>")
        if self.callback_data is not None and len(self.callback_data) > 64:
            raise ValueError("callback_data is longer than 64 bytes")
        for link in (self.url, self.web_app_url):
            if link is not None and not (link.startswith("https://") and len(link) > len("https://")):
                raise ValueError("a button link must be an https:// URL")
        return self


_KIND_ID = {"result": "run_id", "problem": "run_id", "gate": "gate_id", "question": "batch_id"}


class Track(Frozen):                       # track.v1.json: what core.tg_messages records for a sent message
    kind: Literal["gate", "question", "result", "problem", "notice"]       # never "progress": the follower's alone
    run_id: RunIdStr | None = None
    gate_id: GateIdStr | None = None
    batch_id: str | None = None
    step_id: str | None = None
    revision: int | None = None

    @model_validator(mode="after")
    def _needs_its_id(self) -> Track:
        needed = _KIND_ID.get(self.kind)
        if needed is not None and getattr(self, needed) is None:
            raise ValueError(f"a {self.kind} track needs {needed}")
        return self


def _rows(buttons: tuple[tuple[Button, ...], ...]) -> tuple[tuple[Button, ...], ...]:
    if len(buttons) > 8 or any(len(row) > 4 for row in buttons):
        raise ValueError("at most 8 rows of at most 4 buttons")
    return buttons


def _fits(text: str) -> str:
    if not 1 <= tg_len(text) <= TG_LIMIT:
        raise ValueError(f"text must be 1..{TG_LIMIT} UTF-16 units")
    return text


class TgSend(Frozen):                      # outbox_tg_send.v1.json (outbox kind tg.send)
    chat_id: int
    text: str
    buttons: tuple[tuple[Button, ...], ...] = ()
    track: Track | None = None
    reply_to_message_id: int | None = None

    @model_validator(mode="after")
    def _bounded(self) -> TgSend:
        _fits(self.text)
        _rows(self.buttons)
        return self


class TgTarget(Frozen):                    # tg_target.v1.json: (chat_id and message_id) xor (kind and its id)
    chat_id: int | None = None
    message_id: int | None = None
    kind: Literal["gate", "question", "result", "problem", "notice"] | None = None
    run_id: RunIdStr | None = None
    gate_id: GateIdStr | None = None
    batch_id: str | None = None

    @model_validator(mode="after")
    def _one_form(self) -> TgTarget:
        by_message = self.chat_id is not None and self.message_id is not None
        by_kind = self.kind is not None
        if by_message == by_kind:
            raise ValueError("a target is (chat_id and message_id) or a kind with its id, not both and not neither")
        if by_kind and (self.chat_id is not None or self.message_id is not None):
            raise ValueError("a target by kind names no chat_id or message_id")
        if not by_message and (self.chat_id is not None or self.message_id is not None):
            raise ValueError("chat_id and message_id come together")
        needed = _KIND_ID.get(self.kind) if by_kind else None
        if needed is not None and getattr(self, needed) is None:
            raise ValueError(f"a {self.kind} target needs {needed}")
        return self


class TgDocument(Frozen):                  # outbox_tg_document.v1.json (outbox kind tg.document; M4b §2)
    chat_id: int
    published_path: str                    # relative to the workspace, "/"-separated
    caption: str = Field(max_length=1024)
    file_name: str
    media_type: str
    as_photo: bool = False
    track: Track | None = None
    reply_to_message_id: int | None = None

    @model_validator(mode="after")
    def _check(self) -> TgDocument:
        # Telegram counts the caption in UTF-16 units; the gateway opens published_path under the workspace
        if tg_len(self.caption) > 1024:
            raise ValueError("a document caption is at most 1024 UTF-16 units")
        parts = self.published_path.split("/")
        if "\\" in self.published_path or "\x00" in self.published_path or any(s in ("", ".", "..") for s in parts):
            raise ValueError("published_path is a relative '/'-separated path without '.' or '..' segments")
        return self


class TgEdit(Frozen):                     # outbox_tg_edit.v1.json (outbox kind tg.edit)
    target: TgTarget
    text: str
    buttons: tuple[tuple[Button, ...], ...] = ()

    @model_validator(mode="after")
    def _bounded(self) -> TgEdit:
        _fits(self.text)
        _rows(self.buttons)
        return self


# --- commands (§4) ----------------------------------------------------------------------------------------------------------


class CommandPayload(Frozen):
    reply_to: TgRef | None = None


class StartRun(CommandPayload):            # command_start_run.v1.json
    text: str                              # 1..4096 characters after strip
    tier: Tier | None = None               # forced by the owner (/ask = T0); None = intake decides
    project_id: ProjectIdStr | None = None
    attachments: tuple[str, ...] = ()      # art:// references (none from the M2a gateway)
    # M5b §12 (Revision 5): ingested files by identity URI
    files: tuple[RunFile, ...] = Field(default=(), exclude_if=lambda v: not v)
    # M7 §32.6: a pinned cookbook skips intake's classification; its params by the cookbook's own names
    cookbook: CookbookIdStr | None = Field(default=None, exclude_if=lambda v: v is None)
    params: dict[NameStr, Json] = Field(default={}, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def _non_blank(self) -> StartRun:
        if not 1 <= len(self.text.strip()) <= 4096:
            raise ValueError("text must be 1..4096 characters after strip")
        return self


class Cancel(CommandPayload):              # command_cancel.v1.json
    run_ref: str | None = None
    mode: Literal["drain", "now"] = "drain"


class Continue(CommandPayload):            # command_continue.v1.json
    run_ref: str | None = None


class GateDecisionCommand(CommandPayload):  # command_gate_decision.v1.json (M3b §3)
    gate_id: GateIdStr
    action: Literal["approve", "edit", "reject", "choose"]
    payload_sha256: Sha256Str
    changes: dict[str, Json] | None = None      # edit only
    feedback: Annotated[str, Field(max_length=500)] | None = None
    option: str | None = None                   # choose only


class AnswerCommand(CommandPayload):       # command_answer.v1.json (M3b §3)
    batch_id: str
    question_id: str | None = None              # None with use_defaults, or with values spanning the batch
    option: str | None = None
    values: dict[str, Json] | None = None       # a reply's name=value lines: the batch's question fields
    use_defaults: bool = False                  # exactly one of option, values, use_defaults


class Ingest(CommandPayload):              # command_ingest.v1.json (regenerated, M4b Revision 8; M7 §7.2)
    inbox_path: str = Field(max_length=1024, pattern=f"(?:{INBOX_PATH})|(?:{DROP_PATH})|(?:{UPLOAD_PATH})")
    file_name: str                         # "drop": the last component of inbox_path; "upload": the owner's name
    size_bytes: int = Field(ge=0)          # "telegram": <= MAX_UPLOAD (validator); "drop": the gateway's cap (M4b §8.1)
    sha256: Sha256Str
    media_type: str                        # "drop", "upload": DROP_MEDIA_TYPES
    source: Literal["telegram", "drop", "upload"] = "telegram"
    project_id: ProjectIdStr | None = None  # set for "upload"; None for "telegram" and "drop" (projects.default; M7 §7.2)
    tg_file_unique_id: str | None = None   # required for "telegram", None for "drop" and "upload"
    drop_mtime_ns: int | None = Field(default=None, ge=0)   # required for "drop", None for "telegram": the st_mtime_ns hashed at
    caption: str = Field(default="", max_length=1024)       # "drop": the request, 1..1024 characters after strip
    # M5b §5: "T2" from a "/plan " caption
    tier: Tier | None = Field(default=None, exclude_if=lambda v: v is None)
    # M7 section 32 (the lead, 2026-11-26): a file attached in the New-run form, its request to follow in the run New starts:
    # stored only, no data card run. Left out of the dump when false (as `tier`), so every existing payload stays byte-equal
    staged: bool = Field(default=False, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def _of_its_source(self) -> Ingest:
        if self.staged and self.source != "upload":
            raise ValueError(f"a {self.source} ingest is never staged: only an upload is")
        if self.staged and self.caption:
            raise ValueError("a staged upload has no caption: its request follows in the run")
        if self.source == "upload":        # M7 §7.2: the caption is 0..1024 characters, telegram's rule (R4-4)
            if re.fullmatch(UPLOAD_PATH, self.inbox_path) is None:
                raise ValueError("an upload ingest's inbox_path is uploads/<upload id>/<name>")
            if self.project_id is None:
                raise ValueError("an upload ingest needs project_id")
            if self.tg_file_unique_id is not None:
                raise ValueError("an upload ingest has no tg_file_unique_id")
            if self.drop_mtime_ns is not None:
                raise ValueError("an upload ingest has no drop_mtime_ns")
            return self
        if self.project_id is not None:
            raise ValueError(f"a {self.source} ingest has no project_id")
        if self.source == "telegram":
            if re.fullmatch(INBOX_PATH, self.inbox_path) is None:
                raise ValueError("a telegram ingest's inbox_path is <date>/<message>_<name>")
            if self.size_bytes > MAX_UPLOAD:
                raise ValueError(f"a telegram ingest is at most {MAX_UPLOAD} bytes")
            if self.tg_file_unique_id is None:
                raise ValueError("a telegram ingest needs tg_file_unique_id")
            if self.drop_mtime_ns is not None:
                raise ValueError("a telegram ingest has no drop_mtime_ns")
        else:
            if re.fullmatch(DROP_PATH, self.inbox_path) is None:
                raise ValueError("a drop ingest's inbox_path is drop/<path>")
            if self.tg_file_unique_id is not None:
                raise ValueError("a drop ingest has no tg_file_unique_id")
            if self.drop_mtime_ns is None:
                raise ValueError("a drop ingest needs drop_mtime_ns")
            if not 1 <= len(self.caption.strip()) <= 1024:
                raise ValueError("a drop ingest's caption (the request) must be 1..1024 characters after strip")
        return self


class SetSetting(CommandPayload):          # command_set_setting.v1.json (M7 §12.2)
    key: str
    value: Json
    expect: Json                           # required, may be null: the stored value the api compared against (§3.5; S3-2)


class SetProject(CommandPayload):          # command_set_project.v1.json (M7 §12.2)
    project_id: ProjectIdStr
    expect: Literal["cloud_ok", "redacted", "local_only"] | None   # required: the stored data_policy, null if no project
    title: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    goal: Annotated[str, Field(max_length=2000)] | None = None
    data_policy: Literal["cloud_ok", "redacted", "local_only"] | None = None


class SendArtifact(CommandPayload):        # command_send_artifact.v1.json (M7 §12.2)
    ref: str = Field(pattern=r"^art://[a-z0-9][a-z0-9-]{1,39}/run_[0-9A-HJKMNP-TV-Z]{26}/[^/]+/[a-z][a-z0-9_]*$")


class CommandResult(Frozen):               # command_result.v1.json (core.commands.result)
    ok: bool
    code: Literal["applied", "already", "not_found", "ambiguous", "invalid_state", "invalid_payload", "internal_error",
                  "conflict"]                      # conflict: M3b-D20
    message: str = Field(max_length=500)
    run_id: RunIdStr | None = None
    candidates: tuple[RunIdStr, ...] = Field(default=(), max_length=5)


class RunFile(Frozen):                     # run_file.v1.json (M4b §2): an ingested file, by identity URI
    ref: str = Field(pattern=r"^art://[a-z0-9][a-z0-9-]{1,39}/sha256/[0-9a-f]{64}$")
    file_name: str = Field(max_length=255)
    media_type: str = Field(max_length=127)
    size_bytes: int = Field(ge=0)


class RunRequest(Frozen):                  # run_request.v1.json (core.runs.request)
    text: str
    attachments: tuple[str, ...] = ()
    files: tuple[RunFile, ...] = ()        # M4b §2: absent from a request written before M4b
    tier_forced: Tier | None = None
    reply_to: TgRef | None = None
    actor: str = Field(pattern=ACTOR)
    command_id: int | None = None
    cookbook: CookbookIdStr | None = Field(default=None, exclude_if=lambda v: v is None)    # M7 §32.6: StartRun's pin
    params: dict[NameStr, Json] = Field(default={}, exclude_if=lambda v: not v)


class RunCreatedData(Frozen):              # event_run_created.v1.json (event run.created)
    tier: Tier
    origin: Literal["telegram", "console", "cli", "bench", "fork"]
    project_id: ProjectIdStr
    title: str
    actor: str


class RunStatusData(Frozen):               # event_run_status.v1.json: run.started, .draining, .paused, .paused_quota, ...
    status: str
    reason: Annotated[str, Field(max_length=500)] | None = None
    resumable: bool | None = None
    mode: Literal["drain", "now"] | None = None
    fork_of: dict[str, Json] | None = None


# --- health (§10) -----------------------------------------------------------------------------------------------------------


class ProbeResult(Frozen):                 # probe_result.v1.json
    ok: bool
    ms: int | None = None
    detail: str = Field(default="", max_length=200)                        # scrubbed by the probe
    at: str                                # ISO-8601 UTC


class HeartbeatDetail(Frozen):             # heartbeat_detail.v1.json (core.heartbeats.detail)
    version: str                           # importlib.metadata.version("ds-agents")
    pid: int
    started_at: str                        # ISO-8601 UTC
    mode: str | None = None                # gateway: "owner" | "setup"
    probes: dict[str, ProbeResult] = {}    # orchestrator (M2b): noetrix, argus, provider:<name>, ...
    announced_down: tuple[str, ...] = ()   # gateway: §10.4
    counters: dict[str, int] = {}          # gateway: outbox_sent, outbox_deferred, outbox_dead
