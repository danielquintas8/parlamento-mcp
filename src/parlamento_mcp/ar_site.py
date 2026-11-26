"""Access to the Assembleia da República website: HTTP, link parsing, open-data folder navigation, caching."""

from __future__ import annotations

import html
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

BASE_URL = "https://www.parlamento.pt"
USER_AGENT = "parlamento-mcp/0.1"
REQUEST_TIMEOUT_SECONDS = 180.0

INITIATIVES_DATASET_PAGE = f"{BASE_URL}/Cidadania/Paginas/DAIniciativas.aspx"
DIARIO_DATASET_PAGE = f"{BASE_URL}/Cidadania/Paginas/DAdar.aspx"
DIARIO_SERIES_I_LIST_PAGE = f"{BASE_URL}/DAR/Paginas/DAR1Serie.aspx"


def cache_dir() -> Path:
    """Directory for downloaded files and built databases (override with PARLAMENTO_MCP_CACHE)."""
    configured = os.environ.get("PARLAMENTO_MCP_CACHE")
    directory = Path(configured) if configured else Path.home() / ".cache" / "parlamento-mcp"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def http_client() -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT_SECONDS,
        follow_redirects=True,
    )


def fetch_bytes(url: str) -> bytes:
    with http_client() as client:
        response = client.get(url)
        response.raise_for_status()
        return response.content


def fetch_text(url: str) -> str:
    with http_client() as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


def download_to(url: str, destination: Path) -> Path:
    """Stream a URL to disk, writing to a temporary file first so a failed download never leaves a partial file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".partial")
    with http_client() as client, client.stream("GET", url) as response:
        response.raise_for_status()
        with open(partial, "wb") as handle:
            for chunk in response.iter_bytes():
                handle.write(chunk)
    partial.replace(destination)
    return destination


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
