"""
bot.py — Telegram Book Bot (Library Genesis)
Run: python bot.py
"""

import os
import logging
import asyncio
from pathlib import Path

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
from telegram.constants import ParseMode
from telegram.error import TelegramError

import scraper

import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

# ── Setup ─────────────────────────────────────────────────────────────────────
load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN not set in .env")

logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TELEGRAM_MAX_BYTES = 50 * 1024 * 1024   # 50 MB Telegram bot file cap

# In-memory cache: "dl:{user_id}:{index}" -> book dict
_book_cache: dict[str, dict] = {}


# ── Health Check Server for Free Cloud Hosting (Render/Koyeb) ────────────────
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot is active")

    def log_message(self, format, *args):
        pass  # Suppress HTTP log noise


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


# ── /start & /help ────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = (
        "📚 *Library Genesis Book Bot*\n\n"
        "I can find and deliver books straight to your chat\\!\n\n"
        "*How to use:*\n"
        "• `/search <title or author>` — search for books\n"
        "• Tap a result to download instantly\n\n"
        "*Example:*\n"
        "`/search atomic habits`\n\n"
        "_Files over 50 MB cannot be sent via Telegram\\._"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN_V2)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_start(update, context)


# ── /search ───────────────────────────────────────────────────────────────────
async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip() if context.args else ""
    if not query:
        await update.message.reply_text(
            "⚠️ Please provide a search term\\.\n\nExample: `/search clean code`",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    user_id = update.effective_user.id
    status = await update.message.reply_text(
        f"🔍 Searching for *{esc(query)}*…",
        parse_mode=ParseMode.MARKDOWN_V2,
    )

    books = await asyncio.get_event_loop().run_in_executor(
        None, scraper.search_books, query
    )

    if not books:
        await status.edit_text(
            f"⚠️ No compatible PDF file found for *{esc(query)}*\\.\n\nTry a different search term\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    keyboard = []
    for i, book in enumerate(books):
        key = f"dl:{user_id}:{i}"
        _book_cache[key] = book
        ext  = book.get("extension", "pdf").upper()
        size = book.get("size", "")
        badge = f"[{ext}  {size}]" if size else f"[{ext}]"
        label = trunc(f"📖 {book['title']} — {book['author']}  {badge}", 64)
        keyboard.append([InlineKeyboardButton(label, callback_data=key)])

    count = len(books)
    await status.edit_text(
        f"✅ Found *{count}* result{'s' if count > 1 else ''} for *{esc(query)}*\\:\n\n"
        "_Tap a title to download the file\\._",
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# ── Callback: Download ────────────────────────────────────────────────────────
async def on_download(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    book = _book_cache.get(query.data)
    if not book:
        await query.edit_message_text(
            "⚠️ Session expired\\. Please search again\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    title   = book["title"]
    ads_url = book["ads_url"]
    ext     = book.get("extension", "pdf").upper()

    await query.edit_message_text(
        f"📥 Downloading *{esc(title)}* \\({ext}\\)…\n_This may take a moment\\._",
        parse_mode=ParseMode.MARKDOWN_V2,
    )

    result = await asyncio.get_event_loop().run_in_executor(
        None, scraper.download_book, ads_url
    )

    if result is None:
        await query.edit_message_text(
            f"❌ Download failed for *{esc(title)}*\\.\n\nPlease try again later\\.",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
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

    # Build caption
    lang = book.get("language", "")
    year = book.get("year", "")
    meta_parts = [p for p in [lang, year] if p]
    meta_line  = f"🌐 {esc(' · '.join(meta_parts))}\n" if meta_parts else ""

    caption = (
        f"📚 *{esc(title)}*\n"
        f"👤 {esc(book.get('author', 'Unknown'))}\n"
        f"{meta_line}"
        f"📄 {esc(ext)}\n\n"
        "_Delivered by Library Genesis Bot_"
    )

    try:
        await query.edit_message_text(
            f"📤 Sending *{esc(title)}*…",
            parse_mode=ParseMode.MARKDOWN_V2,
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
    except TelegramError as exc:
        logger.error("Send failed: %s", exc)
        await query.edit_message_text(
            f"❌ Failed to send file: {esc(str(exc))}",
            parse_mode=ParseMode.MARKDOWN_V2,
        )
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ── Fallback: plain text → treat as search ────────────────────────────────────
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text.strip()
    if text:
        context.args = text.split()
        await cmd_search(update, context)


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> None:
    # Start background health-check server for Render/Koyeb Web Service Free Plan
    threading.Thread(target=start_health_check_server, daemon=True).start()

    # Python 3.10+ no longer auto-creates an event loop — do it explicitly.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help",  cmd_help))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CallbackQueryHandler(on_download, pattern=r"^dl:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    logger.info("🤖 Bot is running. Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
