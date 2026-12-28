"""
Fetch a web page, PDF or YouTube video and return its readable text.

Security: every address, including each redirect hop, must resolve only to public IPs,
so a link cannot be used to reach this computer or the local network. DNS could still
change between that check and the connection; acceptable for a single-user app.
Downloads are streamed and cut off at a size limit.
"""
import asyncio
import io
import ipaddress
import logging
import socket
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from youtube_transcript_api import YouTubeTranscriptApi

logger = logging.getLogger(__name__)

MAX_PAGE_BYTES = 5_000_000
MAX_PDF_BYTES = 20_000_000
MAX_PDF_PAGES = 300
MAX_REDIRECTS = 5
FETCH_TIMEOUT = 15  # seconds
MAX_TEXT_LENGTH = 200_000
MIN_TEXT_LENGTH = 50
USER_AGENT = "ReCall/1.0 (knowledge capture)"
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}


@dataclass
class Document:
    title: str
    text: str
    source_type: str  # 'url' | 'pdf' | 'youtube'

    @property
    def full_text(self) -> str:
        return (f"{self.title}\n\n{self.text}" if self.title else self.text)[:MAX_TEXT_LENGTH]


def _is_ip_blocked(ip_str: str) -> bool:
    """True unless the address is on the public internet."""
    try:
        ip = ipaddress.ip_address(ip_str.split("%")[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


def validate_url(url: str) -> str:
    """Raise ValueError unless the URL is http(s) and leads to a public address."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// URLs are supported.")
    if not parsed.hostname:
        raise ValueError("Invalid URL: no hostname found.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed.")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, None)
    except (socket.gaierror, UnicodeError):
        raise ValueError("Could not resolve hostname.")
    if any(_is_ip_blocked(info[4][0]) for info in addresses):
        raise ValueError("URLs pointing to private/internal networks are not allowed.")
    return url


async def _download(url: str) -> tuple[bytes, str, str | None]:
    """Follow redirects safely and return (body, content type, charset)."""
    async with httpx.AsyncClient(
        follow_redirects=False, timeout=FETCH_TIMEOUT, headers={"User-Agent": USER_AGENT},
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await asyncio.to_thread(validate_url, url)
            async with client.stream("GET", url) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                limit = MAX_PDF_BYTES if content_type == "application/pdf" else MAX_PAGE_BYTES
                body = bytearray()
                async for part in response.aiter_bytes():
                    body += part
                    if len(body) > limit:
                        raise ValueError("This page is too large to process.")
                return bytes(body), content_type, response.charset_encoding
    raise ValueError("Too many redirects.")


def extract_text_from_html(html: str | bytes, encoding: str | None = None) -> tuple[str, str]:
    """Return (title, readable text). Raises ValueError if there is too little text."""
    soup = BeautifulSoup(html, "html.parser", from_encoding=encoding if isinstance(html, bytes) else None)
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup.find_all(["script", "style", "nav", "footer", "header", "aside", "noscript", "iframe"]):
        tag.decompose()

    # A page can hold several <article> teasers; the longest one is the article itself.
    mains = soup.find_all(["main", "article"]) + soup.find_all(attrs={"role": "main"})
    root = max(mains, key=lambda t: len(t.get_text()), default=None) or soup.body or soup
    # Keep the words of one paragraph on one line, so sentences stay whole.
    for tag in root.find_all(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "div", "pre", "blockquote"]):
        tag.append("\n")
    lines = (" ".join(line.split()) for line in root.get_text().splitlines())
    text = "\n".join(line for line in lines if line)
    if len(text) < MIN_TEXT_LENGTH:
        raise ValueError("Could not find readable text on this page. It may need a login or JavaScript.")
    return title, text


def extract_text_from_pdf(data: bytes) -> tuple[str, str]:
    """Return (title, text). Raises ValueError for unreadable, locked or scanned PDFs."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ValueError("This PDF is password-protected.")
        title = str((reader.metadata or {}).get("/Title") or "").strip()
        parts, size = [], 0
        for page in reader.pages[:MAX_PDF_PAGES]:
            part = (page.extract_text() or "").strip()
            parts.append(part)
            size += len(part)
            if size > MAX_TEXT_LENGTH:
                break
    except ValueError:
        raise
    except Exception as e:
        logger.warning("PDF could not be read: %s", e)
        raise ValueError("This file could not be read as a PDF.")
    text = "\n\n".join(p for p in parts if p).replace("\x00", "")
    if len(text) < MIN_TEXT_LENGTH:
        raise ValueError("No text found in this PDF. It may be a scan (images of pages).")
    return title, text


def youtube_id(url: str) -> str | None:
    """The video id if this is a YouTube video link, otherwise None."""
    parsed = urlparse(url)
    if parsed.hostname not in YOUTUBE_HOSTS:
        return None
    if parsed.hostname == "youtu.be":
        return parsed.path.strip("/").split("/")[0] or None
    if parsed.path == "/watch":
        return parse_qs(parsed.query).get("v", [None])[0]
    kind, _, rest = parsed.path.strip("/").partition("/")
    return rest.split("/")[0] or None if kind in {"shorts", "live", "embed"} else None


def _transcript(video_id: str) -> str:
    available = YouTubeTranscriptApi().list(video_id)
    try:
        chosen = available.find_transcript(["en", "en-GB", "en-US"])
    except Exception:
        chosen = next(iter(available))  # no English track: take what there is
    return " ".join(" ".join(piece.text.split()) for piece in chosen.fetch())


async def _youtube_title(video_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT) as client:
            response = await client.get("https://www.youtube.com/oembed", params={
                "url": f"https://www.youtube.com/watch?v={video_id}", "format": "json",
            })
        return response.json().get("title", "")
    except Exception:
        return ""


async def fetch_document(url: str) -> Document:
    """Fetch any supported link. Raises ValueError with a message meant for the user."""
    video = youtube_id(url)
    if video:
        try:
            text = await asyncio.wait_for(asyncio.to_thread(_transcript, video), 40)
        except Exception as e:
            logger.warning("No transcript for %s: %s", video, type(e).__name__)
            raise ValueError("No captions are available for this video, so there is no text to learn from.")
        if len(text) < MIN_TEXT_LENGTH:
            raise ValueError("This video has almost no spoken text.")
        return Document(await _youtube_title(video), text, "youtube")

    try:
        body, content_type, charset = await _download(url)
    except httpx.TimeoutException:
        raise ValueError("Could not reach this URL (timeout).")
    except httpx.HTTPStatusError as e:
        raise ValueError(f"Could not fetch URL (HTTP {e.response.status_code}).")
    except (httpx.RequestError, httpx.InvalidURL):
        raise ValueError("Could not reach this URL.")

    if content_type == "application/pdf":
        return Document(*await asyncio.to_thread(extract_text_from_pdf, body), "pdf")
    if content_type in ("text/html", "application/xhtml+xml"):
        return Document(*await asyncio.to_thread(extract_text_from_html, body, charset), "url")
    if content_type == "text/plain":
        text = body.decode(charset or "utf-8", errors="replace").replace("\x00", "").strip()
        if len(text) >= MIN_TEXT_LENGTH:
            return Document("", text, "url")
    raise ValueError("Only web pages, PDFs, text files and YouTube videos are supported.")
