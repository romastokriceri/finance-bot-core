"""Telegram-бот: фраза або голос → підтвердження → SQLite (+ дзеркало Sheets)."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sys
from dataclasses import asdict
from datetime import date

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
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
from doctor import evaluate
from models import ParsedOp, problems
from nlp_finance import parse_transcript
from present import format_balances, format_missing, format_month, format_preview, format_recent, format_row_short
import voice_pipeline
from voice_pipeline import VoiceError, transcribe_file_id

log = logging.getLogger(__name__)

AWAIT_EDIT = 1
_locks: dict[int, asyncio.Lock] = {}

HELP = (
    "Фінбот. Надішли витрату, дохід або переказ текстом чи голосом.\n"
    "Приклад: «70 євро топливо Туарег, особисті готівка».\n\n"
    "Команди:\n"
    "/balance — баланси\n"
    "/month — цей місяць\n"
    "/month 2026-09 — конкретний місяць\n"
    "/recent — останні\n"
    "/undo — скасувати останню\n"
    "/void 12 — скасувати за номером\n"
    "/edit 12 — виправити за номером\n"
    "/cancel — скинути чернетку"
)


def _allowed(update: Update) -> bool:
    user = update.effective_user
    if user is None or user.id not in config.ALLOWED_USER_IDS:
        if user is not None:
            log.warning("відхилено user_id=%s", user.id)
        return False
    return True


def _voice_chat_ok(update: Update) -> bool:
    if not config.VOICE_CHAT_IDS:
        return True
    chat = update.effective_chat
    return chat is not None and chat.id in config.VOICE_CHAT_IDS


def _lock(user_id: int) -> asyncio.Lock:
    lock = _locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[user_id] = lock
    return lock


def _keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ Записати", callback_data=f"fin:ok:{token}"),
            InlineKeyboardButton("✏️ Змінити", callback_data=f"fin:edit:{token}"),
            InlineKeyboardButton("❌ Скасувати", callback_data=f"fin:no:{token}"),
        ]]
    )


def _remember(context: ContextTypes.DEFAULT_TYPE, token: str, payload: dict) -> None:
    bucket: dict = context.user_data.setdefault("pending", {})
    bucket[token] = payload
    while len(bucket) > 5:
        bucket.pop(next(iter(bucket)))


async def _post_init(app: Application) -> None:
    db.init_db(config.DB_PATH)
    await app.bot.set_my_commands(
        [
            BotCommand("balance", "Баланс рахунків"),
            BotCommand("month", "Звіт за місяць"),
            BotCommand("recent", "Останні операції"),
            BotCommand("undo", "Скасувати останню"),
            BotCommand("void", "Скасувати за номером"),
            BotCommand("edit", "Виправити за номером"),
            BotCommand("cancel", "Скинути чернетку"),
        ]
    )
    log.info("база %s", config.DB_PATH)
    asyncio.create_task(_warm_voice())


async def _warm_voice() -> None:
    try:
        await asyncio.to_thread(voice_pipeline.warmup)
    except VoiceError as exc:
        log.warning("%s", exc)
    except Exception:
        log.exception("не вдалося прогріти голос")


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("помилка обробника", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Щось зламалось. Подивись лог на машині, де запущений бот.")
        except Exception:
            log.exception("не вдалося відповісти про помилку")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    await update.message.reply_text(HELP)


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    totals = await asyncio.to_thread(db.balances, config.DB_PATH)
    await update.message.reply_text(format_balances(totals))


async def cmd_month(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    today = config.today()
    year, month = today.year, today.month
    if context.args:
        raw = context.args[0]
        parts = raw.split("-")
        if len(parts) != 2 or not all(part.isdigit() for part in parts):
            await update.message.reply_text("Формат: /month або /month 2026-09")
            return
        year, month = int(parts[0]), int(parts[1])
        if not 1 <= month <= 12:
            await update.message.reply_text("Місяць має бути від 01 до 12.")
            return
    summary = await asyncio.to_thread(db.month_summary, config.DB_PATH, year, month)
    await update.message.reply_text(format_month(year, month, summary))


async def cmd_recent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    rows = await asyncio.to_thread(db.recent_confirmed, config.DB_PATH, 8)
    await update.message.reply_text(format_recent(rows))


async def cmd_last(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None:
        return
    row = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
    await update.message.reply_text("Поки порожньо." if row is None else format_row_short(row))


async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.effective_user is None or update.message is None:
        return
    async with _lock(update.effective_user.id):
        row = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
        if row is None:
            await update.message.reply_text("Немає що скасовувати.")
            return
        await _void_and_reply(update.message, int(row["id"]))


async def cmd_void(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.effective_user is None or update.message is None:
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Формат: /void 12")
        return
    async with _lock(update.effective_user.id):
        await _void_and_reply(update.message, int(context.args[0]))


async def _void_and_reply(message, op_id: int) -> None:
    result = await asyncio.to_thread(db.void_operation, config.DB_PATH, op_id)
    if result == "missing":
        await message.reply_text(f"Немає операції #{op_id}.")
        return
    if result == "already":
        await message.reply_text(f"#{op_id} вже скасована.")
        return
    warning = await _mirror_status(op_id, "void")
    await message.reply_text(f"Скасовано #{op_id}.{warning}")


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update):
        return ConversationHandler.END
    context.user_data["pending"] = {}
    context.user_data.pop("edit_target_id", None)
    if update.message:
        await update.message.reply_text("Скасовано.")
    return ConversationHandler.END


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None:
        return ConversationHandler.END
    if context.args:
        if not context.args[0].isdigit():
            await update.message.reply_text("Формат: /edit 12")
            return ConversationHandler.END
        op_id = int(context.args[0])
    else:
        last = await asyncio.to_thread(db.last_confirmed, config.DB_PATH)
        if last is None:
            await update.message.reply_text("Немає операцій.")
            return ConversationHandler.END
        op_id = int(last["id"])
    row = await asyncio.to_thread(db.get_operation, config.DB_PATH, op_id)
    if row is None or row["status"] != "confirmed":
        await update.message.reply_text(f"Немає активної операції #{op_id}.")
        return ConversationHandler.END
    context.user_data["edit_target_id"] = op_id
    await update.message.reply_text(
        f"Виправлення #{op_id}. Надішли нову фразу.\n{format_row_short(row)}"
    )
    return AWAIT_EDIT


async def cb_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    if not _allowed(update):
        await query.answer()
        return ConversationHandler.END
    await query.answer()
    token = (query.data or "").split(":")[-1]
    pending: dict = context.user_data.get("pending", {})
    payload = pending.get(token)
    if payload:
        context.user_data["edit_target_id"] = payload.get("edit_target_id")
        pending.pop(token, None)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        log.debug("клавіатуру вже знято", exc_info=True)
    if query.message:
        await query.message.reply_text("Надішли виправлену фразу.")
    return AWAIT_EDIT


async def on_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None or update.effective_user is None:
        return ConversationHandler.END
    async with _lock(update.effective_user.id):
        shown = await _propose(update.message, context, update.message.text or "", editing=True)
    return ConversationHandler.END if shown else AWAIT_EDIT


async def on_edit_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not _allowed(update) or update.message is None or update.message.voice is None or update.effective_user is None:
        return ConversationHandler.END
    if not _voice_chat_ok(update):
        return AWAIT_EDIT
    async with _lock(update.effective_user.id):
        text = await _hear(update, context)
        if text is None:
            return AWAIT_EDIT
        shown = await _propose(update.message, context, text, editing=True)
    return ConversationHandler.END if shown else AWAIT_EDIT


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None or update.effective_user is None:
        return
    text = (update.message.text or "").strip()
    if not text:
        return
    async with _lock(update.effective_user.id):
        context.user_data.pop("edit_target_id", None)
        await _propose(update.message, context, text, editing=False)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _allowed(update) or update.message is None or update.message.voice is None or update.effective_user is None:
        return
    if not _voice_chat_ok(update):
        await update.message.reply_text("Голос у цьому чаті вимкнено. Надішли текст або зміни VOICE_CHAT_IDS.")
        return
    async with _lock(update.effective_user.id):
        context.user_data.pop("edit_target_id", None)
        text = await _hear(update, context)
        if text is None:
            return
        await _propose(update.message, context, text, editing=False)


async def _hear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str | None:
    assert update.message is not None and update.message.voice is not None
    status = await update.message.reply_text("⏳ Розпізнаю…")
    try:
        text = await transcribe_file_id(context.bot, update.message.voice.file_id)
    except VoiceError as exc:
        await status.edit_text(str(exc))
        return None
    except Exception:
        log.exception("голос")
        await status.edit_text("Не вдалося розпізнати голос. Спробуй ще раз або напиши текстом.")
        return None
    if not text:
        await status.edit_text("Нічого не почув. Повтори або напиши текстом.")
        return None
    await status.edit_text(f"🗣 {text[:500]}")
    return text


async def _propose(message, context: ContextTypes.DEFAULT_TYPE, text: str, *, editing: bool) -> bool:
    today = config.today()
    op = await asyncio.to_thread(parse_transcript, text, today)
    gaps = problems(op)
    target = context.user_data.get("edit_target_id") if editing else None
    if gaps:
        await message.reply_text(format_missing(op.raw_transcript or text, gaps))
        return False
    token = secrets.token_hex(4)
    _remember(
        context,
        token,
        {"op": _pack(op), "edit_target_id": target},
    )
    await message.reply_text(
        format_preview(op, today=today, edit_id=target if editing else None),
        reply_markup=_keyboard(token),
    )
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
    token = (query.data or "").split(":")[-1]
    async with _lock(update.effective_user.id):
        pending: dict = context.user_data.get("pending", {})
        payload = pending.get(token)
        if not payload:
            await query.answer("Застаріло, надішли фразу ще раз.", show_alert=True)
            return
        await query.answer()
        op = _unpack(payload["op"])
        gaps = problems(op)
        if gaps:
            await query.edit_message_text(format_missing(op.raw_transcript, gaps))
            pending.pop(token, None)
            return
        edit_id = payload.get("edit_target_id")
        try:
            if edit_id:
                result = await asyncio.to_thread(db.update_operation, config.DB_PATH, int(edit_id), op.to_db())
                if result != "ok":
                    await query.edit_message_text(
                        "Немає активної операції для виправлення." if result == "missing" else f"#{edit_id} скасована. Надішли її заново."
                    )
                    pending.pop(token, None)
                    return
                saved = await asyncio.to_thread(db.get_operation, config.DB_PATH, int(edit_id))
                verb = f"Оновлено #{edit_id}"
            else:
                saved = await asyncio.to_thread(db.add_operation, config.DB_PATH, op.to_db())
                verb = f"Записано #{saved['id']}"
        except Exception:
            log.exception("запис")
            await query.edit_message_text("Не зберіг. Глянь лог на машині.")
            return
        pending.pop(token, None)
        if context.user_data.get("edit_target_id") == edit_id:
            context.user_data.pop("edit_target_id", None)
        warning = ""
        if saved is not None:
            warning = await _mirror_upsert(saved)
        text = verb + "\n" + format_preview(op, today=config.today()) + warning
        await query.edit_message_text(text)


async def cb_no(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update):
        await query.answer()
        return
    await query.answer()
    token = (query.data or "").split(":")[-1]
    pending: dict = context.user_data.setdefault("pending", {})
    pending.pop(token, None)
    context.user_data.pop("edit_target_id", None)
    await query.edit_message_text("Скасовано.")


async def _mirror_upsert(saved: dict) -> str:
    if not config.sheets_enabled():
        return ""
    try:
        await asyncio.to_thread(sheets_mirror.mirror_upsert, saved)
    except Exception:
        log.exception("sheets upsert")
        return "\n⚠️ У таблицю не записалось. У базі операція є."
    return ""


async def _mirror_status(op_id: int, status: str) -> str:
    if not config.sheets_enabled():
        return ""
    try:
        await asyncio.to_thread(sheets_mirror.mirror_status, op_id, status)
    except Exception:
        log.exception("sheets status")
        return " У таблиці статус не оновився."
    return ""


def build_app(token: str) -> Application:
    app = (
        Application.builder()
        .token(token)
        .concurrent_updates(True)
        .post_init(_post_init)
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
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("month", cmd_month))
    app.add_handler(CommandHandler("recent", cmd_recent))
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
    if not config.ALLOWED_USER_IDS:
        errors.append("Немає ALLOWED_USER_IDS. Порожній список = бот нікому не відповідає.")
    if errors:
        print("\n".join(errors))
        print("Детальніше: python bot.py --check")
        return 1
    app = build_app(config.TELEGRAM_BOT_TOKEN)
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
