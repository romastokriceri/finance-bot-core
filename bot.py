"""Telegram-бот: фраза або голос → підтвердження → SQLite (+ дзеркало Sheets)."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sys
from dataclasses import asdict
from datetime import date, datetime, timezone

from telegram import BotCommand, BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import NetworkError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import config
import db
import sheets_mirror
import sheets_sync
from doctor import evaluate
from i18n import normalize, t
from models import ACCOUNTS, ParsedOp, problems
from nlp_finance import parse_opening, parse_transcript
from present import (
    account_inline,
    format_balances,
    format_missing,
    format_month,
    format_preview,
    format_recent,
    format_report,
    format_review,
    format_row_short,
)
import voice_pipeline
from voice_pipeline import VoiceError, transcribe_file_id

log = logging.getLogger(__name__)

AWAIT_EDIT = 1
_locks: dict[int, asyncio.Lock] = {}
_COMMANDS = (
    "balance", "month", "report", "recent", "review", "sync",
    "undo", "void", "edit", "init", "lang", "cancel",
)
_INIT_ACCOUNT_WORDS = {
    "personal_cash": "особисті готівка",
    "personal_bank": "особисті картка",
    "work_cash": "робочі готівка",
    "work_bank": "робочі картка",
}
_sheets_sync_task: asyncio.Task | None = None


def _customer() -> dict | None:
    try:
        return db.customer(config.DB_PATH)
    except Exception:
        log.exception("не вдалося прочитати замовника")
        return None


def _owner(update: Update) -> bool:
    user = update.effective_user
    return bool(user is not None and config.OWNER_USER_ID and user.id == config.OWNER_USER_ID)


def _is_customer(update: Update) -> bool:
    user = update.effective_user
    row = _customer()
    return bool(user is not None and row is not None and user.id == row["user_id"])


def _allowed(update: Update) -> bool:
    user = update.effective_user
    if user is None or not (_owner(update) or _is_customer(update)):
        if user is not None:
            log.warning("відхилено user_id=%s", user.id)
        return False
    try:
        db.touch_user(config.DB_PATH, user.id, user.username, user.first_name)
    except Exception:
        log.exception("не вдалося запам'ятати user_id=%s", user.id)
    return True


def _lang(update: Update) -> str:
    user = update.effective_user
    if user is None:
        return "ru"
    try:
        return db.user_lang(config.DB_PATH, user.id)
    except Exception:
        log.exception("не вдалося прочитати мову user_id=%s", user.id)
        return "ru"


async def _debug(context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    owner = config.OWNER_USER_ID
    if not owner or not text:
        return
    try:
        await context.bot.send_message(chat_id=owner, text=text[:4000])
    except Exception:
        log.exception("дебаг власнику")


async def _notify_owner(
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    user=None,
    chat=None,
) -> None:
    """Mirror customer-facing finance events to the owner's private chat."""
    owner = config.OWNER_USER_ID
    if not owner or not text or (user is not None and user.id == owner):
        return
    label = " ".join(
        part
        for part in (
            getattr(user, "first_name", None),
            f"@{user.username}" if getattr(user, "username", None) else None,
        )
        if part
    ) or "без імені"
    chat_id = getattr(chat, "id", None)
    header = f"👤 Замовник {label} (user_id={getattr(user, 'id', '?')}, chat_id={chat_id or '?'})"
    try:
        await context.bot.send_message(chat_id=owner, text=f"{header}\n{text[:3800]}")
    except Exception:
        log.exception("дзеркало власнику")


def _commands(lang: str) -> list[BotCommand]:
    return [BotCommand(name, t(lang, f"cmd_{name}")) for name in _COMMANDS]


def _format_users(rows: list[dict], lang: str) -> str:
    if not rows:
        return t(lang, "users_empty")
    lines = [t(lang, "users_head", count=len(rows))]
    for row in rows:
        username = f"@{row['username']}" if row.get("username") else ""
        name = row.get("first_name") or ""
        who = " ".join(part for part in (username, name) if part)
        lines.append(f"{row['user_id']} {who} — {_seen_label(row['last_seen'])}".rstrip())
    return "\n".join(lines)


def _seen_label(raw: str) -> str:
    try:
        stamp = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return raw
    return stamp.astimezone(config.zone()).strftime("%d.%m.%Y %H:%M")


