"""
bot.py — Telegram PDF Book Bot (Clean & Concise UX Version)
Run: python bot.py
"""

import os
import re
import logging
import asyncio
import threading
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.constants import ParseMode, ChatAction
from telegram.error import TelegramError

import scraper

# ── Setup & Logging ───────────────────────────────────────────────────────────
load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN not set in .env")

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TELEGRAM_MAX_BYTES = 50 * 1024 * 1024   # 50 MB limit
PAGE_SIZE = 5

# Persistent Bottom Menu Buttons
MAIN_MENU = ReplyKeyboardMarkup(
    [
        ["🔍 Search Book", "ℹ️ Help"],
        ["🛑 Stop Download", "🔄 Restart Bot"],
    ],
    resize_keyboard=True,
    is_persistent=True,
)

# Registries & Session Caches
_active_user_tasks: dict[int, asyncio.Task] = {}
_search_sessions: dict[int, dict] = {}
_book_cache: dict[str, dict] = {}


# ── Health Check Server for Render / Koyeb Free Tier ──────────────────────────
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot is active")

    def log_message(self, format, *args):
        pass


def start_health_check_server() -> None:
    port = int(os.getenv("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info("🌐 Health-check server listening on port %d", port)
    server.serve_forever()


# ── Helpers ───────────────────────────────────────────────────────────────────
def esc(text: str) -> str:
    """Escape special characters for Telegram MarkdownV2."""
    special = r"\_*[]()~`>#+-=|{}.!"
    return "".join(f"\\{c}" if c in special else c for c in str(text))


def trunc(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def progress_bar(pct: int) -> str:
    filled = max(0, min(10, int(pct / 10)))
    return f"`[{'█' * filled}{'░' * (10 - filled)}] {pct}%`"


def _cancel_active_task(user_id: int) -> bool:
    task = _active_user_tasks.get(user_id)
    if task and not task.done():
        task.cancel()
        _active_user_tasks.pop(user_id, None)
        return True
    return False


WEBAPP_URL = "https://bekmurodcooks-droid.github.io/telegram-book-bot/webapp/"

# ── Command & Menu Handlers ───────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _cancel_active_task(user_id)

    msg = (
        "📚 *PDF Book Bot*\n\n"
        "Send any book title or author to search for PDFs, or open our *Mini App* below\\!\n\n"
        "*Quick Commands:*\n"
        "• `/search <title>` — Search books\n"
        "• `/stop` — Abort active download\n"
        "• `/restart` — Reset session"
    )

    open_app_kbd = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Open PDF Book Store App", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])

    await update.message.reply_text(
        msg, parse_mode=ParseMode.MARKDOWN_V2, reply_markup=open_app_kbd
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_start(update, context)


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    was_cancelled = _cancel_active_task(user_id)
    _search_sessions.pop(user_id, None)

    text = "🛑 *Download stopped\\.*" if was_cancelled else "ℹ️ No download currently running\\."
    await update.message.reply_text(
        text, parse_mode=ParseMode.MARKDOWN_V2, reply_markup=MAIN_MENU
    )


async def cmd_restart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _cancel_active_task(user_id)
    _search_sessions.pop(user_id, None)
    await update.message.reply_text(
        "🔄 *Session reset\\.*", parse_mode=ParseMode.MARKDOWN_V2, reply_markup=MAIN_MENU
    )
    await cmd_start(update, context)


# ── Search & Pagination ───────────────────────────────────────────────────────
async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip() if context.args else ""
    if not query:
        await update.message.reply_text(
            "⚠️ Please enter a title or author name\\.\n\nExample: `/search clean code`",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=MAIN_MENU,
        )
        return

    # Handle greetings / non-book queries instantly
    clean_q = query.lower().strip()
    if clean_q in ("hi", "hello", "heloo", "hey", "test", "start", "yo", "hallo") or len(clean_q) < 3:
        await update.message.reply_text(
            "👋 *Hi\\!* Send any book title or author name to search for PDFs\\.\n\n"
            "Example: `/search atomic habits`",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=MAIN_MENU,
        )
        return

    user_id = update.effective_user.id
    _cancel_active_task(user_id)

    status_msg = await update.message.reply_text(
        f"🔍 Searching for *{esc(query)}*…",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=MAIN_MENU,
    )

    try:
        books = await asyncio.wait_for(
            asyncio.get_event_loop().run_in_executor(
                None, scraper.search_books, query, 25
            ),
            timeout=10.0,
        )
    except asyncio.TimeoutError:
        await status_msg.edit_text(
            f"⏱️ Search timed out for *{esc(query)}*\\. Please try again\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    if not books:
        await status_msg.edit_text(
            f"⚠️ No PDF found for *{esc(query)}*\\.\n\nTry a different title or author\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    _search_sessions[user_id] = {
        "query": query,
        "results": books,
        "page": 0,
        "msg_id": status_msg.message_id,
    }

    await _render_search_results(status_msg, user_id, page=0)


async def _render_search_results(status_msg, user_id: int, page: int = 0) -> None:
    session = _search_sessions.get(user_id)
    if not session:
        return

    query = session["query"]
    books = session["results"]
    total = len(books)

    start_idx = page * PAGE_SIZE
    end_idx = min(start_idx + PAGE_SIZE, total)
    page_books = books[start_idx:end_idx]

    keyboard = []
    for i, book in enumerate(page_books, start=start_idx):
        key = f"dl:{user_id}:{i}"
        _book_cache[key] = book
        size = book.get("size", "")
        badge = f"[{size}]" if size else "[PDF]"
        label = trunc(f"📖 {book['title']}  {badge}", 58)
        keyboard.append([InlineKeyboardButton(label, callback_data=key)])

    total_pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"page:{user_id}:{page-1}"))
    nav_row.append(InlineKeyboardButton(f"📄 {page+1}/{total_pages}", callback_data="noop"))
    if end_idx < total:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"page:{user_id}:{page+1}"))

    if total_pages > 1:
        keyboard.append(nav_row)

    reply_markup = InlineKeyboardMarkup(keyboard)
    await status_msg.edit_text(
        f"📚 *{total} PDFs found for* *{esc(query)}*\\:",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=reply_markup,
    )


# ── Inline Callbacks ──────────────────────────────────────────────────────────
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "noop":
        return

    user_id = update.effective_user.id

    if data.startswith("page:"):
        _, uid_str, p_str = data.split(":")
        if int(uid_str) == user_id:
            await _render_search_results(query.message, user_id, page=int(p_str))
        return

    if data.startswith("cancel_dl:"):
        _, uid_str = data.split(":")
        if int(uid_str) == user_id:
            was_cancelled = _cancel_active_task(user_id)
            if was_cancelled:
                await query.edit_message_text(
                    "🛑 *Download cancelled\\.*",
                    parse_mode=ParseMode.MARKDOWN_V2,
                )
        return

    if data.startswith("dl:"):
        book = _book_cache.get(data)
        if not book:
            await query.edit_message_text(
                "⚠️ Session expired\\. Please search again\\.",
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        task = asyncio.create_task(_process_download(query, context, user_id, book, data))
        _active_user_tasks[user_id] = task
        return


# ── Managed Download Worker ───────────────────────────────────────────────────
async def _process_download(query, context: ContextTypes.DEFAULT_TYPE, user_id: int, book: dict, callback_key: str) -> None:
    title   = book["title"]
    ads_url = book["ads_url"]

    cancel_btn = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_dl:{user_id}")]
    ])

    await query.edit_message_text(
        f"📥 *Downloading* *{esc(title)}*\n{progress_bar(10)}",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=cancel_btn,
    )

    loop = asyncio.get_running_loop()

    def progress_cb(percent: int, stage_text: str):
        asyncio.run_coroutine_threadsafe(
            _update_download_progress(query, title, percent, user_id), loop
        )

    try:
        result = await loop.run_in_executor(
            None, scraper.download_book, ads_url, progress_cb
        )

        if result is None:
            await _show_error_with_retry(query, user_id, title, callback_key, "Download server timed out.")
            return

        tmp_path, filename = result
        file_size = Path(tmp_path).stat().st_size

        if file_size > TELEGRAM_MAX_BYTES:
            size_mb = file_size / (1024 * 1024)
            os.unlink(tmp_path)
            await query.edit_message_text(
                f"⚠️ *{esc(title)}* is too large \\({size_mb:.1f} MB — 50 MB limit\\)\\.",
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        await query.edit_message_text(
            f"📤 *Uploading* *{esc(title)}*…",
            parse_mode=ParseMode.MARKDOWN_V2,
        )

        await context.bot.send_chat_action(
            chat_id=query.message.chat_id, action=ChatAction.UPLOAD_DOCUMENT
        )

        author = book.get("author", "Unknown")
        lang = book.get("language", "")
        year = book.get("year", "")
        meta_parts = [p for p in [author, year, lang] if p and p != "Unknown"]
        meta_str = " • ".join(meta_parts)

        caption = f"📚 *{esc(title)}*\n_{esc(meta_str)}_" if meta_str else f"📚 *{esc(title)}*"

        with open(tmp_path, "rb") as f:
            await context.bot.send_document(
                chat_id=query.message.chat_id,
                document=f,
                filename=filename,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN_V2,
            )

        await query.edit_message_text(
            f"✅ *{esc(title)}* sent\\! 📖",
            parse_mode=ParseMode.MARKDOWN_V2,
        )

        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    except asyncio.CancelledError:
        logger.info("Download task cancelled for user %d", user_id)
    except TelegramError as exc:
        logger.error("Send failed: %s", exc)
        await _show_error_with_retry(query, user_id, title, callback_key, str(exc))
    finally:
        _active_user_tasks.pop(user_id, None)


async def _update_download_progress(query, title: str, percent: int, user_id: int):
    try:
        cancel_btn = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_dl:{user_id}")]
        ])
        await query.edit_message_text(
            f"📥 *Downloading* *{esc(title)}*\n{progress_bar(percent)}",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=cancel_btn,
        )
    except Exception:
        pass


