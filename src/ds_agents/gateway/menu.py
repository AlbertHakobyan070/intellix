"""The console's menu button and the chat commands `/logout` and `/upload` (docs/contracts/M7.md §8.5, §8.7, §2.5, §6.3).

Contract:
- `install(bot, owner_id, console_url, run, counters)` is the gateway's call at every start, after `set_my_commands` and under
  the same outage wrapper (`run` is `_Outage.run` with its stop event bound): the owner's chat gets
  `MenuButtonWebApp(text="DS Agents", web_app=WebAppInfo(url=console_url + "/"))`, or `MenuButtonDefault()` with no
  `console_url`, which clears a stale console button. Per chat, never global. It returns False only when a stop arrived while
  the wrapper waited. A refusal the wrapper does not wait out is not fatal: it is logged at warning, sent as one DM ("Could
  not set the console button: <reason>") and counted as `menu_button_failed` in `counters`, which the heartbeat's detail
  carries. The reason holds neither the bot token nor the console's URL. A refused token propagates, as for every startup call.
- `/logout` (§2.5): one transaction whose first statement is §2.4 step 5's advisory lock (FC-7), then the update of the
  owner's live sessions and, when that updated no row, the update that marks the owner's newest row (S2-5). Both set
  `revoked_at = greatest(now(), to_timestamp(<the message's own date>))`: Telegram's clock, the one `auth_date` uses (C3-3).
  The reply is "Signed out of <n> console sessions.", n the first statement's row count.
- `/upload` (F2-11): with `console_url` set, one `web_app` button to `/upload?project=<projects.default>`; without it, the
  console is named as not set up. The reply names no number: the cap is the api's, which the gateway does not receive.
- `deep_link(console_url, route)` is §6.3's builder.
- `commands(config)` gives `handlers.register` each command's name and PTB callback; only the owner's private chat reaches
  them (the access handler, M2a §9.3). Both run as the gateway's role (0004 and 0070 grant what they read and update).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import quote

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    MenuButton,
    MenuButtonDefault,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from telegram.error import InvalidToken, TelegramError
from telegram.ext import ContextTypes

from ds_agents.db.pool import connect, conninfo_from_env
from ds_agents.gateway.config import GatewayConfig
from ds_agents.payloads import cut_chars
from ds_agents.redact import scrub_text

__all__ = ["SQL_LOCK", "SQL_LOGOUT_LIVE", "SQL_LOGOUT_MARK", "button", "commands", "deep_link", "install", "logout", "upload"]

log = logging.getLogger("ds_agents.gateway")

BUTTON_TEXT = "DS Agents"
COUNTER = "menu_button_failed"
NOT_SET_UP = "The console is not set up (DS_WEBAPP_PUBLIC_URL)."
UPLOAD_TEXT = "Send a large file through the console (its size limit is shown there):"
UPLOAD_BUTTON = "Open in console"
NO_DEFAULT_PROJECT = "⚠️ The setting projects.default is not set to a project id."
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

# §2.4 step 5's lock, the statement `api/auth.py` runs first (its SQL_LOCK; the tests hold the two equal): a `/logout` either
# commits before a sign-in reads its mark or waits for that sign-in's insert and revokes it too (FC-7).
SQL_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('dsa:sessions', 0))"
_SQL_SET = "UPDATE core.sessions SET revoked = true, revoked_at = greatest(now(), to_timestamp(%(date)s)) "
SQL_LOGOUT_LIVE = _SQL_SET + "WHERE user_id = %(owner)s AND NOT revoked AND expires_at > now()"
SQL_LOGOUT_MARK = _SQL_SET + ("WHERE user_id = %(owner)s AND created_at = "
                              "(SELECT max(created_at) FROM core.sessions WHERE user_id = %(owner)s)")
_SQL_DEFAULT_PROJECT = "SELECT value FROM core.settings WHERE key = 'projects.default'"


def deep_link(console_url: str, route: str) -> str:
    """§6.3's deep-link builder: the console reads the route from the query's `r`."""
    return console_url + "/?r=" + quote(route, safe="")


# --- the menu button (§8.5) -----------------------------------------------------------------------------------------------


def button(console_url: str | None) -> MenuButton:
    if console_url is None:
        return MenuButtonDefault()
    return MenuButtonWebApp(text=BUTTON_TEXT, web_app=WebAppInfo(url=console_url + "/"))


def _reason(error: TelegramError, bot: Bot, console_url: str | None) -> str:
    """The error's class and Telegram's text, without the bot token and without the console's URL.

    Both are removed whatever their letter case: python-telegram-bot capitalizes a `BadRequest`'s text, which lower-cases
    the rest of it, so an echoed token or URL arrives here in another case than the configured one. The token's secret half
    goes too (a request path with its colon percent-encoded), and so does the console's host without its scheme."""
    text = f"{type(error).__name__}: {error.message}"
    parts = [(bot.token, "[redacted:DSA_TELEGRAM_BOT_TOKEN]"), (bot.token.partition(":")[2], "[redacted:DSA_TELEGRAM_BOT_TOKEN]")]
    if console_url is not None:
        # the host as written (`https://<host>`, config.py:71); never urlsplit, which raises on a stray "[" the config allows
        parts += [(console_url, "[console url]"), (console_url.partition("://")[2].partition("/")[0], "[console url]")]
    for part, marker in parts:                           # whole forms first; an empty part would match everywhere
        if part:
            text = re.sub(re.escape(part), lambda _, m=marker: m, text, flags=re.IGNORECASE)
    text = scrub_text(text, secrets={"DSA_TELEGRAM_BOT_TOKEN": bot.token})
    return cut_chars(text, 300)


