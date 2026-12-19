"""
CareerIntel public job-page retrieval service.

Fetches public HTML pages, extracts visible text and links, and caches
successful and failed fetch results briefly to reduce repeated requests.
This service does not bypass authentication, CAPTCHAs, robots restrictions,
or other access controls.
"""
import hashlib
import ipaddress
import socket
import re
from html import unescape
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

try:
    from django.core.cache import cache
except Exception:  # Allows isolated tests outside a Django process.
    cache = None


class _PageExtractor(HTMLParser):
    """Extract visible text and links from a public HTML page."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.links = []
        self._skip_depth = 0
        self._anchor_href = None
        self._anchor_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        if tag == "a" and attrs.get("href"):
            self._anchor_href = attrs["href"]
            self._anchor_text = []

    def handle_endtag(self, tag):
        if tag in self.SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        if tag == "a" and self._anchor_href:
            label = " ".join(" ".join(self._anchor_text).split())
            self.links.append((self._anchor_href, label))
            self._anchor_href = None
            self._anchor_text = []

    def handle_data(self, data):
        if self._skip_depth:
            return
        value = " ".join((data or "").split())
        if value:
            self.parts.append(value)
            if self._anchor_href is not None:
                self._anchor_text.append(value)


def _is_public_http_url(url: str) -> bool:
    """Reject non-HTTP URLs and obvious private/local destinations."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False
    try:
        addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        for item in addresses:
            ip = ipaddress.ip_address(item[4][0])
            if not ip.is_global:
                return False
    except (OSError, ValueError):
        return False
    return True


def _fetch_public_job_page_uncached(url: str, timeout: int = 12) -> dict:
    """Fetch one publicly accessible page; never bypass access controls."""
    if not _is_public_http_url(url):
        return {"ok": False, "url": url, "error": "URL is not a valid public HTTP(S) destination."}

    request = Request(
        url,
        headers={
            "User-Agent": "CareerIntelBot/1.0 (+public job listing retrieval)",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.8",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            final_url = response.geturl()
            if "html" not in content_type.lower():
                return {
                    "ok": False,
                    "url": final_url,
                    "error": f"Unsupported content type: {content_type or 'unknown'}",
                }
            raw = response.read(2_500_000)
            charset = response.headers.get_content_charset() or "utf-8"
            html = raw.decode(charset, errors="replace")
            parser = _PageExtractor()
            parser.feed(html)
            text_content = unescape(" ".join(parser.parts))
            return {
                "ok": bool(text_content.strip()),
                "url": final_url,
                "text": text_content[:35000],
                "links": [
                    {"url": urljoin(final_url, href), "text": label}
                    for href, label in parser.links
                    if href and not href.startswith(("javascript:", "mailto:", "#"))
                ][:500],
                "error": None if text_content.strip() else "The page contained no extractable text.",
            }
    except HTTPError as exc:
        return {"ok": False, "url": url, "error": f"HTTP {exc.code}"}
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "url": url, "error": f"Fetch failed: {str(exc)[:240]}"}


def _normalise_match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _find_matching_listing_link(page: dict, title: str, company: str) -> str | None:
    """Find a specific vacancy link only when title and company evidence align."""
    page_text = _normalise_match_text(page.get("text", ""))
    company_norm = _normalise_match_text(company)
    title_tokens = {
        token for token in _normalise_match_text(title).split()
        if len(token) > 2
    }
    if not company_norm or not title_tokens or company_norm not in page_text:
        return None

    candidates = []
    for link in page.get("links", []):
        label = _normalise_match_text(link.get("text", ""))
        if not label:
            continue
        overlap = len(title_tokens.intersection(label.split()))
        ratio = overlap / max(1, len(title_tokens))
        if ratio >= 0.6:
            candidates.append((ratio, link.get("url")))

    candidates.sort(reverse=True)
    return candidates[0][1] if candidates else None


def fetch_public_job_page(url: str, timeout: int = 12, cache_seconds: int = 900) -> dict:
    """Fetch and cache one public page. Cache key is derived from the URL."""
    key = "careerintel:jobpage:" + hashlib.sha256(str(url).encode("utf-8")).hexdigest()
    if cache is not None:
        try:
            cached = cache.get(key)
            if cached is not None:
                return cached
        except Exception:
            pass

    result = _fetch_public_job_page_uncached(url, timeout=timeout)

    if cache is not None:
        try:
            # Cache successful pages for 15 minutes and failures for 2 minutes.
            cache.set(key, result, cache_seconds if result.get("ok") else 120)
        except Exception:
            pass
    return result


def find_matching_listing_link(page: dict, title: str, company: str) -> str | None:
    """Public wrapper for matching a vacancy link by title and company."""
    return _find_matching_listing_link(page, title, company)


def source_from_url(url: str) -> str:
    """Return a human-readable source label based on the actual URL host."""
    host = (urlparse(str(url or "")).netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    known = {
        "agency.lk": "Agency.lk",
        "itpro.lk": "ITPro.lk",
        "linkedin.com": "LinkedIn",
        "alion.io": "Alion",
    }
    return known.get(host, host or "Unknown source")
