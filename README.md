# 📚 Telegram PDF Book Bot

A Python-based Telegram bot that searches Library Genesis for books, filters exclusively for **PDF format**, and delivers PDFs up to 50 MB directly in chat.

---

## ☁️ Deploy 24/7 for Free on Render.com (Recommended)

Render provides free background worker hosting for Python & Docker apps running long-polling bots.

### Step 1: Push Project to GitHub
1. Create a new repository on [GitHub](https://github.com/new) (e.g. `telegram-book-bot`).
2. Push this folder to your repository:
   ```bash
   git init
   git add .
   git commit -m "Initial commit"
   git remote add origin https://github.com/YOUR_USERNAME/telegram-book-bot.git
   git branch -M main
   git push -u origin main
   ```

### Step 2: Deploy on Render
1. Go to [Render Dashboard](https://dashboard.render.com/) and click **New +** → **Background Worker**.
2. Connect your `telegram-book-bot` GitHub repository.
3. Render will auto-detect the `Dockerfile` and `render.yaml`.
4. Under **Environment Variables**, add:
   - **Key**: `TELEGRAM_BOT_TOKEN`
   - **Value**: `8734100953:AAHUVOKQdFVbZcuezSLbXvzjZHAQZ172SEI`
5. Click **Create Background Worker**.

Done! Your bot will run 24/7 in the cloud without needing your computer to stay on.

---

## 💻 Running Locally

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Run Bot
```bash
python bot.py
```

---

## 📱 Bot Commands

| Command / Trigger | Description |
|---|---|
| `/start` | Welcome & instructions |
| `/search <query>` | Search for books (PDF only) |
| _Plain text_ | Automatically searches for PDF books |
