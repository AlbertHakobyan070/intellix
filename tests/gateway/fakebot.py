"""A fake Telegram Bot API behind `httpx.MockTransport` (docs/contracts/M2a.md §2, §12).

`FakeBotApi` answers the calls the gateway makes (`getMe`, `deleteWebhook`, `getUpdates`, `sendMessage`, `editMessageText`,
`answerCallbackQuery`, `leaveChat`, `setMyCommands`, `getFile`, the file download, and the widget calls `sendWidget`,
`editMessageWidgetData` and `editMessageCaption` of §16 Revision 1), records each as `(method, params)` and
keeps the messages it holds, so an edit can be "not modified" or "not found". PTB posts form-urlencoded bodies whose nested values
(`reply_markup`, `link_preview_options`, ...) are JSON strings; `params` holds them decoded.

`getUpdates` serves the pushed queue honouring `offset` (an update below it is confirmed and dropped; the others are served again
until confirmed, as Telegram does) and returns `[]` after at most 0.1 s when nothing is due. `fail(method, kind, ...)` makes the
next calls of a method fail with `retry_after`, `bad_request`, `forbidden`, `unauthorized`, `network`, `timeout` or `conflict`.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
from telegram import Bot
from telegram.request import HTTPXRequest

__all__ = [
    "BOT_ID", "NOW", "OWNER_ID", "STRANGER_ID", "TOKEN", "FakeBotApi", "callback_update", "command_update", "document_update",
    "make_bot", "make_request", "member_update", "message_update", "photo_update", "sticker_update", "voice_update"]

TOKEN = "7654321098:AAF_test-token_0123456789abcdefghijkLMN"
OWNER_ID = 4242
STRANGER_ID = 9001
BOT_ID = 777
BOT_USERNAME = "ds_test_bot"
NOW = int(datetime(2026, 11, 4, 12, 0, tzinfo=UTC).timestamp())

_INT_KEYS = frozenset({"chat_id", "message_id", "offset", "limit", "timeout"})
_JSON_KEYS = frozenset({"reply_markup", "link_preview_options", "reply_parameters", "allowed_updates", "commands", "entities"})
_NOT_MODIFIED = ("Bad Request: message is not modified: specified new message content and reply markup are exactly the same as a "
                 "current content and reply markup of the message")
_CONFLICT = "Conflict: terminated by other getUpdates request; make sure that only one bot instance is running"

_update_ids = itertools.count(1)
_message_ids = itertools.count(100)
_query_ids = itertools.count(1)


def _decode(request: httpx.Request) -> dict:
    body, ctype = request.content, request.headers.get("content-type", "")
    if not body:
        return {}
    if "json" in ctype:
        return json.loads(body)
    if "multipart" in ctype:
        return {"_multipart": True}
    params: dict = {}
    for key, values in parse_qs(body.decode(), keep_blank_values=True).items():
        value = values[0]
        params[key] = int(value) if key in _INT_KEYS else json.loads(value) if key in _JSON_KEYS else value
    return params


def _ok(result) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def _error(status: int, description: str, **extra) -> httpx.Response:
    return httpx.Response(status, json={"ok": False, "error_code": status, "description": description, **extra})


class FakeBotApi:
    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.calls: list[tuple[str, dict]] = []
        self.downloads: list[str] = []
        self.messages: dict[tuple[int, int], dict] = {}
        self.commands: list[dict] = []
        self.files: dict[str, bytes] = {}
        self._file_paths: dict[str, str] = {}
        self._queue: list[dict] = []
        self._failures: dict[str, list[dict]] = {}
        self._locked: set[tuple[int, int]] = set()
        self._next_message_id = 5000
        self.transport = httpx.MockTransport(self._handle)

    # --- what tests set up ---------------------------------------------------------------------------------------------

    def push(self, update: dict) -> None:
        self._queue.append(update)

    def add_file(self, file_id: str, data: bytes) -> None:
        self.files[file_id] = data
        self._file_paths[f"documents/{file_id}.bin"] = file_id

    def fail(self, method: str, kind: str, *, times: int = 1, retry_after: int | None = None,
             description: str | None = None) -> None:
        if kind not in ("retry_after", "bad_request", "forbidden", "unauthorized", "network", "timeout", "conflict"):
            raise ValueError(f"unknown failure kind {kind!r}")
        self._failures.setdefault(method, []).append({
            "kind": kind, "left": times, "retry_after": retry_after if retry_after is not None else 1,
            "description": description})

    def lock_message(self, chat_id: int, message_id: int) -> None:
        """Edits of this message answer "message can't be edited"."""
        self._locked.add((chat_id, message_id))

    def forget_message(self, chat_id: int, message_id: int) -> None:
        """The message no longer exists: an edit answers "message to edit not found"."""
        self.messages.pop((chat_id, message_id), None)

    # --- what tests read -----------------------------------------------------------------------------------------------

    def calls_to(self, method: str) -> list[dict]:
        return [params for name, params in self.calls if name == method]

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [p["text"] for p in self.calls_to("sendMessage") if chat_id is None or p["chat_id"] == chat_id]

    @property
    def pending(self) -> list[dict]:
        return list(self._queue)

    # --- the Bot API ---------------------------------------------------------------------------------------------------

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith(f"/file/bot{self.token}/"):
            file_path = path.removeprefix(f"/file/bot{self.token}/")
            self.downloads.append(file_path)
            file_id = self._file_paths.get(file_path)
            return httpx.Response(200, content=self.files[file_id]) if file_id else httpx.Response(404)
        if not path.startswith(f"/bot{self.token}/"):
            return _error(401, "Unauthorized")
        method = path.removeprefix(f"/bot{self.token}/")
        params = _decode(request)
        self.calls.append((method, params))
        for failure in self._failures.get(method, []):
            if failure["left"] > 0:
                failure["left"] -= 1
                return self._fail(failure, request)
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            return _error(404, f"Not Found: method {method} is not faked")
        return await handler(params)

    @staticmethod
    def _fail(failure: dict, request: httpx.Request) -> httpx.Response:
        kind, description = failure["kind"], failure["description"]
        if kind == "network":
            raise httpx.ConnectError("fake network failure", request=request)
        if kind == "timeout":
            raise httpx.ReadTimeout("fake timeout", request=request)
        if kind == "retry_after":
            n = failure["retry_after"]
            return _error(429, f"Too Many Requests: retry after {n}", parameters={"retry_after": n})
        if kind == "bad_request":
            return _error(400, "Bad Request: " + (description or "chat not found"))
        if kind == "forbidden":
            return _error(403, "Forbidden: " + (description or "bot was blocked by the user"))
        if kind == "unauthorized":
            return _error(401, "Unauthorized")
        return _error(409, _CONFLICT)

    def _message(self, chat_id: int, text: str) -> dict:
        self._next_message_id += 1
        return {"message_id": self._next_message_id, "date": NOW, "text": text, "from": _user(BOT_ID, is_bot=True),
                "chat": {"id": chat_id, "type": "private" if chat_id > 0 else "group"}}

    async def _m_getMe(self, _params):
        return _ok({**_user(BOT_ID, is_bot=True), "username": BOT_USERNAME, "can_join_groups": True,
                    "can_read_all_group_messages": False, "supports_inline_queries": False})

    async def _m_deleteWebhook(self, _params):
        return _ok(True)

    async def _m_setMyCommands(self, params):
        self.commands = params["commands"]
        return _ok(True)

    async def _m_setChatMenuButton(self, _params):
        return _ok(True)

    async def _m_answerCallbackQuery(self, _params):
        return _ok(True)

    async def _m_leaveChat(self, _params):
        return _ok(True)

    async def _m_getUpdates(self, params):
        offset, limit = params.get("offset"), params.get("limit", 100)
        if offset is not None:
            self._queue = [u for u in self._queue if u["update_id"] >= offset]
        deadline = time.monotonic() + 0.1
        while not self._queue and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        return _ok(list(self._queue[:limit]))

    async def _m_sendMessage(self, params):
        message = self._message(params["chat_id"], params["text"])
        self.messages[(params["chat_id"], message["message_id"])] = {
            "text": params["text"], "reply_markup": params.get("reply_markup")}
        return _ok(message)

    async def _m_editMessageText(self, params):
        key = (params["chat_id"], params["message_id"])
        if key in self._locked:
            return _error(400, "Bad Request: message can't be edited")
        held = self.messages.get(key)
        if held is None:
            return _error(400, "Bad Request: message to edit not found")
        if "chat_data" in held:
            return _error(400, "Bad Request: there is no text in the message to edit")
        if held == {"text": params["text"], "reply_markup": params.get("reply_markup")}:
            return _error(400, _NOT_MODIFIED)
        held["text"], held["reply_markup"] = params["text"], params.get("reply_markup")
        return _ok({**self._message(params["chat_id"], params["text"]), "message_id": params["message_id"]})

    # Widgets (Bot API 10.4; M2a §16 Revision 1). A held widget is {"chat_data", "caption", "reply_markup"}. The refusal texts
    # for a message that is not a widget are the fake's own: Telegram's are not documented, and the gateway matches none.

    async def _m_sendWidget(self, params):
        message = {**self._message(params["chat_id"], ""), "caption": params.get("caption", ""),
                   "widget": {"html": params["html"], "chat_data": params.get("chat_data", "")}}
        del message["text"]
        self.messages[(params["chat_id"], message["message_id"])] = {
            "chat_data": params.get("chat_data", ""), "caption": params.get("caption", ""),
            "reply_markup": params.get("reply_markup")}
        return _ok(message)

    async def _m_editMessageWidgetData(self, params):
        held = self.messages.get((params["chat_id"], params["message_id"]))
        if held is None:
            return _error(400, "Bad Request: message to edit not found")
        if "chat_data" not in held:
            return _error(400, "Bad Request: message is not a widget")
        if held["chat_data"] == params["chat_data"]:
            return _error(400, _NOT_MODIFIED)
        held["chat_data"] = params["chat_data"]
        return _ok(True)

    async def _m_editMessageCaption(self, params):
        held = self.messages.get((params["chat_id"], params["message_id"]))
        if held is None:
            return _error(400, "Bad Request: message to edit not found")
        if "caption" not in held:
            return _error(400, "Bad Request: there is no caption in the message to edit")
        new = {"caption": params.get("caption", ""), "reply_markup": params.get("reply_markup")}
        if {k: held[k] for k in new} == new:
            return _error(400, _NOT_MODIFIED)
        held.update(new)
        return _ok({**self._message(params["chat_id"], ""), "message_id": params["message_id"], "caption": new["caption"]})

    async def _m_getFile(self, params):
        file_id = params["file_id"]
        if file_id not in self.files:
            return _error(400, "Bad Request: invalid file_id")
        return _ok({"file_id": file_id, "file_unique_id": f"u-{file_id}", "file_size": len(self.files[file_id]),
                    "file_path": f"documents/{file_id}.bin"})


# --- bots and requests over the fake ---------------------------------------------------------------------------------------


def make_request(api: FakeBotApi) -> HTTPXRequest:
    return HTTPXRequest(httpx_kwargs={"transport": api.transport})


def make_bot(api: FakeBotApi) -> Bot:
    return Bot(api.token, request=make_request(api), get_updates_request=make_request(api))


# --- update builders (Telegram JSON; `Update.de_json(update, bot)` makes the object) -----------------------------------------


def _user(user_id: int, *, is_bot: bool = False) -> dict:
    return {"id": user_id, "is_bot": is_bot, "first_name": "Bot" if is_bot else "User"}


def _chat(chat_id: int, chat_type: str) -> dict:
    return {"id": chat_id, "type": chat_type, **({"first_name": "User"} if chat_type == "private" else {"title": "Group"})}


def _message(user_id: int, chat_id: int | None, chat_type: str, message_id: int | None, date: int, **fields) -> dict:
    if chat_id is None:
        chat_id = user_id if chat_type == "private" else -1001
    return {"message_id": message_id if message_id is not None else next(_message_ids), "date": date,
            "chat": _chat(chat_id, chat_type), "from": _user(user_id), **fields}


def _update(key: str, body: dict, update_id: int | None) -> dict:
    return {"update_id": update_id if update_id is not None else next(_update_ids), key: body}


def message_update(text: str | None, *, user_id: int = OWNER_ID, chat_id: int | None = None, chat_type: str = "private",
                   message_id: int | None = None, update_id: int | None = None, date: int = NOW, **fields) -> dict:
    if text is not None:
        fields["text"] = text
    return _update("message", _message(user_id, chat_id, chat_type, message_id, date, **fields), update_id)


def command_update(command: str, args: str = "", **kwargs) -> dict:
    text = f"/{command} {args}".rstrip() if args else f"/{command}"
    entities = [{"type": "bot_command", "offset": 0, "length": len(command) + 1}]
    return message_update(text, entities=entities, **kwargs)


def callback_update(data: str, *, user_id: int = OWNER_ID, chat_id: int | None = None, message_id: int | None = None,
                    query_id: str | None = None, update_id: int | None = None) -> dict:
    chat_id = user_id if chat_id is None else chat_id
    card = {"message_id": message_id if message_id is not None else next(_message_ids), "date": NOW, "text": "card",
            "chat": _chat(chat_id, "private"), "from": _user(BOT_ID, is_bot=True)}
    query = {"id": query_id if query_id is not None else f"q{next(_query_ids)}", "from": _user(user_id), "chat_instance": "ci",
             "data": data, "message": card}
    return _update("callback_query", query, update_id)


def member_update(*, chat_id: int = -1001, chat_type: str = "group", user_id: int = OWNER_ID, status: str = "member",
                  update_id: int | None = None) -> dict:
    bot = _user(BOT_ID, is_bot=True)
    body = {"chat": _chat(chat_id, chat_type), "from": _user(user_id), "date": NOW,
            "old_chat_member": {"status": "left", "user": bot}, "new_chat_member": {"status": status, "user": bot}}
    return _update("my_chat_member", body, update_id)


def document_update(file_name: str, file_id: str, *, size: int, mime_type: str = "text/csv", caption: str | None = None,
                    **kwargs) -> dict:
    document = {"file_id": file_id, "file_unique_id": f"u-{file_id}", "file_name": file_name, "mime_type": mime_type,
                "file_size": size}
    return message_update(None, document=document, **({"caption": caption} if caption else {}), **kwargs)


def photo_update(file_id: str, *, size: int, caption: str | None = None, **kwargs) -> dict:
    sizes = [{"file_id": f"{file_id}-thumb", "file_unique_id": f"u-{file_id}-thumb", "width": 90, "height": 67, "file_size": 900},
             {"file_id": file_id, "file_unique_id": f"u-{file_id}", "width": 800, "height": 600, "file_size": size}]
    return message_update(None, photo=sizes, **({"caption": caption} if caption else {}), **kwargs)


def sticker_update(**kwargs) -> dict:
    sticker = {"file_id": "stk", "file_unique_id": "ustk", "type": "regular", "width": 512, "height": 512,
               "is_animated": False, "is_video": False}
    return message_update(None, sticker=sticker, **kwargs)


def voice_update(**kwargs) -> dict:
    return message_update(None, voice={"file_id": "vox", "file_unique_id": "uvox", "duration": 3}, **kwargs)