def _voice_chat_ok(update: Update) -> bool:
    chat = update.effective_chat
    if chat is None:
        return False
    row = _customer()
    if row is not None:
        return chat.id == row["chat_id"]
    return chat.id in config.VOICE_CHAT_IDS


def _lock(user_id: int) -> asyncio.Lock:
    lock = _locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[user_id] = lock
    return lock


def _keyboard(token: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton(t(lang, "btn_save"), callback_data=f"fin:ok:{token}"),
            InlineKeyboardButton(t(lang, "btn_edit"), callback_data=f"fin:edit:{token}"),
            InlineKeyboardButton(t(lang, "btn_cancel"), callback_data=f"fin:no:{token}"),
        ]]
    )


def _sheet_keyboard(lang: str) -> InlineKeyboardMarkup | None:
    url = config.sheets_url()
    if not url:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(t(lang, "btn_open_sheet"), url=url)]]
    )


def _lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("Українська", callback_data="fin:lang:uk"),
            InlineKeyboardButton("Русский", callback_data="fin:lang:ru"),
        ]]
    )


def _init_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    account_inline("personal_cash", lang),
                    callback_data="fin:init:personal_cash",
                ),
                InlineKeyboardButton(
                    account_inline("personal_bank", lang),
                    callback_data="fin:init:personal_bank",
                ),
            ],
            [
                InlineKeyboardButton(
                    account_inline("work_cash", lang),
                    callback_data="fin:init:work_cash",
                ),
                InlineKeyboardButton(
                    account_inline("work_bank", lang),
                    callback_data="fin:init:work_bank",
                ),
            ],
            [InlineKeyboardButton(t(lang, "btn_cancel"), callback_data="fin:init:cancel")],
        ]
    )


async def _remember(
    context: ContextTypes.DEFAULT_TYPE,
    token: str,
    payload: dict,
    *,
    user_id: int,
    chat_id: int,
) -> None:
    await asyncio.to_thread(
        db.save_draft,
        config.DB_PATH,
        token,
        user_id,
        chat_id,
        payload,
    )
    context.user_data["active_token"] = token


async def _claim_message(update: Update, kind: str) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None or message.message_id is None:
        return True
    return await asyncio.to_thread(
        db.claim_message,
        config.DB_PATH,
        chat.id,
        message.message_id,
        kind,
    )


async def _post_init(app: Application) -> None:
    global _sheets_sync_task
    db.init_db(config.DB_PATH)
    await app.bot.set_my_commands(_commands("ru"))
    log.info("база %s", config.DB_PATH)
    asyncio.create_task(_warm_voice())
    if config.sheets_enabled():
        _sheets_sync_task = asyncio.create_task(_sync_sheets_loop())


async def _post_shutdown(app: Application) -> None:
    global _sheets_sync_task
    if _sheets_sync_task is None:
        return
    _sheets_sync_task.cancel()
    try:
        await _sheets_sync_task
    except asyncio.CancelledError:
        pass
    _sheets_sync_task = None


async def _sync_sheets_loop() -> None:
    while True:
        try:
            result = await asyncio.to_thread(sheets_sync.sync_once, config.DB_PATH)
            if result.changed or result.errors:
                log.info("синхронізація Sheets: %s", result.summary().replace("\n", " | "))
        except Exception:
            log.exception("фонова синхронізація Sheets не вдалася")
        await asyncio.sleep(config.SHEETS_SYNC_INTERVAL_SECONDS)