async def install(bot: Bot, owner_id: int, console_url: str | None,
                  run: Callable[[Callable[[], Awaitable[object]]], Awaitable[bool]], counters: dict[str, int]) -> bool:
    """Set the owner's chat menu button under the outage wrapper; False when a stop arrived while it waited."""
    try:
        return await run(lambda: bot.set_chat_menu_button(chat_id=owner_id, menu_button=button(console_url)))
    except InvalidToken:
        raise
    except TelegramError as error:
        reason = _reason(error, bot, console_url)
    log.warning("could not set the console button: %s", reason)
    counters[COUNTER] = counters.get(COUNTER, 0) + 1
    try:
        await bot.send_message(owner_id, f"Could not set the console button: {reason}", link_preview_options=_NO_PREVIEW)
    except TelegramError as error:                       # counted and logged above: the gateway starts whatever happens here
        log.error("could not send the console button's failure: %s", type(error).__name__)
    return True


# --- the chat commands (§8.7) ---------------------------------------------------------------------------------------------

# ponytail: one short connection per command (both are rare, and a `/logout` that waits for the sessions lock holds none of
# the pool's four). `Deps` carries no pool and is not this package's to change; pass the pool when a frequent command needs it.


async def logout(config: GatewayConfig, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    params = {"owner": config.owner_id, "date": message.date.timestamp()}          # Telegram's clock (C3-3)
    conn = await connect(conninfo_from_env("DSA_DB_URL"), application_name="dsa-gateway-logout")
    async with conn:                                     # one transaction: committed on exit, rolled back on an error
        await conn.execute(SQL_LOCK)                     # the first statement (FC-7)
        done = (await conn.execute(SQL_LOGOUT_LIVE, params)).rowcount
        if done == 0:
            await conn.execute(SQL_LOGOUT_MARK, params)  # the mark lands whenever the owner has ever signed in (S2-5)
    log.info("logout: %s console sessions revoked", done)
    await context.bot.send_message(message.chat_id, f"Signed out of {done} console sessions.", link_preview_options=_NO_PREVIEW)


async def upload(config: GatewayConfig, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if config.console_url is None:
        await context.bot.send_message(chat_id, NOT_SET_UP, link_preview_options=_NO_PREVIEW)
        return
    conn = await connect(conninfo_from_env("DSA_DB_URL"), autocommit=True, application_name="dsa-gateway-upload")
    async with conn:
        row = await (await conn.execute(_SQL_DEFAULT_PROJECT)).fetchone()
    if row is None or not isinstance(row[0], str) or not row[0]:
        log.error("upload: the setting projects.default is not set to a project id")
        await context.bot.send_message(chat_id, NO_DEFAULT_PROJECT, link_preview_options=_NO_PREVIEW)
        return
    url = deep_link(config.console_url, "/upload?project=" + quote(row[0], safe=""))
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(UPLOAD_BUTTON, web_app=WebAppInfo(url=url))]])
    await context.bot.send_message(chat_id, UPLOAD_TEXT, reply_markup=markup, link_preview_options=_NO_PREVIEW)


def commands(config: GatewayConfig) -> tuple[tuple[str, Callable[..., Awaitable[None]]], ...]:
    """Each command's name and its PTB callback, for `handlers.register`."""
    return (("logout", partial(logout, config)), ("upload", partial(upload, config)))
