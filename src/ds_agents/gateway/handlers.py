"""The gateway's Telegram handlers (docs/contracts/M2a.md §4.1, §9.3-§9.6).

Contract:
- `register(app, deps)` adds, to a PTB `Application` built with `.updater(None)`, an access handler in group -1 (§9.3), a
  handler per command of `COMMANDS` (§9.4), a callback dispatcher over `CALLBACKS` (§9.5), the text, attachment and "other"
  handlers, and one error handler that logs every handler error at error level and keeps a `psycopg.OperationalError` in
  `deps.fatal` for the polling loop (§9.2 step 4), which then leaves the update unconfirmed.
- Access: in owner mode only the owner, in a private chat; in setup mode (`owner_id` None) only `/whoami`, in a private chat. Any
  update from a chat that is not private makes the bot leave that chat. Everything else is dropped, logged as `dropped update {id}
  from user {id}` and never answered; message content from strangers is never logged.
- The gateway holds no run state: a message becomes a `core.commands` row (`deps.store.insert_command`, the dedupe key
  `tg:<chat>:<message>` or `cb:<query>`), and the reply follows the row: nothing when it was a redelivery or when the orchestrator
  beats, the "Queued" warning when it is absent or announced down (§9.5). The pump's notice or the progress card is the answer.
- Texts are plain text (M2a-D2); a reply is cut to Telegram's limit.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import psycopg
from telegram import BotCommand, CallbackQuery, LinkPreviewOptions, Message, Update
from telegram.constants import ChatType
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from ds_agents.gateway import gate_cards
from ds_agents.gateway.callbacks import parse_callback
from ds_agents.gateway.config import GatewayConfig
from ds_agents.gateway.inbox import MAX_DOWNLOAD, InboxConflict, fmt_bytes, save_attachment
from ds_agents.gateway.store import GatewayStore
from ds_agents.payloads import (
    RUN_GLYPH,
    RUN_LABEL,
    Cancel,
    Continue,
    Ingest,
    StartRun,
    TgRef,
    cut_chars,
    fmt_duration,
    fmt_usd,
    short_ref,
    tg_cut,
)
from ds_agents.plan.ir import RUN_ID
from ds_agents.redact import scrub_text

__all__ = ["CALLBACKS", "COMMANDS", "CallbackHandler", "Deps", "register"]

log = logging.getLogger("ds_agents.gateway")

COMMANDS: tuple[BotCommand, ...] = (
    BotCommand("start", "Introduction and the command guide"),
    BotCommand("help", "The command guide"),
    BotCommand("ask", "Ask a quick question (an answer with its source)"),
    BotCommand("status", "Health of every component"),
    BotCommand("runs", "Recent runs with status and spend"),
    BotCommand("cancel", "Cancel a run: running steps finish, state is kept"),
    BotCommand("continue", "Resume a cancelled or paused run"),
    BotCommand("whoami", "Your Telegram user id"),
)
GUIDE = "\n".join(f"/{c.command} — {c.description}" for c in COMMANDS)
START_TEXT = "DS Agents: your data-science team.\nSend a question or a request as a message, or use a command:\n" + GUIDE
UNSUPPORTED = "I understand text messages, documents and photos for now."
INVALID_BUTTON = "This button is no longer valid."
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_RUN = re.compile(RUN_ID)


@dataclass
class Deps:
    config: GatewayConfig
    store: GatewayStore
    status: Callable[[], Awaitable[str]]                     # the text of /status (§10.3)
    announced_down: Callable[[], frozenset[str]] = field(default=lambda: frozenset())    # the health watcher's (§10.4)
    fatal: BaseException | None = None                       # a psycopg.OperationalError a handler hit (§9.2 step 4)


# A callback handler does what its button asks and returns the text to answer the press with, or None for "no longer valid".
CallbackHandler = Callable[[Deps, CallbackQuery, str, str], Awaitable[str | None]]


async def _send(bot, chat_id: int, text: str) -> None:
    await bot.send_message(chat_id=chat_id, text=tg_cut(text), link_preview_options=_NO_PREVIEW)


async def _queued_warning(deps: Deps) -> str | None:
    """§9.5: the orchestrator is absent (never beat) or announced down by the health watcher; one stale read is not enough."""
    age = await deps.store.heartbeat_age("orchestrator")
    if age is not None and "orchestrator" not in deps.announced_down():
        return None
    since = "no heartbeat yet" if age is None else f"last heartbeat {fmt_duration(age)} ago"
    return f"⏳ Queued. The orchestrator is not running ({since}), so nothing happens until it is back."


def _is_whoami(update: Update) -> bool:
    text = update.message.text if update.message else None
    return bool(text) and text.split(maxsplit=1)[0].partition("@")[0].lower() == "/whoami"


# --- callbacks ------------------------------------------------------------------------------------------------------------


async def _run_button(deps: Deps, query: CallbackQuery, action: str, arg: str) -> str | None:
    if action not in ("cancel", "stop", "continue") or not _RUN.fullmatch(arg) or query.message is None:
        return None
    chat_id = query.message.chat.id
    reply_to = TgRef(chat_id=chat_id, message_id=query.message.message_id)
    if action == "continue":
        kind, payload, answer = "continue", Continue(run_ref=arg, reply_to=reply_to), "Resume requested"
    else:
        mode = "drain" if action == "cancel" else "now"
        kind, payload = "cancel", Cancel(run_ref=arg, mode=mode, reply_to=reply_to)
        answer = "Cancel requested" if action == "cancel" else "Stop requested"
    inserted = await deps.store.insert_command(
        kind, payload.model_dump(mode="json"), actor=f"telegram:{query.from_user.id}", run_id=arg, dedupe_key=f"cb:{query.id}")
    if inserted and (warning := await _queued_warning(deps)):
        try:
            await _send(query.get_bot(), chat_id, warning)
        except TelegramError as error:            # the press is answered below whatever happens to the warning
            log.error("could not send the queued warning to chat %s: %s", chat_id, type(error).__name__)
    return answer


CALLBACKS: dict[str, CallbackHandler] = {"run": _run_button}
gate_cards.register()                       # adds the `gate` and `q` namespaces (M3b §10.2)


# --- the handlers ---------------------------------------------------------------------------------------------------------


class _Handlers:
    def __init__(self, deps: Deps) -> None:
        self.deps = deps

    async def access(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat, user = update.effective_chat, update.effective_user
        user_id = user.id if user else None
        if chat is None:
            log.info("dropped update %s from user %s", update.update_id, user_id)
            raise ApplicationHandlerStop
        if chat.type != ChatType.PRIVATE:
            log.warning("leaving %s chat %s (update %s from user %s)", chat.type, chat.id, update.update_id, user_id)
            try:
                await context.bot.leave_chat(chat.id)
            except TelegramError as error:
                log.error("leave_chat %s failed: %s", chat.id, type(error).__name__)
            raise ApplicationHandlerStop
        owner = self.deps.config.owner_id
        if not (user_id == owner if owner is not None else _is_whoami(update)):
            log.info("dropped update %s from user %s", update.update_id, user_id)
            raise ApplicationHandlerStop

    async def _record(self, message: Message, kind: str, payload: StartRun | Cancel | Continue) -> bool:
        """Insert the command row of a message and reply per §9.5; True when it was inserted."""
        user = message.from_user
        inserted = await self.deps.store.insert_command(
            kind, payload.model_dump(mode="json"), actor=f"telegram:{user.id}", run_id=None,
            dedupe_key=f"tg:{message.chat_id}:{message.message_id}")
        if inserted and (warning := await _queued_warning(self.deps)):
            await _send(message.get_bot(), message.chat_id, warning)
        return inserted

    @staticmethod
    def _ref(message: Message) -> TgRef:
        return TgRef(chat_id=message.chat_id, message_id=message.message_id)

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _send(context.bot, update.effective_chat.id, START_TEXT)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _send(context.bot, update.effective_chat.id, GUIDE)

    async def whoami(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if self.deps.config.owner_id is None:
            text = (f"Your Telegram user id is {user_id}. Set DSA_TELEGRAM_ALLOWED_USER_ID={user_id} in .env and restart the "
                    "gateway.")
        else:
            text = f"Your Telegram user id is {user_id} (allowed)."
        await _send(context.bot, update.effective_chat.id, text)

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _send(context.bot, update.effective_chat.id, await self.deps.status())

    async def runs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        rows = await self.deps.store.recent_runs(10)
        if not rows:
            await _send(context.bot, update.effective_chat.id, "No runs yet. Send a question to start one.")
            return
        lines = ["Recent runs:"]
        for run in rows:
            line = f"{RUN_GLYPH[run.status]} {short_ref(run.id)} {run.tier} {RUN_LABEL[run.status]} — {cut_chars(run.title, 40)}"
            if spend := fmt_usd(run.spend_usd):
                line += f" · {spend}"
            lines.append(line)
        await _send(context.bot, update.effective_chat.id, scrub_text("\n".join(lines), secrets={}))

    async def ask(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        parts = (message.text or "").split(maxsplit=1)
        question = parts[1].strip() if len(parts) > 1 else ""
        if not question:
            await _send(context.bot, message.chat_id, "Usage: /ask <question>")
            return
        await self._record(message, "start_run", StartRun(text=question, tier="T0", reply_to=self._ref(message)))

    async def text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message.reply_to_message is not None:            # a reply to a gate or question card is its answer (M3b §10.2)
            card = await self.deps.store.tracked_card(message.chat_id, message.reply_to_message.message_id)
            if card is not None:
                await gate_cards.on_card_reply(self.deps, message, card)
                return
        await self._record(message, "start_run", StartRun(text=message.text, reply_to=self._ref(message)))

    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        tokens = (message.text or "").split()[1:]
        refs = [t for t in tokens if t.lower() != "now"]
        if len(refs) > 1 or len(tokens) - len(refs) > 1:
            await _send(context.bot, message.chat_id, "Usage: /cancel [run] [now]")
            return
        mode = "now" if len(tokens) > len(refs) else "drain"
        await self._record(message, "cancel", Cancel(run_ref=refs[0] if refs else None, mode=mode, reply_to=self._ref(message)))

    async def continue_(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        tokens = (message.text or "").split()[1:]
        if len(tokens) > 1:
            await _send(context.bot, message.chat_id, "Usage: /continue [run]")
            return
        await self._record(message, "continue", Continue(run_ref=tokens[0] if tokens else None, reply_to=self._ref(message)))

    async def unknown(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _send(context.bot, update.effective_chat.id, "Unknown command. /help lists the commands.")

    async def other(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _send(context.bot, update.effective_chat.id, UNSUPPORTED)

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        parsed = parse_callback(query.data or "")
        handler = CALLBACKS.get(parsed[0]) if parsed else None
        answer = await handler(self.deps, query, parsed[1], parsed[2]) if handler else None
        await query.answer(text=(answer or INVALID_BUTTON)[:200])

    async def attachment(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        chat_id = message.chat_id
        if message.document:
            media, name, mime = message.document, message.document.file_name or "file", message.document.mime_type
        else:
            media = max(message.photo, key=lambda p: (p.width * p.height, p.file_size or 0))
            name, mime = f"photo_{media.file_unique_id}.jpg", "image/jpeg"

        def too_big(size: str) -> str:
            return (f"This file is {size}; the bot can receive at most 20 MB. "
                    "Put it in the workspace\\inbox folder on the PC instead.")

        declared = media.file_size
        if declared is not None and declared > MAX_DOWNLOAD:
            await _send(context.bot, chat_id, too_big(fmt_bytes(declared)))
            return
        try:
            tg_file = await context.bot.get_file(media.file_id)
        except BadRequest as error:
            if "too big" not in str(error).lower():
                raise
            await _send(context.bot, chat_id, too_big(fmt_bytes(declared) if declared is not None else "too big"))
            return
        data = bytes(await tg_file.download_as_bytearray())
        if len(data) > MAX_DOWNLOAD:
            await _send(context.bot, chat_id, too_big(fmt_bytes(len(data))))
            return
        try:
            saved = await asyncio.to_thread(
                save_attachment, self.deps.config.inbox, sent_at=message.date, message_id=message.message_id, name=name,
                data=data)
        except (InboxConflict, OSError) as error:
            reason = str(error) if isinstance(error, InboxConflict) else (error.strerror or type(error).__name__)
            log.error("could not save an attachment of message %s in chat %s: %s", message.message_id, chat_id, reason)
            await _send(context.bot, chat_id, f"⚠️ Could not save the file ({reason}).")
            return
        payload = Ingest(
            inbox_path=saved.inbox_path, file_name=name, size_bytes=saved.size_bytes, sha256=saved.sha256,
            media_type=mime or "image/jpeg", tg_file_unique_id=media.file_unique_id, caption=message.caption or "",
            reply_to=self._ref(message))
        inserted = await self.deps.store.insert_command(
            "ingest", payload.model_dump(mode="json"), actor=f"telegram:{message.from_user.id}", run_id=None,
            dedupe_key=f"tg:{chat_id}:{message.message_id}")
        if not inserted:
            return
        reply = (f"📥 Saved to the inbox: {saved.inbox_path} ({fmt_bytes(saved.size_bytes)}, sha256 {saved.sha256[:12]}…). "
                 "Attaching inbox files to a project is not built yet; the file waits in the inbox.")
        if warning := await _queued_warning(self.deps):
            reply += "\n" + warning
        await _send(context.bot, chat_id, reply)

    async def error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        log.error("handler error (update %s)", getattr(update, "update_id", None), exc_info=error)
        if isinstance(error, psycopg.OperationalError) and self.deps.fatal is None:
            self.deps.fatal = error


def register(app: Application, deps: Deps) -> None:
    handlers = _Handlers(deps)
    app.add_handler(TypeHandler(Update, handlers.access), group=-1)
    for name, callback in (("start", handlers.start), ("help", handlers.help), ("whoami", handlers.whoami),
                           ("ask", handlers.ask), ("status", handlers.status), ("runs", handlers.runs),
                           ("cancel", handlers.cancel), ("continue", handlers.continue_)):
        app.add_handler(CommandHandler(name, callback))
    app.add_handler(MessageHandler(filters.COMMAND, handlers.unknown))
    app.add_handler(CallbackQueryHandler(handlers.callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.text))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, handlers.attachment))
    app.add_handler(MessageHandler(filters.ALL, handlers.other))
    app.add_error_handler(handlers.error)