async def _warm_voice() -> None:
    if config.WHISPER_WARMUP == "auto" and config.OMNIROUTERS_API_KEY and config.OMNIROUTERS_AUDIO_MODEL:
        log.info("локальний Whisper лишається lazy fallback: основний шлях OmniRouter audio")
        return
    if config.WHISPER_WARMUP in {"0", "false", "no", "off"}:
        log.info("прогрів локального Whisper вимкнено")
        return
    try:
        await asyncio.to_thread(voice_pipeline.warmup)
    except VoiceError as exc:
        log.warning("%s", exc)
    except Exception:
        log.exception("не вдалося прогріти голос")


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    # Polling already retries transient Telegram/network failures. Do not send
    # the same failure back through Telegram or print a full traceback each time.
    if isinstance(error, NetworkError):
        log.warning("Telegram API тимчасово недоступний: %s", error)
        return
    log.exception("помилка обробника", exc_info=error)
    if isinstance(update, Update):
        await _debug(context, f"помилка\n{context.error}")
        if update.effective_message:
            try:
                await update.effective_message.reply_text(t(_lang(update), "crash"))
            except Exception:
                log.exception("не вдалося відповісти про помилку")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message
    chat = update.effective_chat
    if user is None or message is None or chat is None:
        return
    if _owner(update):
        if not _allowed(update):
            return
        lang = _lang(update)
        await _sync_commands(context, update, lang)
        await message.reply_text(t(lang, "help"))
        return
    state = await asyncio.to_thread(
        db.bind_customer,
        config.DB_PATH,
        user.id,
        chat.id,
        user.username,
        user.first_name,
    )
    if state == "taken":
        await _debug(
            context,
            f"чужий /start відхилено\nuser_id={user.id}\nслот вже зайнятий",
        )
        log.warning("відхилено user_id=%s", user.id)
        return
    db.touch_user(config.DB_PATH, user.id, user.username, user.first_name)
    if state == "bound":
        await asyncio.to_thread(db.set_lang, config.DB_PATH, user.id, "ru")
    lang = "ru" if state == "bound" else _lang(update)
    await _sync_commands(context, update, lang)
    await message.reply_text(t(lang, "help"))
async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    await update.message.reply_text(t(_lang(update), "lang_pick"), reply_markup=_lang_keyboard())


async def cb_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update) or update.effective_user is None:
        await query.answer()
        return
    lang = normalize((query.data or "").split(":")[-1])
    await asyncio.to_thread(db.set_lang, config.DB_PATH, update.effective_user.id, lang)
    await query.answer()
    await query.edit_message_text(t(lang, "lang_set"))
    await _sync_commands(context, update, lang)


async def cb_init_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update) or update.effective_user is None:
        await query.answer()
        return
    lang = _lang(update)
    account = (query.data or "").split(":")[-1]
    await query.answer()
    if account == "cancel":
        context.user_data.pop("init_account", None)
        await query.edit_message_text(t(lang, "cancelled"))
        return
    if account not in ACCOUNTS:
        await query.edit_message_text(t(lang, "stale"))
        return
    context.user_data["init_account"] = account
    context.user_data.setdefault("pending", {}).clear()
    context.user_data.pop("active_token", None)
    if update.effective_chat:
        await asyncio.to_thread(db.clear_drafts, config.DB_PATH, update.effective_user.id, update.effective_chat.id)
    await query.edit_message_text(t(lang, "init_enter", account=account_inline(account, lang)))


async def _sync_commands(context: ContextTypes.DEFAULT_TYPE, update: Update, lang: str) -> None:
    chat = update.effective_chat
    if chat is None:
        return
    try:
        await context.bot.set_my_commands(_commands(lang), scope=BotCommandScopeChat(chat.id))
    except Exception:
        log.exception("не вдалося оновити команди чату %s", chat.id)


async def cmd_customer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _owner(update) or update.message is None:
        return
    if context.args and context.args[0] == "reset":
        await asyncio.to_thread(db.clear_customer, config.DB_PATH)
        await update.message.reply_text("Замовника скинуто. Наступний /start стане основним.")
        return
    row = _customer()
    if row is None:
        await update.message.reply_text("Замовника ще немає. Нехай натисне /start за посиланням.")
        return
    nick = f"@{row['username']}" if row["username"] else row["first_name"]
    await update.message.reply_text(
        f"Замовник {row['user_id']} {nick}\nчат голосу {row['chat_id']}"
    )


async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or not _owner(update) or update.message is None:
        return
    lang = _lang(update)
    rows = await asyncio.to_thread(db.list_users, config.DB_PATH)
    await update.message.reply_text(_format_users(rows, lang))


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    totals = await asyncio.to_thread(db.balances, config.DB_PATH)
    await update.message.reply_text(format_balances(totals, lang), reply_markup=_sheet_keyboard(lang))


