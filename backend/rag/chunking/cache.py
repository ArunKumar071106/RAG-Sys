"""Remembers the chunks of every website page, so a refresh chunks only new and modified pages.

One line per page in processed/chunk_cache.jsonl: the page's id, its key and its chunks, as they were
before the duplicate check across pages. The key covers everything the chunks are made from; the crawl
date and the page's copies elsewhere do not change them, so those are filled in when chunks are reused.
A missing or damaged line only means that its page is chunked again.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from rag.chunking.text_chunker import CHUNKER_VERSION, StructureAwareChunker
from rag.models import PageDocument, TextChunk
from rag.utils import sha256_text, write_jsonl

log = logging.getLogger(__name__)


class ChunkCache:
    def __init__(self, path: Path, chunker: StructureAwareChunker, full: bool = False):
        """``full``: chunk every page again, whatever is remembered."""
        self.path = path
        self.chunker = chunker
        self.previous: dict[str, tuple[str, list]] = {} if full else self._read()
        self.current: dict[str, dict] = {}
        self.new = self.modified = self.reused = 0

    def _read(self) -> dict[str, tuple[str, list]]:
        if not self.path.exists():
            return {}
        entries: dict[str, tuple[str, list]] = {}
        damaged = 0
        with self.path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                    entries[entry["doc_id"]] = (entry["key"], [TextChunk.model_validate(c) for c in entry["chunks"]])
                except (ValueError, KeyError, TypeError):
                    damaged += bool(line.strip())
        if damaged:
            log.warning("%d lines of %s could not be read; their pages are chunked again", damaged, self.path.name)
        return entries

    def _key(self, doc: PageDocument) -> str:
        c = self.chunker
        rules = f"{CHUNKER_VERSION}|{c.chunk_size}|{c.overlap}|{c.min_tokens}|{c.small_section_tokens}"
        # an unknown new field of the page counts as a change; these four never reach the chunks' text
        return sha256_text(rules + doc.model_dump_json(exclude={"links", "images", "content_hash", "fetched_at"}))

    def chunk_document(self, doc: PageDocument, duplicate_urls: list[str] | None = None) -> list[TextChunk]:
        key = self._key(doc)
        old = self.previous.get(doc.doc_id)
        if old and old[0] == key:
            self.reused += 1
            chunks = [c.model_copy(update={"duplicate_urls": list(duplicate_urls or []),
                                           "metadata": {**c.metadata, "fetched_at": doc.fetched_at}}) for c in old[1]]
        else:
            if old:
                self.modified += 1
            else:
                self.new += 1
            chunks = self.chunker.chunk_document(doc, duplicate_urls)
        # written out now: the duplicate check across pages changes the chunks afterwards
        self.current[doc.doc_id] = {"doc_id": doc.doc_id, "key": key, "chunks": [c.model_dump() for c in chunks]}
        return chunks

    def save(self) -> dict[str, int]:
        """Keep this run's pages for the next one. Returns how many were new, modified, reused and removed."""
        write_jsonl(self.path, self.current.values())
        return {"new": self.new, "modified": self.modified, "reused": self.reused,
                "removed": len(self.previous.keys() - self.current.keys())}
