"""
scraper.py — Library Genesis (libgen.li) PDF-prioritised search & download module
"""

import os
import re
import time
import tempfile
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote_plus, urljoin

# ── Constants ────────────────────────────────────────────────────────────────
BASE_URL   = "https://libgen.li"
SEARCH_URL = f"{BASE_URL}/index.php?req={{query}}&res=50&fields=_all&filesuns=all"
DEFAULT_LIMIT = 25
TIMEOUT          = 8    # seconds for search / page requests
DOWNLOAD_TIMEOUT = 300  # seconds for file downloads (mirror rate limit ~18KB/s)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


# ── Helpers ──────────────────────────────────────────────────────────────────
def _get(url: str, timeout: int = TIMEOUT, headers: dict = None, stream: bool = False) -> requests.Response | None:
    """GET a URL using persistent SESSION with simple retry logic; returns None on failure."""
    req_headers = dict(SESSION.headers)
    if headers:
        req_headers.update(headers)

    for attempt in range(2):
        try:
            resp = SESSION.get(url, headers=req_headers, timeout=(15, timeout), allow_redirects=True, stream=stream)
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            if attempt == 1:
                print(f"[scraper] GET failed for {url}: {exc}")
                return None
            time.sleep(1.0)
    return None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ── Public API ────────────────────────────────────────────────────────────────
def search_books(query: str, limit: int = DEFAULT_LIMIT) -> list[dict]:
    """
    Search Library Genesis for *query*.
    Prioritises PDF files. If no PDFs are found, falls back to other available formats.
    Returns up to *limit* dicts:
      {
        "title":        str,
        "author":       str,
        "year":         str,
        "language":     str,
        "size":         str,
        "extension":    str,      # "pdf" | "epub" | "mobi" …
        "ads_url":      str,      # libgen.li ads.php URL
      }
    """
    # Sanitize query: strip special punctuation (e.g. colons, quotes) so LibGen matches clean keywords
    clean_query = re.sub(r"[^\w\s]", " ", query)
    clean_query = re.sub(r"\s+", " ", clean_query).strip() or query

    url = SEARCH_URL.format(query=quote_plus(clean_query))
    resp = _get(url)
    if resp is None:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.find("table", {"id": "tablelibgen"})
    if not table:
        for t in soup.find_all("table"):
            if len(t.find_all("tr")) > 3:
                table = t
                break

    if not table:
        print("[scraper] No valid results table found")
        return []

    rows = table.find_all("tr")
    pdf_results = []
    other_results = []

    for row in rows[1:]:          # skip header row
        cells = row.find_all("td")
        if len(cells) < 8:
            continue

        # ── Cell 0: Title ─────────────────────────────────────────────────
        title_a = cells[0].find("a", href=True)
        if not title_a:
            continue
        title = _clean(title_a.get_text())
        if not title:
            continue

        # ── Cell 1: Author(s) ─────────────────────────────────────────────
        author = _clean(cells[1].get_text()) or "Unknown"

        # ── Cell 3: Year ──────────────────────────────────────────────────
        year = _clean(cells[3].get_text()) if len(cells) > 3 else ""

        # ── Cell 4: Language ─────────────────────────────────────────────
        language = _clean(cells[4].get_text()) if len(cells) > 4 else ""

        # ── Cell 6: Size ─────────────────────────────────────────────────
        size = _clean(cells[6].get_text()) or "?"

        # ── Cell 7: Extension ────────────────────────────────────────────
        ext = _clean(cells[7].get_text()).lower() or "pdf"

        # ── Find ads.php URL in mirrors or cell 6 / 8 ─────────────────────
        ads_url = None
        for a in row.find_all("a", href=True):
            if "ads.php" in a["href"]:
                ads_url = urljoin(BASE_URL, a["href"])
                break

        if not ads_url:
            for a in row.find_all("a", href=True):
                match = re.search(r"md5=([a-f0-9]{32})", a["href"], re.I)
                if match:
                    ads_url = f"{BASE_URL}/ads.php?md5={match.group(1)}"
                    break

        if not ads_url:
            continue

        item = {
            "title":     title,
            "author":    author,
            "year":      year,
            "language":  language,
            "size":      size,
            "extension": ext,
            "ads_url":   ads_url,
        }

        if ext == "pdf":
            pdf_results.append(item)
        else:
            other_results.append(item)

    # Return PDF results first; if fewer than limit, include fallback formats
    final_results = pdf_results[:limit]
    if len(final_results) < limit:
        remaining = limit - len(final_results)
        final_results.extend(other_results[:remaining])

    return final_results


def download_book(ads_url: str, progress_callback=None) -> tuple[str, str] | None:
    """
    1. Fetch the ads.php page to locate the actual GET link.
    2. Download the file from get.php while supporting progress reporting.
    Returns (temp_file_path, filename) or None on failure.
    """
    print(f"[scraper] Fetching ads page: {ads_url}", flush=True)
    if progress_callback:
        progress_callback(10, "Fetching download page...")

    ads_resp = _get(ads_url)
    if ads_resp is None:
        print(f"[scraper] Failed to load ads page: {ads_url}", flush=True)
        return None

    soup = BeautifulSoup(ads_resp.text, "html.parser")
    get_a = soup.find("a", string=lambda t: t and "GET" in t) or soup.find("a", href=lambda h: h and "get.php" in h)

    if not get_a or not get_a.get("href"):
        print(f"[scraper] Could not find GET download link on ads page: {ads_url}", flush=True)
        return None

    file_url = urljoin(BASE_URL, get_a["href"])
    print(f"[scraper] Found GET file URL: {file_url}", flush=True)

    if progress_callback:
        progress_callback(30, "Connecting to mirror server...")

    resp = _get(file_url, timeout=DOWNLOAD_TIMEOUT, headers={"Referer": ads_url}, stream=True)
    if resp is None:
        print(f"[scraper] Failed to download file from: {file_url}", flush=True)
        return None

    filename = _extract_filename(resp, file_url)
    ext = os.path.splitext(filename)[1] or ".pdf"
    total_bytes = int(resp.headers.get("Content-Length", 0))

    try:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        downloaded = 0
        last_progress_time = time.time()

        for chunk in resp.iter_content(chunk_size=32768):
            if chunk:
                tmp.write(chunk)
                downloaded += len(chunk)
                now = time.time()
                if progress_callback and (now - last_progress_time > 3.0):
                    last_progress_time = now
                    pct = int((downloaded / total_bytes) * 60) + 30 if total_bytes > 0 else 50
                    progress_callback(pct, f"Downloaded {downloaded / (1024*1024):.1f} MB...")

        tmp.close()
        print(f"[scraper] Finished downloading {downloaded} bytes to {tmp.name}", flush=True)
        if progress_callback:
            progress_callback(95, "Download complete!")
        return tmp.name, filename

    except OSError as exc:
        print(f"[scraper] File write error: {exc}", flush=True)
        return None


# ── Utilities ─────────────────────────────────────────────────────────────────
def _extract_filename(resp: requests.Response, url: str) -> str:
    """Derive a filename from Content-Disposition header or the URL."""
    cd = resp.headers.get("Content-Disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';\n]+)', cd, re.I)
    if match:
        filename = match.group(1).strip().strip("\"'")
        return filename.split("/")[-1]

    path = url.split("?")[0].rstrip("/")
    name = path.split("/")[-1]
    return name if name and "." in name else "book.pdf"
