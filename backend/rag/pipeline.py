"""Run pipeline stages in order. Shared by the CLI and the admin reindex endpoint."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from rag.config import BACKEND_DIR, Settings
from rag.utils import read_json, update_status, utc_now

log = logging.getLogger(__name__)

STAGES = ("crawl", "extract", "images", "chunk", "answers", "index")  # "answers": only the admin answers re-chunked


def run_crawl_subprocess(settings: Settings, urls_file: str | None = None) -> None:
    """Scrapy's reactor can't restart in-process, so crawls always run in a child process."""
    env = dict(os.environ)
    if urls_file:
        env["RAG_CRAWL_URLS_FILE"] = urls_file
    env["DATA_DIR"] = str(settings.data_dir)
    env["CRAWL_START_URLS"] = ",".join(settings.crawl_start_urls)
    env["CRAWL_ALLOWED_DOMAINS"] = ",".join(settings.crawl_allowed_domains)
    env["CRAWL_MAX_PAGES"] = str(settings.crawl_max_pages)
    env["CRAWL_DELAY_SECONDS"] = str(settings.crawl_delay_seconds)
    env["CRAWL_OBEY_ROBOTS"] = str(settings.crawl_obey_robots).lower()
    env["CRAWL_USE_SITEMAPS"] = str(settings.crawl_use_sitemaps).lower()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(BACKEND_DIR), env.get("PYTHONPATH", "")]))
    result = subprocess.run([sys.executable, "-m", "rag.crawler.run"], env=env, cwd=str(BACKEND_DIR))
    if result.returncode != 0:
        update_status(settings.status_file, "crawl", state="failed", finished_at=utc_now())
        raise RuntimeError("Crawl failed or returned no pages; see logs")


class RefreshTooSmall(RuntimeError):
    """A new crawl found far fewer pages than last time; the previous knowledge base was kept."""


def _line_count(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as handle:
        return sum(1 for line in handle if line.strip())


class _ShrinkGuard:
    """Keeps a copy of the crawl and knowledge-base files while the website is crawled again, and puts it back
    when the new crawl is far smaller than the last one (the site was down, a page limit was set too low...),
    so a bad night never deletes most of what the assistant knows."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.ratio = settings.refresh_min_ratio
        self.files = [settings.pages_file, settings.documents_file, settings.images_file, settings.chunks_file,
                      settings.image_chunks_file]
        self.backup_dir = settings.data_dir / "before_refresh"
        self.before = {path: _line_count(path) for path in self.files}

    @property
    def active(self) -> bool:
        return self.ratio > 0 and self.before[self.settings.documents_file] > 0

    def save(self) -> None:
        if not self.active:
            return
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        for path in self.files:
            if path.exists():
                shutil.copy2(path, self.backup_dir / f"{path.parent.name}_{path.name}")

    def check(self, path: Path, what: str) -> None:
        if not self.active or not self.before[path]:
            return
        now, before = _line_count(path), self.before[path]
        if now >= self.ratio * before:
            return
        self.restore()
        raise RefreshTooSmall(
            f"The new crawl found only {now} {what}, far fewer than the {before} last time (under "
            f"{self.ratio:.0%}). The previous knowledge base was kept. Check that the website is up and that "
            f"CRAWL_MAX_PAGES in .env is large enough (it is {self.settings.crawl_max_pages}).")

    def restore(self) -> None:
        for path in self.files:
            copy = self.backup_dir / f"{path.parent.name}_{path.name}"
            if copy.exists():
                shutil.copy2(copy, path)
        log.warning("Refresh: restored the previous crawl and knowledge base")

    def done(self) -> None:
        shutil.rmtree(self.backup_dir, ignore_errors=True)


def _limits_reached(settings: Settings, stages: tuple[str, ...]) -> dict:
    """The limits that left a part of the website out of this run, for the refresh email."""
    status = read_json(settings.status_file)
    limits: dict = {}
    if "crawl" in stages and status.get("crawl", {}).get("limit_reached"):
        limits["pages"] = {"used": settings.crawl_max_pages}
    on_website = status.get("images", {}).get("on_website", 0)
    if "images" in stages and on_website > settings.image_max_count:
        limits["images"] = {"used": settings.image_max_count, "on_website": on_website}
    return limits


def run_pipeline(settings: Settings, stages: tuple[str, ...] = STAGES, full: bool = False, store=None, embedder=None) -> dict:
    from rag.chunking.stage import run_chunking
    from rag.extraction.stage import run_extraction
    from rag.images.stage import run_image_stage

    report: dict = {}
    settings.ensure_dirs()
    guard = _ShrinkGuard(settings) if "crawl" in stages and not full else None
    if guard:
        guard.save()
    for stage in STAGES:
        if stage not in stages:
            continue
        log.info("=== stage: %s ===", stage)
        if stage == "crawl":
            run_crawl_subprocess(settings)
            if guard:
                guard.check(settings.pages_file, "pages")
        elif stage == "extract":
            report["documents"] = len(run_extraction(settings))
            if guard:
                guard.check(settings.documents_file, "documents")
        elif stage == "images":
            report["images"] = len(run_image_stage(settings))
        elif stage == "chunk":
            report["chunks"] = len(run_chunking(settings, full=full))
            done = read_json(settings.status_file).get("chunk", {})
            report["chunking"] = {k: done.get(f"pages_{k}", 0) for k in ("new", "modified", "reused", "removed")}
        elif stage == "answers":
            from rag.admin_answers import merge_answer_chunks

            report["answer_chunks"] = merge_answer_chunks(settings)
        elif stage == "index":
            from rag.embeddings import get_embedder
            from rag.index.indexer import Indexer
            from rag.index.qdrant_store import QdrantStore

            own_store = store is None
            store = store or QdrantStore.from_settings(settings)
            try:
                report["index"] = Indexer(settings, embedder or get_embedder(settings), store).run(full=full)
            finally:
                if own_store:
                    store.close()
    if guard:
        guard.done()
    if limits := _limits_reached(settings, stages):
        report["limits"] = limits
    return report
