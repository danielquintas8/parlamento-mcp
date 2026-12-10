"""Access to the Assembleia da República website: HTTP, link parsing, open-data folder navigation, caching."""

from __future__ import annotations

import html
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urljoin, urlparse

import httpx

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

BASE_URL = "https://www.parlamento.pt"
USER_AGENT = "parlamento-mcp/0.1"
REQUEST_TIMEOUT_SECONDS = 180.0
CONNECT_TIMEOUT_SECONDS = 15.0
MAX_DOCUMENT_BYTES = 60_000_000  # the largest Diário PDF seen is a few MB
MAX_DATASET_BYTES = 400_000_000  # the XVII initiatives file is about 105 MB

INITIATIVES_DATASET_PAGE = f"{BASE_URL}/Cidadania/Paginas/DAIniciativas.aspx"
DIARIO_DATASET_PAGE = f"{BASE_URL}/Cidadania/Paginas/DAdar.aspx"
DIARIO_SERIES_I_LIST_PAGE = f"{BASE_URL}/DAR/Paginas/DAR1Serie.aspx"


def cache_dir() -> Path:
    """Directory for downloaded files and built databases (override with PARLAMENTO_MCP_CACHE)."""
    configured = os.environ.get("PARLAMENTO_MCP_CACHE")
    directory = Path(configured) if configured else Path.home() / ".cache" / "parlamento-mcp"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class ForbiddenHost(ValueError):
    """A request, or a redirect, left parlamento.pt."""


def _only_parliament(request: httpx.Request) -> None:
    # httpx runs request hooks again for every redirect, so a redirect cannot leave parlamento.pt either.
    if not is_parliament_url(str(request.url)):
        raise ForbiddenHost(f"refusing to fetch {request.url.host}: only parlamento.pt is allowed")


def http_client() -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        follow_redirects=True,
        event_hooks={"request": [_only_parliament]},
    )


def _read_capped(response: httpx.Response, limit: int) -> Iterator[bytes]:
    received = 0
    for chunk in response.iter_bytes():
        received += len(chunk)
        if received > limit:
            raise ValueError(f"{response.url} is larger than {limit // 1_000_000} MB; not downloaded")
        yield chunk


def fetch_bytes(url: str, limit: int = MAX_DOCUMENT_BYTES) -> bytes:
    with http_client() as client, client.stream("GET", url) as response:
        response.raise_for_status()
        return b"".join(_read_capped(response, limit))


def fetch_text(url: str) -> str:
    with http_client() as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


def unique_temporary(destination: Path, suffix: str = ".partial") -> Path:
    """A new, uniquely named file next to `destination`, so concurrent writers never share a temporary file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=destination.parent, prefix=destination.name + ".", suffix=suffix)
    os.close(handle)
    return Path(name)


def atomic_write_text(destination: Path, text: str) -> None:
    """Write a file so readers see either the old content or the whole new content, never a truncated file."""
    temporary = unique_temporary(destination)
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def download_to(url: str, destination: Path, validate: Callable[[Path], None] | None = None) -> Path:
    """Stream a URL to disk through a unique temporary file, so a failed or concurrent download never leaves a
    partial file. `validate` checks the downloaded file before it replaces the old one."""
    temporary = unique_temporary(destination)
    try:
        with http_client() as client, client.stream("GET", url) as response:
            response.raise_for_status()
            with open(temporary, "wb") as handle:
                for chunk in _read_capped(response, MAX_DATASET_BYTES):
                    handle.write(chunk)
        if validate is not None:
            validate(temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


@contextmanager
def cross_process_lock(path: Path) -> Iterator[None]:
    """An exclusive lock shared by every server process using this cache (each agent session starts its own).

    Uses flock where available (macOS, Linux); elsewhere it only orders threads of one process.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_UN)


def is_fresh(path: Path, max_age_seconds: float) -> bool:
    return path.exists() and (time.time() - path.stat().st_mtime) < max_age_seconds


@dataclass(frozen=True)
class Link:
    label: str
    url: str


_ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_HREF = re.compile(r'href="([^"]+)"', re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def normalize_label(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", text))).strip()


def parse_links(page_html: str, page_url: str = BASE_URL) -> list[Link]:
    """Every anchor on a page, with its visible label and absolute URL."""
    links = []
    for match in _ANCHOR.finditer(page_html):
        href_match = _HREF.search(match.group(1))
        if not href_match:
            continue
        href = html.unescape(href_match.group(1))
        if href.startswith(("javascript:", "#", "mailto:")):
            continue
        links.append(Link(label=normalize_label(match.group(2)), url=urljoin(page_url, href)))
    return links


def find_link(links: list[Link], label: str) -> Link | None:
    wanted = label.casefold()
    return next((link for link in links if link.label.casefold() == wanted), None)


class NotPublished(LookupError):
    """The requested folder or file is not (yet) in the open-data portal."""


def follow_folders(start_url: str, labels: list[str]) -> tuple[str, list[Link]]:
    """Walk an open-data folder tree by folder labels; return the final page URL and its links."""
    url = start_url
    links = parse_links(fetch_text(url), url)
    for label in labels:
        link = find_link(links, label)
        if link is None:
            raise NotPublished(f"folder {label!r} not found under {url}")
        url = link.url
        links = parse_links(fetch_text(url), url)
    return url, links


def is_parliament_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "parlamento.pt" or host.endswith(".parlamento.pt")
