"""The monthly refresh chunks only new and modified pages, with the same result as chunking everything."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from rag.admin_answers import AnswerStore
from rag.chunking.stage import run_chunking
from rag.chunking.text_chunker import StructureAwareChunker
from rag.models import Block, PageDocument
from rag.refresh import RefreshResult
from rag.utils import read_json, write_jsonl


def page(name: str, text: str, title: str = "", level: int = 2, fetched_at: str = "2026-11-01") -> PageDocument:
    heading = f"About {name}"
    return PageDocument(doc_id=name, url=f"https://c.example/{name}/", title=title or name.title(), fetched_at=fetched_at, blocks=[
        Block(type="heading", text=heading, level=level, heading_path=[heading]),
        Block(type="text", text=text, heading_path=[heading])])


@pytest.fixture
def chunked(monkeypatch):
    """The ids of the pages that went through the chunker."""
    ids: list[str] = []
    original = StructureAwareChunker.chunk_document

    def spy(self, doc, duplicate_urls=None):
        ids.append(doc.doc_id)
        return original(self, doc, duplicate_urls)

    monkeypatch.setattr(StructureAwareChunker, "chunk_document", spy)
    return ids


@pytest.fixture
def refresh(settings, chunked):
    """Chunk these pages like a refresh does; returns the pages chunked, after checking the result is what
    chunking everything gives, byte for byte."""
    def run(docs, duplicates=(), full=False) -> list[str]:
        write_jsonl(settings.documents_file, docs)
        write_jsonl(settings.processed_dir / "duplicate_pages.jsonl", [{"url": u, "duplicates": d} for u, d in duplicates])
        chunked.clear()
        run_chunking(settings, full=full)
        done = [i for i in chunked if not i.startswith("admin-")]
        result, cache = settings.chunks_file.read_bytes(), settings.chunk_cache_file.read_bytes()
        settings.chunk_cache_file.unlink()
        run_chunking(settings)
        assert settings.chunks_file.read_bytes() == result
        settings.chunk_cache_file.write_bytes(cache)
        return done

    return run


def stats(settings) -> dict:
    status = read_json(settings.status_file)["chunk"]
    return {k: status[f"pages_{k}"] for k in ("new", "modified", "reused", "removed")}


HOSTEL = page("hostel", "Separate hostels for boys and girls are on the campus.")
BUS = page("bus", "The college bus from Madurai starts at 6:50 AM.")
FEES = page("fees", "The tuition fee is Rs. 60,000 a year.")


def test_only_new_and_modified_pages_are_chunked(settings, refresh):
    AnswerStore(settings.data_dir / "admin").save("Is there a guest house?", "Yes, near the gate.")
    assert refresh([HOSTEL, BUS, FEES]) == ["hostel", "bus", "fees"]  # the first time: everything
    assert refresh([HOSTEL, BUS, FEES]) == []
    edited = page("bus", "The college bus from Madurai starts at 7:00 AM.")
    library = page("library", "The library is open from 9 AM to 5 PM.")
    assert refresh([edited, FEES, library]) == ["bus", "library"]  # the hostel page is gone from the website
    text = settings.chunks_file.read_text(encoding="utf-8")
    assert "7:00 AM" in text and "6:50 AM" not in text and "Separate hostels" not in text and "near the gate" in text
    cached = [json.loads(line)["doc_id"] for line in settings.chunk_cache_file.read_text(encoding="utf-8").splitlines()]
    assert cached == ["bus", "fees", "library"]


def test_the_numbers_are_recorded(settings, refresh):
    refresh([HOSTEL, BUS])
    write_jsonl(settings.documents_file, [page("bus", "New times."), FEES, page("news", "Admissions are open.")])
    run_chunking(settings)
    assert stats(settings) == {"new": 2, "modified": 1, "reused": 0, "removed": 1}
    run_chunking(settings)
    assert stats(settings) == {"new": 0, "modified": 0, "reused": 3, "removed": 0}


def test_a_new_title_or_heading_level_counts_as_modified(refresh):
    text = "The library is open from 9 AM to 5 PM."
    refresh([page("library", text)])
    assert refresh([page("library", text, title="Central Library")]) == ["library"]
    assert refresh([page("library", text, title="Central Library", level=3)]) == ["library"]


def test_a_page_read_again_without_changes_only_gets_the_new_date(settings, refresh):
    refresh([HOSTEL])
    again = HOSTEL.model_copy(update={"fetched_at": "2026-12-01"})
    assert refresh([again]) == []
    assert '"fetched_at": "2026-12-01"' in settings.chunks_file.read_text(encoding="utf-8")
    assert refresh([again], duplicates=[(HOSTEL.url, ["https://c.example/hostel-old/"])]) == []
    assert "hostel-old" in settings.chunks_file.read_text(encoding="utf-8")
    assert refresh([again]) == []  # the copy of the page is gone again
    assert "hostel-old" not in settings.chunks_file.read_text(encoding="utf-8")


def test_other_chunk_settings_or_rules_chunk_everything_again(settings, refresh, monkeypatch):
    refresh([HOSTEL, BUS])
    settings.chunk_size_tokens -= 50
    assert refresh([HOSTEL, BUS]) == ["hostel", "bus"]
    monkeypatch.setattr("rag.chunking.cache.CHUNKER_VERSION", 999)
    assert refresh([HOSTEL, BUS]) == ["hostel", "bus"]


def test_the_same_text_on_two_pages_comes_back_when_the_first_page_goes(settings, refresh):
    first, second = (page(n, "Ragging is strictly prohibited on the campus.") for n in ("rules", "notice"))
    second.blocks[0] = first.blocks[0]  # the same words on both pages: one chunk, naming both
    refresh([first, second])
    chunks = [json.loads(line) for line in settings.chunks_file.read_text(encoding="utf-8").splitlines()]
    assert [c["doc_id"] for c in chunks] == ["rules"] and chunks[0]["duplicate_urls"] == [second.url]
    assert refresh([second]) == []
    chunks = [json.loads(line) for line in settings.chunks_file.read_text(encoding="utf-8").splitlines()]
    assert [c["doc_id"] for c in chunks] == ["notice"] and chunks[0]["duplicate_urls"] == []


def test_a_damaged_or_missing_file_and_full_chunk_everything(settings, refresh):
    docs = [HOSTEL, BUS, FEES]
    refresh(docs)
    lines = settings.chunk_cache_file.read_text(encoding="utf-8").splitlines()
    settings.chunk_cache_file.write_text("\n".join([lines[0], lines[1][:40], "[]", lines[2]]), encoding="utf-8")
    assert refresh(docs) == ["bus"]  # only the page whose line is damaged
    settings.chunk_cache_file.write_bytes(b"\xff\xfe\x00 not json")
    assert refresh(docs) == ["hostel", "bus", "fees"]
    settings.chunk_cache_file.unlink()
    assert refresh(docs) == ["hostel", "bus", "fees"]
    assert refresh(docs, full=True) == ["hostel", "bus", "fees"]


def test_full_reaches_the_chunk_stage(settings, chunked, monkeypatch):
    from rag import cli

    write_jsonl(settings.documents_file, [HOSTEL])
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    for arguments, expected in ((["chunk"], ["hostel"]), (["chunk"], []), (["chunk", "--full"], ["hostel"])):
        chunked.clear()
        assert cli.main(arguments) == 0
        assert chunked == expected


def test_the_refresh_email_says_what_was_chunked():
    now = datetime.now(timezone.utc)

    def text(**chunking) -> str:
        return RefreshResult(True, now, now, report={"documents": 2031, "chunking": chunking}).text()

    assert "Pages chunked:         12 new, 5 modified (2014 reused)" in text(new=12, modified=5, reused=2014, removed=3)
    assert "Pages chunked:         all 2031" in text(new=2031, modified=0, reused=0, removed=0)
    assert "Pages chunked" not in RefreshResult(True, now, now, report={"documents": 5}).text()
