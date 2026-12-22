"""Extraction stage: raw pages (JSONL) -> cleaned documents (JSONL)."""

from __future__ import annotations

import logging

from rag.config import Settings
from rag.extraction.boilerplate import drop_duplicate_documents, remove_repeated_blocks, strip_common_title_suffix
from rag.extraction.html_extractor import extract_html, extract_pdf_text, extract_site_chrome
from rag.extraction.pdf import PAGE_BREAK, PdfOcr, WordSplitter, scanned_pages
from rag.models import PageDocument, RawPage
from rag.utils import normalize_url, read_jsonl, update_status, write_jsonl

log = logging.getLogger(__name__)


def read_scans(settings: Settings, scans: list[RawPage], website_text: list[str]) -> list[RawPage]:
    """The PDFs with scanned pages, those pages read with OCR. The files are deleted once they are read."""
    from rag.images.ocr import get_ocr_engine

    ocr = PdfOcr(get_ocr_engine(settings.ocr_engine, settings.ocr_min_confidence), settings.pdf_ocr_cache_dir,
                 settings.pdf_ocr_max_pages, settings.pdf_ocr_max_minutes)
    splitter = WordSplitter(website_text)
    log.info("Reading %d PDFs with scanned pages (OCR)", len(scans))
    done: list[RawPage] = []
    for number, page in enumerate(scans, 1):
        pages = page.text.split(PAGE_BREAK)
        path = settings.scans_dir / page.pdf_file
        try:
            read = list(ocr.read(path, pages))
        except Exception:
            log.exception("Could not read the scanned PDF %s", page.url)
            read = list(pages)
        for index in scanned_pages(pages):
            read[index] = splitter.fix(read[index])
        done.append(page.model_copy(update={"text": PAGE_BREAK.join(read)}))
        if number % 25 == 0 or number == len(scans):
            log.info("Scanned PDFs: %d/%d (%d pages read now, the others were known)", number, len(scans), ocr.pages_read)
    if ocr.unfinished:
        log.warning("The time for reading scans was up: %d PDFs are left for the next refresh", len(ocr.unfinished))
    return done


def run_extraction(settings: Settings) -> list[PageDocument]:
    settings.ensure_dirs()
    docs: list[PageDocument] = []
    errors = 0
    home_urls = {normalize_url(u) for u in settings.crawl_start_urls}
    chrome_done = False
    scans: list[RawPage] = []
    website_text: list[str] = []  # the words of the website, to split the words OCR glued together

    def add_pdf(page: RawPage) -> None:
        doc = extract_pdf_text(page.text, page.url, page.title, page.fetched_at)
        if any(b.type != "heading" for b in doc.blocks):
            docs.append(doc)

    for number, page in enumerate(read_jsonl(settings.pages_file, RawPage), 1):
        if number % 250 == 0:
            log.info("Extracting: %d pages read", number)
        if page.status >= 400:
            continue
        try:
            if page.content_type.startswith("application/pdf"):
                website_text.append(page.text)
            if page.pdf_file:
                scans.append(page)
                continue
            if page.content_type.startswith("application/pdf"):
                add_pdf(page)
                continue
            else:
                doc = extract_html(page.html, page.url, settings.crawl_allowed_domains, page.fetched_at)
                if not chrome_done and normalize_url(page.url) in home_urls:
                    chrome = extract_site_chrome(page.html, page.url, settings.crawl_allowed_domains, page.fetched_at)
                    if chrome:
                        docs.append(chrome)
                        chrome_done = True
            docs.append(doc)
            website_text.append(doc.title + "\n" + "\n".join(b.text for b in doc.blocks))
        except Exception:  # one malformed page must not stop the stage
            errors += 1
            log.exception("Failed to extract %s", page.url)
    for page in read_scans(settings, scans, website_text) if scans else []:
        try:
            add_pdf(page)
        except Exception:
            errors += 1
            log.exception("Failed to extract %s", page.url)

    docs = strip_common_title_suffix(docs)
    docs = remove_repeated_blocks(docs, settings.boilerplate_page_ratio)
    unique, duplicates = drop_duplicate_documents(docs)
    write_jsonl(settings.documents_file, unique)
    write_jsonl(
        settings.processed_dir / "duplicate_pages.jsonl",
        [{"url": url, "duplicates": dups} for url, dups in duplicates.items()],
    )
    update_status(
        settings.status_file,
        "extract",
        documents=len(unique),
        duplicates=sum(len(v) for v in duplicates.values()),
        errors=errors,
        images_referenced=sum(len(d.images) for d in unique),
    )
    log.info("Extracted %d documents (%d duplicates, %d errors)", len(unique), sum(len(v) for v in duplicates.values()), errors)
    return unique


def load_duplicates(settings: Settings) -> dict[str, list[str]]:
    import json

    path = settings.processed_dir / "duplicate_pages.jsonl"
    result: dict[str, list[str]] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                result[row["url"]] = row["duplicates"]
    return result
