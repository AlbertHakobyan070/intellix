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
- `/task <request>` is `/ask`'s path with `tier="T1"` (M4b-D16); `/plan <request>` is the same with `tier="T2"` (M5b §5). A
  document or photo whose caption starts with the literal `/plan ` records `Ingest(caption=<the rest>, tier="T2")` (PTB's command
  filters read only the message text, so a captioned file reaches the attachment handler); a bare `/plan` caption stays a caption.
- A text that replies to the owner's own message carrying a document or photo (not a tracked card) binds that file, as its
  caption would (F8, the lead's ruling, 2026-11-26; docs/contracts/M2a.md §9.6's note): the file is fetched and saved again under
  the file message's date and id (the same inbox file) and the `ingest` carries the text as `caption`, under the text's own
  dedupe key and `reply_to`. A text over 1,024 characters (`Ingest.caption`'s bound) is refused with its length and records
  nothing. A text that replies to nothing, to a text, or to a file the bot sent binds nothing, as before.
  `/inbox` lists the files dropped into `workspace\\inbox\\drop`
  (scan, settle, scan again, minus the used ones) and `/inbox use <ref> <request>` hashes one and writes an `ingest` command with
  `source="drop"` (M4b §8.1); the gateway reads a drop file only to hash it, and its reply names the file and its size, never
  a prefix of the hash (a file Telegram never carried; docs/contracts/M7.md §16 item 31).
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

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

from ds_agents.artifacts.cas import UnsafeSource
from ds_agents.gateway import gate_cards, menu, team
from ds_agents.gateway.callbacks import parse_callback
from ds_agents.gateway.config import GatewayConfig
from ds_agents.gateway.inbox import (
    MAX_DOWNLOAD,
    DropChanged,
    DropFile,
    DropScan,
    InboxConflict,
    fmt_bytes,
    hash_drop,
    recheck_drop,
    render_inbox,
    save_attachment,
    scan_drop,
)
from ds_agents.gateway.store import GatewayStore
from ds_agents.payloads import (
    DROP_MEDIA_TYPES,
    RUN_GLYPH,
    RUN_LABEL,
    Cancel,
    Continue,
    Ingest,
    StartRun,
    TgRef,
    Tier,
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
    BotCommand("task", "Run a quick data task and get its result with its files"),
    BotCommand("plan", "Run a multi-step workflow: you approve its plan first"),
    BotCommand("inbox", "Files you dropped into workspace\\inbox\\drop on the PC"),
    BotCommand("upload", "Send a large file through the console"),
    BotCommand("status", "Health of every component"),
    BotCommand("runs", "Recent runs with status and spend"),
    BotCommand("team", "What each agent is doing now"),
    BotCommand("cancel", "Cancel a run: running steps finish, state is kept"),
    BotCommand("continue", "Resume a cancelled or paused run"),
    BotCommand("whoami", "Your Telegram user id"),
    BotCommand("logout", "Sign out of every console session"),
)
GUIDE = "\n".join(f"/{c.command} — {c.description}" for c in COMMANDS)
START_TEXT = "DS Agents: your data-science team.\nSend a question or a request as a message, or use a command:\n" + GUIDE
UNSUPPORTED = "I understand text messages, documents and photos for now."
INVALID_BUTTON = "This button is no longer valid."
INBOX_USAGE = "Usage: /inbox use <ref> <what to do with it>"
CAPTION_MAX = 1024                                          # Ingest.caption's bound (Telegram's caption limit)
TOO_LONG = ("A request about a file is at most 1024 characters; this one has {n}. Shorten it, or send it without replying to "
            "the file.")
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_RUN = re.compile(RUN_ID)


async def _settle_wait(seconds: float) -> None:
    """`/inbox`'s pause between its two reads (a seam: the tests replace it)."""
    await asyncio.sleep(seconds)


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

    async def _forced(self, update: Update, context: ContextTypes.DEFAULT_TYPE, tier: Tier, usage: str) -> None:
        message = update.effective_message
        parts = (message.text or "").split(maxsplit=1)
        request = parts[1].strip() if len(parts) > 1 else ""
        if not request:
            await _send(context.bot, message.chat_id, usage)
            return
        await self._record(message, "start_run", StartRun(text=request, tier=tier, reply_to=self._ref(message)))

    async def ask(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._forced(update, context, "T0", "Usage: /ask <question>")

    async def task(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """`/task <request>` is `/ask`'s path with `tier="T1"` (M4b-D16)."""
        await self._forced(update, context, "T1", "Usage: /task <request>")

    async def plan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """`/plan <request>` is `/task`'s path with `tier="T2"` (M5b §5)."""
        await self._forced(update, context, "T2", "Usage: /plan <request>")

    async def inbox(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """`/inbox` lists the files dropped into `workspace\\inbox\\drop`; `/inbox use <ref> <request>` ingests one (M4b §8.1)."""
        message = update.effective_message
        parts = (message.text or "").split(maxsplit=1)
        args = parts[1].strip() if len(parts) > 1 else ""
        if not args:
            await self._inbox_list(message)
        elif args.split(maxsplit=1)[0].lower() == "use":
            await self._inbox_use(message)
        else:
            await _send(message.get_bot(), message.chat_id, INBOX_USAGE)

    async def _inbox_scan(self, *, settle: bool) -> tuple[DropScan, tuple[DropFile, ...], dict[str, int]]:
        """Scan once; with `settle`, wait and read again (a changed file is `arriving`); then drop the used ones. Returns
        the scan, the files still unused and ready, and the counts of everything not listed."""
        config = self.deps.config
        scan = await asyncio.to_thread(scan_drop, config.inbox, max_bytes=config.inbox_max_bytes)
        ready, arriving = scan.files, 0
        if settle and scan.files:
            await _settle_wait(config.inbox_settle_s)
            ready, arriving = await asyncio.to_thread(recheck_drop, config.inbox, scan.files)
        used = await self.deps.store.used_drop_files([f.inbox_path for f in ready]) if ready else set()
        unused = tuple(f for f in ready if (f.inbox_path, f.size_bytes, f.mtime_ns) not in used)
        counts = {**scan.skipped, "arriving": arriving, "used": len(ready) - len(unused)}
        return scan, unused, counts

    async def _inbox_list(self, message: Message) -> None:
        scan, unused, counts = await self._inbox_scan(settle=True)
        config = self.deps.config
        await _send(message.get_bot(), message.chat_id,
                    render_inbox(unused, counts, max_bytes=config.inbox_max_bytes, folder_exists=scan.folder_exists))

    async def _inbox_use(self, message: Message) -> None:
        bot, chat_id = message.get_bot(), message.chat_id
        parts = (message.text or "").split(maxsplit=3)                    # /inbox use <ref> <request>
        ref = parts[2] if len(parts) > 2 else ""
        request = parts[3].strip() if len(parts) > 3 else ""
        if re.fullmatch(r"[0-9a-f]{6}", ref) is None or not 1 <= len(request) <= 1024:
            await _send(bot, chat_id, INBOX_USAGE)
            return
        if await self.deps.store.command_seen(f"tg:{chat_id}:{message.message_id}"):
            return                                                        # a redelivered update: its file is already used
        _, unused, _ = await self._inbox_scan(settle=False)              # a file matching the ref kept its size and mtime
        matches = [f for f in unused if f.ref == ref]
        if not matches:
            await _send(bot, chat_id, f"No ready file {ref} in workspace\\inbox\\drop: it changed, was used, or is still "
                                      "arriving. Send /inbox again.")
            return
        if len(matches) > 1:
            await _send(bot, chat_id, f"Two files share {ref}; send /inbox again.")
            return
        (file,) = matches
        await _send(bot, chat_id, f"📥 Reading {file.inbox_path} ({fmt_bytes(file.size_bytes)})…")
        config = self.deps.config
        try:
            sha256, size = await asyncio.to_thread(hash_drop, config.inbox, file)
        except (DropChanged, FileNotFoundError):
            await _send(bot, chat_id, f"{file.inbox_path} changed while it was read; send /inbox again.")
            return
        except (UnsafeSource, OSError) as error:
            reason = ("it is a link, lies under one, or is not a regular file" if isinstance(error, UnsafeSource)
                      else error.strerror or type(error).__name__)                  # never the host path
            log.error("could not read the drop file of message %s in chat %s: %s", message.message_id, chat_id, reason)
            await _send(bot, chat_id, f"⚠️ Could not read {file.inbox_path} ({reason}).")
            return
        name = file.inbox_path.rsplit("/", 1)[-1]
        payload = Ingest(
            inbox_path=file.inbox_path, file_name=name, size_bytes=size, sha256=sha256,
            media_type=DROP_MEDIA_TYPES.get(PurePosixPath(name).suffix.lower(), "application/octet-stream"), source="drop",
            drop_mtime_ns=file.mtime_ns, caption=request, reply_to=self._ref(message))
        inserted = await self.deps.store.insert_command(
            "ingest", payload.model_dump(mode="json"), actor=f"telegram:{message.from_user.id}", run_id=None,
            dedupe_key=f"tg:{chat_id}:{message.message_id}")
        if not inserted:
            return                                                        # a redelivered update: nothing more
        reply = f"📥 Using {file.inbox_path} ({fmt_bytes(size)})."        # no hash prefix: Telegram never carried it (M7 §16.31)
        if warning := await _queued_warning(self.deps):
            reply += "\n" + warning
        await _send(bot, chat_id, reply)

    async def text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        replied = message.reply_to_message
        if replied is not None:                             # a reply to a gate or question card is its answer (M3b §10.2)
            card = await self.deps.store.tracked_card(message.chat_id, replied.message_id)
            if card is not None:
                await gate_cards.on_card_reply(self.deps, message, card)
                return
            if (replied.document or replied.photo) and replied.from_user and replied.from_user.id == message.from_user.id:
                if len(message.text) > CAPTION_MAX:             # F8: the request binds the owner's file, as its caption would
                    await _send(context.bot, message.chat_id, TOO_LONG.format(n=len(message.text)))
                    return
                await self._ingest(context, replied, message, message.text)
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
        await self._ingest(context, message, message, message.caption or "")

    async def _ingest(self, context: ContextTypes.DEFAULT_TYPE, carrier: Message, message: Message, caption: str) -> None:
        """Save the file `carrier` holds (its own date and message id name it, so a second save of it is the same file) and record
        the `ingest` of `message` (its key and reply_to) with `caption`: a captioned file is its own carrier, a text reply to a
        file names the file's message (F8, 2026-11-26)."""
        chat_id = message.chat_id
        if carrier.document:
            media, name, mime = carrier.document, carrier.document.file_name or "file", carrier.document.mime_type
        else:
            media = max(carrier.photo, key=lambda p: (p.width * p.height, p.file_size or 0))
            name, mime = f"photo_{media.file_unique_id}.jpg", "image/jpeg"

        def too_big(size: str) -> str:
            return (f"This file is {size}; the bot can receive at most 20 MB. Drop it into workspace\\inbox\\drop on the PC "
                    "(LocalSend or a Google Drive for desktop folder), then send /inbox.")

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
                save_attachment, self.deps.config.inbox, sent_at=carrier.date, message_id=carrier.message_id, name=name,
                data=data)
        except (InboxConflict, OSError) as error:
            reason = str(error) if isinstance(error, InboxConflict) else (error.strerror or type(error).__name__)
            log.error("could not save an attachment of message %s in chat %s: %s", carrier.message_id, chat_id, reason)
            await _send(context.bot, chat_id, f"⚠️ Could not save the file ({reason}).")
            return
        tier = None
        if caption.startswith("/plan "):                      # photos share this path; only the literal prefix counts (M5b §5)
            caption, tier = caption[len("/plan "):].strip(), "T2"
        payload = Ingest(
            inbox_path=saved.inbox_path, file_name=name, size_bytes=saved.size_bytes, sha256=saved.sha256,
            media_type=mime or "image/jpeg", tg_file_unique_id=media.file_unique_id, caption=caption,
            tier=tier, reply_to=self._ref(message))
        inserted = await self.deps.store.insert_command(
            "ingest", payload.model_dump(mode="json"), actor=f"telegram:{message.from_user.id}", run_id=None,
            dedupe_key=f"tg:{chat_id}:{message.message_id}")
        if not inserted:
            return
        reply = f"📥 Saved to the inbox: {saved.inbox_path} ({fmt_bytes(saved.size_bytes)}, sha256 {saved.sha256[:12]}…)."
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
                           ("ask", handlers.ask), ("task", handlers.task), ("plan", handlers.plan), ("inbox", handlers.inbox),
                           ("status", handlers.status), ("runs", handlers.runs),
                           ("cancel", handlers.cancel), ("continue", handlers.continue_),
                           *team.commands(deps.config),                    # /team (M7 §9.4)
                           *menu.commands(deps.config)):                   # /logout and /upload (M7 §8.7)
        app.add_handler(CommandHandler(name, callback))
    app.add_handler(MessageHandler(filters.COMMAND, handlers.unknown))
    app.add_handler(CallbackQueryHandler(handlers.callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.text))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.PHOTO, handlers.attachment))
    app.add_handler(MessageHandler(filters.ALL, handlers.other))
    app.add_error_handler(handlers.error)
