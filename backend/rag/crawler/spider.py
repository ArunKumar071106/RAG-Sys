"""Scrapy spider for the official AAACET website.

* Stays on the allowed domains.
* Obeys robots.txt (ROBOTSTXT_OBEY) and uses polite delays/AutoThrottle.
* Yields one item per HTML page or PDF; binary assets are skipped here
  (images are downloaded later by the image stage with their own limits).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import scrapy
from scrapy.http import Response, TextResponse

from rag.extraction.pdf import PAGE_BREAK, metadata_title, read_pages, scan_name, scanned_pages
from rag.utils import is_allowed_host, normalize_url, utc_now

log = logging.getLogger(__name__)

SKIP_EXT_RE = re.compile(
    r"\.(jpe?g|png|gif|webp|bmp|svg|ico|tiff?|avif|css|js|json|xml|zip|rar|7z|gz|tar|mp4|mp3|avi|mov|wmv|webm|"
    r"doc|docx|xls|xlsx|ppt|pptx|exe|apk|woff2?|ttf|eot)$",
    re.I,
)
SKIP_PATH_RE = re.compile(
    r"/(wp-admin|wp-login|wp-json|feed|xmlrpc|cgi-bin|cdn-cgi|login|logout|cart|checkout)(/|$)|[?&](replytocom|share)=|"
    # archive listings only repeat post excerpts; the posts themselves are crawled
    r"/(category|tag|author)/|/page/\d+/?$|"
    # WordPress date archives: /2025/ /2025/10/ /2025/10/17/
    r"^https?://[^/]+/\d{4}/(\d{2}/){0,2}$",
    re.I,
)


class AaacetSpider(scrapy.Spider):
    name = "aaacet"

    def __init__(self, start_urls: list[str], allowed_domains: list[str], max_pages: int = 3000,
                 include_pdfs: bool = True, max_pdf_bytes: int = 15 * 1024 * 1024, use_sitemaps: bool = True,
                 follow_links: bool = True, pdf_max_pages: int = 500, scans_dir: str | Path | None = None, **kwargs):
        super().__init__(**kwargs)
        self.start_urls = start_urls
        self.allowed_domains = allowed_domains
        self.max_pages = max_pages
        self.include_pdfs = include_pdfs
        self.max_pdf_bytes = max_pdf_bytes
        self.pdf_max_pages = pdf_max_pages
        self.scans_dir = Path(scans_dir) if scans_dir else None  # where PDFs with scanned pages are kept; None: skip them
        self.use_sitemaps = use_sitemaps
        self.follow_links = follow_links
        self.pages_seen = 0

    async def start(self):
        for url in self.start_urls:
            yield scrapy.Request(url, callback=self.parse, meta={"depth": 0}, priority=100)
        if self.use_sitemaps:
            # robots.txt usually names the sitemap; WordPress always serves /wp-sitemap.xml
            for url in self.start_urls:
                root = url.split("/", 3)[:3]
                base = "/".join(root)
                yield scrapy.Request(f"{base}/robots.txt", callback=self.parse_robots, dont_filter=True,
                                     meta={"base": base, "dont_obey_robotstxt": True})

    def parse_robots(self, response: Response):
        sitemaps = []
        if isinstance(response, TextResponse) and response.status == 200:
            sitemaps = [line.split(":", 1)[1].strip() for line in response.text.splitlines()
                        if line.lower().startswith("sitemap:")]
        for url in sitemaps or [f"{response.meta['base']}/wp-sitemap.xml", f"{response.meta['base']}/sitemap.xml"]:
            if is_allowed_host(url, self.allowed_domains):
                yield scrapy.Request(url, callback=self.parse_sitemap, meta={"depth": 0})

    @staticmethod
    def _sitemap_priority(sitemap_url: str) -> int:
        """Main pages first, then other content types (departments, labs), news posts last,
        so a page cap never cuts off the pages that matter most."""
        if re.search(r"posts-page-\d+\.xml", sitemap_url):
            return 50
        if re.search(r"posts-post-\d+\.xml", sitemap_url):
            return 0
        return 20

    def parse_sitemap(self, response: Response):
        """Follow sitemap indexes and queue every listed page (pages are still filtered by _should_follow)."""
        from scrapy.utils.sitemap import Sitemap

        try:
            sitemap = Sitemap(response.body)
        except Exception:
            log.warning("Could not parse sitemap %s", response.url)
            return
        for entry in sitemap:
            loc = entry.get("loc", "").strip()
            if not loc:
                continue
            loc = response.urljoin(loc)
            if sitemap.type == "sitemapindex":
                if is_allowed_host(loc, self.allowed_domains):
                    yield scrapy.Request(loc, callback=self.parse_sitemap, meta={"depth": 0}, priority=90)
            else:
                url = normalize_url(loc)
                if self._should_follow(url):
                    yield scrapy.Request(url, callback=self.parse, meta={"depth": 1},
                                         priority=self._sitemap_priority(response.url))

    def _should_follow(self, url: str) -> bool:
        if not url.startswith(("http://", "https://")):
            return False
        if not is_allowed_host(url, self.allowed_domains):
            return False
        path = url.split("?", 1)[0]
        if SKIP_PATH_RE.search(url):
            return False
        if path.lower().endswith(".pdf"):
            return self.include_pdfs
        return not SKIP_EXT_RE.search(path)

    def parse(self, response: Response):
        if self.pages_seen >= self.max_pages:
            return
        content_type = response.headers.get("Content-Type", b"").decode("latin-1").lower()
        url = normalize_url(response.url)
        depth = response.meta.get("depth", 0)

        if "application/pdf" in content_type or url.lower().endswith(".pdf"):
            item = self._pdf_item(response, url, depth)
            if item:
                self.pages_seen += 1
                yield item
            return

        if not isinstance(response, TextResponse) or "html" not in content_type and content_type:
            return

        self.pages_seen += 1
        yield {
            "url": url,
            "status": response.status,
            "content_type": "text/html",
            "html": response.text,
            "title": (response.css("title::text").get() or "").strip(),
            "depth": depth,
            "fetched_at": utc_now(),
        }

        if not self.follow_links:
            return
        for href in response.css("a::attr(href)").getall():
            href = href.strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            next_url = normalize_url(href, response.url)
            if self._should_follow(next_url):
                meta = {"depth": depth + 1}
                if next_url.split("?", 1)[0].lower().endswith(".pdf"):
                    meta["download_timeout"] = 180  # a 30 MB report from a slow website
                yield response.follow(next_url, callback=self.parse, meta=meta)

    def _pdf_item(self, response: Response, url: str, depth: int) -> dict | None:
        if not self.include_pdfs:
            return None
        if len(response.body) > self.max_pdf_bytes:
            log.warning("Skipped PDF %s: %.0f MB is over the limit", url, len(response.body) / 1024 / 1024)
            return None
        try:
            pages = read_pages(response.body, self.pdf_max_pages)
            title = metadata_title(response.body)
        except Exception as exc:  # corrupt / encrypted PDFs
            log.warning("Could not read PDF %s: %s", url, exc)
            return None
        pdf_file = ""
        if self.scans_dir and scanned_pages(pages):
            # reading scans takes seconds a page: the extraction stage does it, not the crawl
            pdf_file = scan_name(response.body)
            self.scans_dir.mkdir(parents=True, exist_ok=True)
            (self.scans_dir / pdf_file).write_bytes(response.body)
        if not any(pages) and not pdf_file:
            return None
        return {
            "url": url,
            "status": response.status,
            "content_type": "application/pdf",
            "html": "",
            "text": PAGE_BREAK.join(pages),
            "pdf_file": pdf_file,
            "title": title,
            "depth": depth,
            "fetched_at": utc_now(),
        }
