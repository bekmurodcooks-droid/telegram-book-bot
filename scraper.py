"""
scraper.py — Library Genesis (libgen.li) search and download module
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
SEARCH_URL = f"{BASE_URL}/index.php?req={{query}}&res=10&fields=_all&filesuns=all"
MAX_RESULTS = 5
TIMEOUT          = 20   # seconds for search / page requests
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
def search_books(query: str) -> list[dict]:
    """
    Search Library Genesis for *query*.
    Returns up to MAX_RESULTS dicts:
      {
        "title":        str,
        "author":       str,
        "year":         str,
        "language":     str,
        "size":         str,
        "extension":    str,      # "pdf" | "epub" | "mobi" …
        "ads_url":      str,      # libgen.li ads.php URL
      }
    Returns [] on error or no results.
    """
    url = SEARCH_URL.format(query=quote_plus(query))
    resp = _get(url)
    if resp is None:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.find("table", {"id": "tablelibgen"})
    if not table:
        # Fallback: search for any table with data rows
        for t in soup.find_all("table"):
            if len(t.find_all("tr")) > 3:
                table = t
                break

    if not table:
        print("[scraper] No valid results table found")
        return []

    rows = table.find_all("tr")
    results = []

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

        # ── Cell 7: Extension ─────────────────────────────────────────────
        ext = _clean(cells[7].get_text()).lower() or "pdf"
        if ext != "pdf":
            continue

        # ── Find ads.php URL in mirrors or cell 6 / 8 ─────────────────────
        ads_url = None
        for a in row.find_all("a", href=True):
            if "ads.php" in a["href"]:
                ads_url = urljoin(BASE_URL, a["href"])
                break

        if not ads_url:
            # Fallback: try finding md5 parameter
            for a in row.find_all("a", href=True):
                match = re.search(r"md5=([a-f0-9]{32})", a["href"], re.I)
                if match:
                    ads_url = f"{BASE_URL}/ads.php?md5={match.group(1)}"
                    break

        if not ads_url:
            continue

        results.append({
            "title":     title,
            "author":    author,
            "year":      year,
            "language":  language,
            "size":      size,
            "extension": ext,
            "ads_url":   ads_url,
        })

        if len(results) >= MAX_RESULTS:
            break

    return results


def download_book(ads_url: str) -> tuple[str, str] | None:
    """
    1. Fetch the ads.php page to locate the actual GET link.
    2. Stream-download the file from get.php.
    Returns (temp_file_path, filename) or None on failure.
    """
    print(f"[scraper] Fetching ads page: {ads_url}", flush=True)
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

    # Direct download with Referer header set
    print(f"[scraper] Downloading file body...", flush=True)
    resp = _get(file_url, timeout=DOWNLOAD_TIMEOUT, headers={"Referer": ads_url})
    if resp is None or not resp.content:
        print(f"[scraper] Failed to download file from: {file_url}", flush=True)
        return None

    filename = _extract_filename(resp, file_url)
    ext = os.path.splitext(filename)[1] or ".pdf"
    print(f"[scraper] Extracted filename: {filename}", flush=True)

    try:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        tmp.write(resp.content)
        tmp.close()
        print(f"[scraper] Finished downloading {len(resp.content)} bytes to {tmp.name}", flush=True)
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
        # Clean up URL encoded or weird filename strings if any
        return filename.split("/")[-1]

    # Fallback: use last segment of URL or default
    path = url.split("?")[0].rstrip("/")
    name = path.split("/")[-1]
    return name if name and "." in name else "book.pdf"
