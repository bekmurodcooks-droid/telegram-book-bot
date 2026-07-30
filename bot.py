"""
bot.py — Telegram PDF Book Bot (UX & Psychology Enhanced Version)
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
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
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

TELEGRAM_MAX_BYTES = 50 * 1024 * 1024   # 50 MB Telegram bot file limit
PAGE_SIZE = 5

# ── In-Memory Session & Task Registry ─────────────────────────────────────────
# User Active Tasks: user_id -> asyncio.Task (for cancel/stop)
_active_user_tasks: dict[int, asyncio.Task] = {}

# Search State Cache: user_id -> { "query": str, "results": list, "page": int }
_search_sessions: dict[int, dict] = {}

# Callback Book Cache: "dl:{user_id}:{index}" -> book dict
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


def _cancel_active_task(user_id: int) -> bool:
    """Cancel any active task registered for user_id."""
    task = _active_user_tasks.get(user_id)
    if task and not task.done():
        task.cancel()
        _active_user_tasks.pop(user_id, None)
        return True
    return False


# ── Command Handlers ──────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _cancel_active_task(user_id)

    msg = (
        "📚 *Library Genesis PDF Bot*\n\n"
        "Find and deliver PDF books straight to your chat\\!\n\n"
        "🧠 *User Controls:*\n"
        "• `/search <title or author>` — search for PDF books\n"
        "• `/stop` or `/cancel` — stop any active download\n"
        "• `/restart` — reset your session anytime\n\n"
        "💡 *Tip:* You can also type any book title directly into chat\\."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN_V2)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_start(update, context)


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    was_cancelled = _cancel_active_task(user_id)
    _search_sessions.pop(user_id, None)

    if was_cancelled:
        await update.message.reply_text("🛑 *Active download stopped\\.*", parse_mode=ParseMode.MARKDOWN_V2)
    else:
        await update.message.reply_text("ℹ️ No active download running\\.", parse_mode=ParseMode.MARKDOWN_V2)


async def cmd_restart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _cancel_active_task(user_id)
    _search_sessions.pop(user_id, None)
    await update.message.reply_text("🔄 *Session restarted\\.*", parse_mode=ParseMode.MARKDOWN_V2)
    await cmd_start(update, context)


# ── Search & Pagination Handlers ──────────────────────────────────────────────
async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip() if context.args else ""
    if not query:
        await update.message.reply_text(
            "⚠️ Please provide a search term\\.\n\nExample: `/search atomic habits`",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    user_id = update.effective_user.id
    _cancel_active_task(user_id)

    status_msg = await update.message.reply_text(
        f"🔍 Searching Library Genesis for *{esc(query)}* \\(PDF\\)…",
        parse_mode=ParseMode.MARKDOWN_V2,
    )

    books = await asyncio.get_event_loop().run_in_executor(
        None, scraper.search_books, query, 15
    )

    if not books:
        await status_msg.edit_text(
            f"⚠️ No compatible PDF file found for *{esc(query)}*\\.\n\n"
            "Try searching with a different keyword or author name\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    # Store search session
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
        badge = f"[PDF  {size}]" if size else "[PDF]"
        label = trunc(f"📖 {book['title']} — {book['author']}  {badge}", 64)
        keyboard.append([InlineKeyboardButton(label, callback_data=key)])

    # Pagination navigation row
    total_pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"page:{user_id}:{page-1}"))
    nav_row.append(InlineKeyboardButton(f"📄 {page+1}/{total_pages}", callback_data="noop"))
    if end_idx < total:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"page:{user_id}:{page+1}"))

    if len(nav_row) > 1:
        keyboard.append(nav_row)

    reply_markup = InlineKeyboardMarkup(keyboard)
    await status_msg.edit_text(
        f"✅ Found *{total}* PDF result{'s' if total > 1 else ''} for *{esc(query)}*\\:\n\n"
        "_Tap a title to download the PDF file\\._",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=reply_markup,
    )


# ── Inline Callback Dispatcher ────────────────────────────────────────────────
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "noop":
        return

    user_id = update.effective_user.id

    # ── Page switch
    if data.startswith("page:"):
        _, uid_str, p_str = data.split(":")
        if int(uid_str) == user_id:
            await _render_search_results(query.message, user_id, page=int(p_str))
        return

    # ── Cancel active download
    if data.startswith("cancel_dl:"):
        _, uid_str = data.split(":")
        if int(uid_str) == user_id:
            was_cancelled = _cancel_active_task(user_id)
            if was_cancelled:
                await query.edit_message_text(
                    "🛑 *Download cancelled by user\\.*",
                    parse_mode=ParseMode.MARKDOWN_V2,
                )
        return

    # ── Trigger Download
    if data.startswith("dl:"):
        book = _book_cache.get(data)
        if not book:
            await query.edit_message_text(
                "⚠️ Session expired\\. Please search again\\.",
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        # Start download as a tracked task for cancel/stop support
        task = asyncio.create_task(_process_download(query, context, user_id, book, data))
        _active_user_tasks[user_id] = task
        return


# ── Managed Download Worker Process ───────────────────────────────────────────
async def _process_download(query, context: ContextTypes.DEFAULT_TYPE, user_id: int, book: dict, callback_key: str) -> None:
    title   = book["title"]
    ads_url = book["ads_url"]

    # Initial status message with Cancel button
    cancel_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancel Download", callback_data=f"cancel_dl:{user_id}")]
    ])

    await query.edit_message_text(
        f"📥 *[1/3]* Fetching link for *{esc(title)}*…",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=cancel_keyboard,
    )

    loop = asyncio.get_running_loop()

    def progress_cb(percent: int, stage_text: str):
        # Update progress text without blocking
        asyncio.run_coroutine_threadsafe(
            _update_download_progress(query, title, percent, stage_text, user_id), loop
        )

    try:
        # Run blocking scraper download in thread pool
        result = await loop.run_in_executor(
            None, scraper.download_book, ads_url, progress_cb
        )

        if result is None:
            await _show_error_with_retry(query, user_id, title, callback_key, "Failed to fetch PDF from mirror.")
            return

        tmp_path, filename = result
        file_size = Path(tmp_path).stat().st_size

        if file_size > TELEGRAM_MAX_BYTES:
            size_mb = file_size / (1024 * 1024)
            os.unlink(tmp_path)
            await query.edit_message_text(
                f"⚠️ *{esc(title)}* is too large \\({size_mb:.1f} MB — limit is 50 MB\\)\\.",
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        # Upload Stage
        await query.edit_message_text(
            f"📤 *[3/3]* Uploading *{esc(title)}* to chat…",
            parse_mode=ParseMode.MARKDOWN_V2,
        )

        # Trigger chat action
        await context.bot.send_chat_action(
            chat_id=query.message.chat_id, action=ChatAction.UPLOAD_DOCUMENT
        )

        lang = book.get("language", "")
        year = book.get("year", "")
        meta_parts = [p for p in [lang, year] if p]
        meta_line  = f"🌐 {esc(' · '.join(meta_parts))}\n" if meta_parts else ""

        caption = (
            f"📚 *{esc(title)}*\n"
            f"👤 {esc(book.get('author', 'Unknown'))}\n"
            f"{meta_line}"
            f"📄 PDF\n\n"
            "_Delivered by Library Genesis Bot_"
        )

        with open(tmp_path, "rb") as f:
            await context.bot.send_document(
                chat_id=query.message.chat_id,
                document=f,
                filename=filename,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN_V2,
            )

        await query.edit_message_text(
            f"✅ *{esc(title)}* sent successfully\\! Enjoy reading 📖",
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


async def _update_download_progress(query, title: str, percent: int, stage_text: str, user_id: int):
    try:
        cancel_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Cancel Download", callback_data=f"cancel_dl:{user_id}")]
        ])
        await query.edit_message_text(
            f"📥 *[2/3]* Downloading *{esc(title)}* \\({percent}%\\)…\n_{esc(stage_text)}_",
            parse_mode=ParseMode.MARKDOWN_V2,
            reply_markup=cancel_keyboard,
        )
    except Exception:
        pass


async def _show_error_with_retry(query, user_id: int, title: str, callback_key: str, error_text: str):
    retry_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Retry Download", callback_data=callback_key)],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_dl:{user_id}")]
    ])
    await query.edit_message_text(
        f"❌ *Download Failed for {esc(title)}*\n\n_{esc(error_text)}_\n\nTap below to retry\\.",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=retry_keyboard,
    )


# ── Plain text handler ────────────────────────────────────────────────────────
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text.strip()
    if text:
        context.args = text.split()
        await cmd_search(update, context)


# ── Main Entrypoint ───────────────────────────────────────────────────────────
def main() -> None:
    # Start background health-check server for Render/Koyeb Free Web Service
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
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    logger.info("🤖 UX-Enhanced Bot is running. Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