async def cmd_month(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    today = config.today()
    year, month = today.year, today.month
    if context.args:
        raw = context.args[0]
        parts = raw.split("-")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            await update.message.reply_text(t(lang, "month_format"))
            return
        year, month = int(parts[0]), int(parts[1])
        if not 1 <= month <= 12:
            await update.message.reply_text(t(lang, "month_range"))
            return
    summary = await asyncio.to_thread(db.month_summary, config.DB_PATH, year, month)
    await update.message.reply_text(format_month(year, month, summary, lang), reply_markup=_sheet_keyboard(lang))


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    today = config.today()
    year, month = today.year, today.month
    if context.args:
        raw = context.args[0]
        parts = raw.split("-")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            await update.message.reply_text(t(lang, "month_format"))
            return
        year, month = int(parts[0]), int(parts[1])
        if not 1 <= month <= 12:
            await update.message.reply_text(t(lang, "month_range"))
            return
    report = await asyncio.to_thread(db.month_report, config.DB_PATH, year, month)
    await update.message.reply_text(format_report(year, month, report, lang), reply_markup=_sheet_keyboard(lang))


async def cmd_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    rows = await asyncio.to_thread(db.review_queue, config.DB_PATH, 20)
    await update.message.reply_text(format_review(rows, lang), reply_markup=_sheet_keyboard(lang))


async def cmd_recent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    rows = await asyncio.to_thread(db.recent_confirmed, config.DB_PATH, 8)
    await update.message.reply_text(format_recent(rows, lang), reply_markup=_sheet_keyboard(lang))


async def cmd_sync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    result = await asyncio.to_thread(sheets_sync.sync_once, config.DB_PATH)
    await update.message.reply_text(result.summary())


async def cmd_last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    lang = _lang(update)
    row = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
    await update.message.reply_text(
        t(lang, "empty") if row is None else format_row_short(row, lang),
        reply_markup=_sheet_keyboard(lang),
    )


async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.effective_user is None or update.message is None:
        return
    lang = _lang(update)
    async with _lock(update.effective_user.id):
        row = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
        if row is None:
            await update.message.reply_text(t(lang, "nothing_undo"))
            return
        await _void_and_reply(update.message, int(row["id"]), lang)


async def cmd_void(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.effective_user is None or update.message is None:
        return
    lang = _lang(update)
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(t(lang, "void_format"))
        return
    async with _lock(update.effective_user.id):
        await _void_and_reply(update.message, int(context.args[0]), lang)


async def _void_and_reply(message, op_id: int, lang: str) -> None:
    result = await asyncio.to_thread(db.void_operation, config.DB_PATH, op_id)
    if result == "missing":
        await message.reply_text(t(lang, "missing_op", op_id=op_id))
        return
    if result == "already":
        await message.reply_text(t(lang, "already_void", op_id=op_id))
        return
    warning = await _mirror_status(op_id, "void", lang)
    await message.reply_text(t(lang, "voided", op_id=op_id, warning=warning))


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update):
        return ConversationHandler.END
    context.user_data["pending"] = {}
    context.user_data.pop("active_token", None)
    context.user_data.pop("edit_target_id", None)
    context.user_data.pop("init_account", None)
    if update.effective_chat and update.effective_user:
        await asyncio.to_thread(
            db.clear_drafts,
            config.DB_PATH,
            update.effective_user.id,
            update.effective_chat.id,
        )
    if update.message:
        await update.message.reply_text(t(_lang(update), "cancelled"))
    return ConversationHandler.END


async def cmd_init(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None or update.effective_user is None:
        return
    lang = _lang(update)
    raw = " ".join(context.args).strip()
    if not raw:
        context.user_data.pop("edit_target_id", None)
        context.user_data.pop("init_account", None)
        context.user_data.setdefault("pending", {}).clear()
        context.user_data.pop("active_token", None)
        await asyncio.to_thread(db.clear_drafts, config.DB_PATH, update.effective_user.id, update.effective_chat.id)
        await update.message.reply_text(t(lang, "init_choose"), reply_markup=_init_keyboard(lang))
        return
    async with _lock(update.effective_user.id):
        context.user_data.pop("edit_target_id", None)
        await _propose(
            update.message,
            context,
            raw,
            editing=False,
            lang=lang,
            opening=True,
        )


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None:
        return ConversationHandler.END
    lang = _lang(update)
    if context.args:
        if not context.args[0].isdigit():
            await update.message.reply_text(t(lang, "edit_format"))
            return ConversationHandler.END
        op_id = int(context.args[0])
    else:
        last = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
        if last is None:
            await update.message.reply_text(t(lang, "no_operations"))
            return ConversationHandler.END
        op_id = int(last["id"])
    row = await asyncio.to_thread(db.get_operation, config.DB_PATH, op_id)
    if row is None or row["status"] != "confirmed":
        await update.message.reply_text(t(lang, "no_active", op_id=op_id))
        return ConversationHandler.END
    context.user_data["edit_target_id"] = op_id
    await update.message.reply_text(t(lang, "edit_prompt", op_id=op_id, row=format_row_short(row, lang)))
    return AWAIT_EDIT


async def cb_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    if not _allowed(update):
        await query.answer()
        return ConversationHandler.END
    token = (query.data or "").split(":")[-1]
    user = update.effective_user
    chat = update.effective_chat
    payload = None
    if user is not None and chat is not None:
        payload = await asyncio.to_thread(db.get_draft, config.DB_PATH, token, user.id, chat.id)
    if payload:
        await query.answer()
        context.user_data["edit_target_id"] = payload.get("edit_target_id")
        await asyncio.to_thread(db.delete_draft, config.DB_PATH, token, user.id, chat.id)
    else:
        await query.answer(t(_lang(update), "stale"), show_alert=True)
        return ConversationHandler.END
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        log.debug("клавіатуру вже знято", exc_info=True)
    if query.message:
        await query.message.reply_text(t(_lang(update), "send_fix"))
    return AWAIT_EDIT


async def on_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None or update.effective_user is None:
        return ConversationHandler.END
    if not await _claim_message(update, "edit_text"):
        return ConversationHandler.END
    async with _lock(update.effective_user.id):
        shown = await _propose(update.message, context, update.message.text or "", editing=True, lang=_lang(update))
    return ConversationHandler.END if shown else AWAIT_EDIT


async def on_edit_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None or update.message.voice is None or update.effective_user is None:
        return ConversationHandler.END
    if not await _claim_message(update, "edit_voice"):
        return ConversationHandler.END
    if not _voice_chat_ok(update):
        return AWAIT_EDIT
    lang = _lang(update)
    async with _lock(update.effective_user.id):
        text = await _hear(update, context, lang)
        if text is None:
            return AWAIT_EDIT
        shown = await _propose(update.message, context, text, editing=True, lang=lang)
    return ConversationHandler.END if shown else AWAIT_EDIT


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None or update.effective_user is None:
        return
    if not await _claim_message(update, "text"):
        return
    text = (update.message.text or "").strip()
    if not text:
        return
    async with _lock(update.effective_user.id):
        init_account = context.user_data.get("init_account")
        if init_account in ACCOUNTS:
            shown = await _propose(
                update.message,
                context,
                f"{text} {_INIT_ACCOUNT_WORDS[init_account]}",
                editing=False,
                lang=_lang(update),
                opening=True,
            )
            if shown:
                context.user_data.pop("init_account", None)
            return
        context.user_data.pop("edit_target_id", None)
        await _propose(update.message, context, text, editing=False, lang=_lang(update))


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None or update.message.voice is None or update.effective_user is None:
        return
    if not await _claim_message(update, "voice"):
        return
    lang = _lang(update)
    if not _voice_chat_ok(update):
        key = "voice_owner" if _owner(update) else "voice_off"
        await update.message.reply_text(t(lang, key))
        return
    async with _lock(update.effective_user.id):
        context.user_data.pop("edit_target_id", None)
        text = await _hear(update, context, lang)
        if text is None:
            return
        init_account = context.user_data.get("init_account")
        if init_account in ACCOUNTS:
            shown = await _propose(
                update.message,
                context,
                f"{text} {_INIT_ACCOUNT_WORDS[init_account]}",
                editing=False,
                lang=lang,
                opening=True,
            )
            if shown:
                context.user_data.pop("init_account", None)
            return
        await _propose(update.message, context, text, editing=False, lang=lang)


async def _hear(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str) -> str | None:
    assert update.message is not None and update.message.voice is not None
    status = await update.message.reply_text(t(lang, "hearing"))
    try:
        # UI language and spoken language are independent. Auto-detection avoids
        # forcing Russian transcription when the user speaks Ukrainian, and vice versa.
        text = await transcribe_file_id(context.bot, update.message.voice.file_id, config.WHISPER_LANGUAGE)
    except VoiceError as exc:
        await status.edit_text(str(exc))
        return None
    except Exception:
        log.exception("голос")
        await status.edit_text(t(lang, "hear_fail"))
        return None
    if not text:
        await status.edit_text(t(lang, "hear_empty"))
        return None
    await status.edit_text(f"🗣 {text[:500]}")
    return text


async def _propose(
    message,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    editing: bool,
    lang: str,
    opening: bool = False,
) -> bool:
    context.user_data.setdefault("pending", {}).clear()
    context.user_data.pop("active_token", None)
    if message.chat and message.from_user:
        await asyncio.to_thread(db.clear_drafts, config.DB_PATH, message.from_user.id, message.chat.id)
    today = config.today()
    parser = parse_opening if opening else parse_transcript
    op = await asyncio.to_thread(parser, text, today)
    gaps = problems(op)
    target = context.user_data.get("edit_target_id") if editing else None
    if gaps:
        missing = format_missing(op.raw_transcript or text, gaps, lang)
        await message.reply_text(missing)
        await _notify_owner(context, missing, user=message.from_user, chat=message.chat)
        return False
    token = secrets.token_hex(4)
    await _remember(
        context,
        token,
        {"op": _pack(op), "edit_target_id": target},
        user_id=message.from_user.id,
        chat_id=message.chat.id,
    )
    preview = format_preview(op, today=today, edit_id=target if editing else None, lang=lang)
    await message.reply_text(preview, reply_markup=_keyboard(token, lang))
    await _notify_owner(context, preview, user=message.from_user, chat=message.chat)
    return True


def _pack(op: ParsedOp) -> dict:
    payload = asdict(op)
    if isinstance(payload["occurred_on"], date):
        payload["occurred_on"] = payload["occurred_on"].isoformat()
    return payload


def _unpack(payload: dict) -> ParsedOp:
    data = dict(payload)
    raw_date = data.get("occurred_on")
    if isinstance(raw_date, str):
        data["occurred_on"] = date.fromisoformat(raw_date)
    return ParsedOp(**data)


async def cb_ok(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update) or update.effective_user is None:
        await query.answer()
        return
    lang = _lang(update)
    token = (query.data or "").split(":")[-1]
    async with _lock(update.effective_user.id):
        chat = update.effective_chat
        payload = None
        if chat is not None:
            payload = await asyncio.to_thread(
                db.get_draft,
                config.DB_PATH,
                token,
                update.effective_user.id,
                chat.id,
            )
        if not payload:
            await query.answer(t(lang, "stale"), show_alert=True)
            return
        await query.answer()
        op = _unpack(payload["op"])
        gaps = problems(op)
        if gaps:
            await query.edit_message_text(format_missing(op.raw_transcript, gaps, lang))
            if chat is not None:
                await asyncio.to_thread(db.delete_draft, config.DB_PATH, token, update.effective_user.id, chat.id)
            context.user_data.pop("active_token", None)
            return
        edit_id = payload.get("edit_target_id")
        try:
            if edit_id:
                result = await asyncio.to_thread(db.update_operation, config.DB_PATH, int(edit_id), op.to_db())
                if result != "ok":
                    await query.edit_message_text(
                        t(lang, "no_edit_target") if result == "missing" else t(lang, "edit_voided", edit_id=edit_id)
                    )
                    if chat is not None:
                        await asyncio.to_thread(db.delete_draft, config.DB_PATH, token, update.effective_user.id, chat.id)
                    context.user_data.pop("active_token", None)
                    return
                saved = await asyncio.to_thread(db.get_operation, config.DB_PATH, int(edit_id))
                verb = t(lang, "updated", edit_id=edit_id)
            else:
                saved = await asyncio.to_thread(db.add_operation, config.DB_PATH, op.to_db())
                verb = t(lang, "saved", op_id=saved["id"])
        except Exception:
            log.exception("запис")
            await query.edit_message_text(t(lang, "save_fail"))
            return
        if chat is not None:
            await asyncio.to_thread(db.delete_draft, config.DB_PATH, token, update.effective_user.id, chat.id)
        context.user_data.pop("active_token", None)
        if context.user_data.get("edit_target_id") == edit_id:
            context.user_data.pop("edit_target_id", None)
        warning = ""
        if saved is not None:
            warning = await _mirror_upsert(saved, lang)
        text = verb + "\n" + format_preview(op, today=config.today(), lang=lang) + warning
        await query.edit_message_text(text, reply_markup=_sheet_keyboard(lang))
        await _notify_owner(context, text, user=update.effective_user, chat=update.effective_chat)


async def cb_no(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update):
        await query.answer()
        return
    token = (query.data or "").split(":")[-1]
    user = update.effective_user
    chat = update.effective_chat
    payload = None
    if user is not None and chat is not None:
        payload = await asyncio.to_thread(db.get_draft, config.DB_PATH, token, user.id, chat.id)
    if not payload:
        await query.answer(t(_lang(update), "stale"), show_alert=True)
        return
    await query.answer()
    await asyncio.to_thread(db.delete_draft, config.DB_PATH, token, user.id, chat.id)
    context.user_data.pop("active_token", None)
    context.user_data.pop("edit_target_id", None)
    await query.edit_message_text(t(_lang(update), "cancelled"))


async def _mirror_upsert(saved: dict, lang: str) -> str:
    if not config.sheets_enabled():
        return ""
    try:
        await asyncio.to_thread(sheets_mirror.mirror_upsert, saved)
    except Exception:
        log.exception("sheets upsert")
        return t(lang, "sheet_miss")
    return ""


async def _mirror_status(op_id: int, status: str, lang: str) -> str:
    if not config.sheets_enabled():
        return ""
    try:
        await asyncio.to_thread(sheets_mirror.mirror_status, op_id, status)
    except Exception:
        log.exception("sheets status")
        return t(lang, "sheet_status")
    return ""


def build_app(token: str) -> Application:
    app = (
        Application.builder()
        .token(token)
        .concurrent_updates(True)
        .connection_pool_size(32)
        .pool_timeout(10)
        .connect_timeout(10)
        .read_timeout(30)
        .write_timeout(30)
        .media_write_timeout(60)
        .get_updates_connection_pool_size(8)
        .get_updates_pool_timeout(10)
        .get_updates_connect_timeout(10)
        .get_updates_read_timeout(60)
        .get_updates_write_timeout(30)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    edit_conv = ConversationHandler(
        entry_points=[
            CommandHandler("edit", cmd_edit),
            CallbackQueryHandler(cb_edit, pattern=r"^fin:edit:"),
        ],
        states={
            AWAIT_EDIT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, on_edit_text),
                MessageHandler(filters.VOICE, on_edit_voice),
            ]
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        allow_reentry=True,
        name="edit_op",
    )
    app.add_handler(edit_conv)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CallbackQueryHandler(cb_lang, pattern=r"^fin:lang:"))
    app.add_handler(CallbackQueryHandler(cb_init_account, pattern=r"^fin:init:"))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("customer", cmd_customer))
    app.add_handler(CommandHandler("init", cmd_init))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("month", cmd_month))
    app.add_handler(CommandHandler("report", cmd_report))
    app.add_handler(CommandHandler("recent", cmd_recent))
    app.add_handler(CommandHandler("review", cmd_review))
    app.add_handler(CommandHandler("sync", cmd_sync))
    app.add_handler(CommandHandler("last", cmd_last))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("void", cmd_void))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(cb_ok, pattern=r"^fin:ok:"))
    app.add_handler(CallbackQueryHandler(cb_no, pattern=r"^fin:no:"))
    app.add_handler(MessageHandler(filters.VOICE, on_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(_on_error)
    return app


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        level=logging.INFO,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if "--check" in argv:
        lines, ok = evaluate()
        print("\n".join(lines))
        return 0 if ok else 1
    errors = config.static_errors()
    if not config.TELEGRAM_BOT_TOKEN:
        errors.append("Немає TELEGRAM_BOT_TOKEN. Скопіюй .env.example → .env.")
    if not config.OWNER_USER_ID:
        errors.append("Немає OWNER_USER_ID. Це чат, куди приходить дебаг, і єдиний постійний доступ.")
    if errors:
        print("\n".join(errors))
        print("Детальніше: python bot.py --check")
        # Let supervisor distinguish a broken .env from a runtime crash.
        return 78
    app = build_app(config.TELEGRAM_BOT_TOKEN)
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