async def _show_error_with_retry(query, user_id: int, title: str, callback_key: str, error_text: str):
    retry_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Retry Download", callback_data=callback_key)],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_dl:{user_id}")]
    ])
    await query.edit_message_text(
        f"❌ *Download Failed*\n_{esc(error_text)}_\n\nTap below to retry\\.",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=retry_keyboard,
    )


# ── Persistent Keyboard Button Router ─────────────────────────────────────────
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text.strip()
    if not text:
        return

    # Handle persistent reply keyboard button taps
    if text == "🔍 Search Book":
        await update.message.reply_text(
            "🔎 Send any book title or author name to search\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=MAIN_MENU,
        )
        return
    elif text in ("ℹ️ Help", "help"):
        await cmd_start(update, context)
        return
    elif text in ("🛑 Stop Download", "stop"):
        await cmd_stop(update, context)
        return
    elif text in ("🔄 Restart Bot", "restart"):
        await cmd_restart(update, context)
        return

    # Any other text treated as search query
    context.args = text.split()
    await cmd_search(update, context)


# ── Web App Data Handler ──────────────────────────────────────────────────────
async def on_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw_data = update.effective_message.web_app_data.data
    user_id = update.effective_user.id
    try:
        import json
        data = json.loads(raw_data)
        title = data.get("title", "Selected Book")
        ads_url = data.get("ads_url")

        if not ads_url:
            await update.message.reply_text("⚠️ Invalid book selected from Mini App.")
            return

        book = {"title": title, "ads_url": ads_url, "extension": data.get("extension", "pdf")}
        status_msg = await update.message.reply_text(
            f"📥 Received Mini App request for *{esc(title)}*…", parse_mode=ParseMode.MARKDOWN_V2
        )

        class QueryWrapper:
            def __init__(self, msg):
                self.message = msg
            async def edit_message_text(self, text, parse_mode=None, reply_markup=None):
                return await self.message.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)

        task = asyncio.create_task(_process_download(QueryWrapper(status_msg), context, user_id, book, "webapp"))
        _active_user_tasks[user_id] = task

    except Exception as exc:
        logger.error("Web App Data processing error: %s", exc)
        await update.message.reply_text("❌ Failed to process Mini App request.")


# ── Main Entrypoint ───────────────────────────────────────────────────────────
def main() -> None:
    threading.Thread(target=start_health_check_server, daemon=True).start()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help",  cmd_help))
    app.add_handler(CommandHandler("stop",  cmd_stop))
    app.add_handler(CommandHandler("cancel", cmd_stop))
    app.add_handler(CommandHandler("restart", cmd_restart))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, on_web_app_data))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    logger.info("🤖 Clean & Concise Bot with WebApp is running. Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
