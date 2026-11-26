"""Text of documents linked from the records: bill texts, committee reports, opinions (PDF, DOCX or HTML)."""

from __future__ import annotations

import hashlib
import html
import io
import re
import zipfile

from pypdf import PdfReader

from . import ar_site

_TAG = re.compile(r"<[^>]+>")


def pdf_text(content: bytes) -> str:
    reader = PdfReader(io.BytesIO(content))
    return "\n".join(f"[página {index + 1}]\n{(page.extract_text() or '').strip()}" for index, page in enumerate(reader.pages))


def docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    return html.unescape(_TAG.sub("", xml)).strip()


def html_text(content: bytes) -> str:
    page = content.decode("utf-8", errors="replace")
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", page)
    page = re.sub(r"(?i)</p>|<br\s*/?>|</div>|</h\d>|</li>", "\n", page)
    text = html.unescape(_TAG.sub("", page))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def document_text(url: str) -> dict[str, str]:
    """Download a parlamento.pt document once and return its text with the detected format."""
    if not ar_site.is_parliament_url(url):
        raise ValueError("only documents hosted on parlamento.pt can be read")
    cache_path = ar_site.cache_dir() / "documents" / (hashlib.sha256(url.encode()).hexdigest() + ".txt")
    format_path = cache_path.with_suffix(".format")
    if cache_path.exists() and format_path.exists():
        return {"format": format_path.read_text(), "text": cache_path.read_text(encoding="utf-8")}
    content = ar_site.fetch_bytes(url)
    if content.startswith(b"%PDF"):
        detected, text = "pdf", pdf_text(content)
    elif content.startswith(b"PK"):
        detected, text = "docx", docx_text(content)
    else:
        detected, text = "html", html_text(content)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(text, encoding="utf-8")
    format_path.write_text(detected)
    return {"format": detected, "text": text}
