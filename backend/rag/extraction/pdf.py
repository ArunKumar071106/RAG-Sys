"""Reading PDFs: text pages, scanned pages (OCR), and the headings inside them.

The crawler takes the text layer out of every page. Pages without one are photos of paper (signed
notices, committee lists): the crawler keeps the file, and the extraction stage reads those pages with
OCR. What OCR read is cached by the file's content, so the monthly refresh only reads new scans.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from rag.models import Block

log = logging.getLogger(__name__)

PAGE_BREAK = "\f"  # between the pages of RawPage.text
MIN_PAGE_CHARS = 40  # a page with less text than this is a scan (or a photo with a page number)
_PDFIUM_LOCK = threading.Lock()  # PDFium is not thread-safe
_MAX_SIDE = 2200  # pixels: large posters are scaled down, or one page could take minutes and gigabytes


# ------------------------------------------------------------------ the text layer
def read_pages(data: bytes, max_pages: int = 500) -> list[str]:
    """The text of each page ("" for a scanned one). Raises when the file is damaged or encrypted."""
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(data)
        try:
            pages = []
            for index in range(min(len(pdf), max_pages)):
                page = pdf[index]
                text_page = page.get_textpage()
                text = text_page.get_text_range()
                text_page.close()
                page.close()
                pages.append(re.sub(r"\r\n?", "\n", text).replace(PAGE_BREAK, "\n").replace("\ufffe", "").strip())
            if len(pdf) > max_pages:
                log.warning("PDF has %d pages; only the first %d are read", len(pdf), max_pages)
            return pages
        finally:
            pdf.close()


def metadata_title(data: bytes) -> str:
    """The title stored in the PDF, unless it is a leftover of the program that made it."""
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(data)
        try:
            title = (pdf.get_metadata_dict().get("Title") or "").strip()
        finally:
            pdf.close()
    junk = re.search(r"^(microsoft (word|powerpoint|excel|office)|untitled|slide\s*\d|presentation|document\d*$|scan)|"
                     r"\.(docx?|pptx?|xlsx?|pdf|indd|cdr|ai|psd|jpe?g|png|rtf)$", title, re.I)
    return "" if junk or not re.search(r"[A-Za-z]{3}", title) else title


def scan_name(data: bytes) -> str:
    """The file name of a kept scan: the same content is only read once, at any address."""
    return hashlib.sha256(data).hexdigest()[:32] + ".pdf"


def scanned_pages(pages: list[str]) -> list[int]:
    return [i for i, text in enumerate(pages) if len(text.strip()) < MIN_PAGE_CHARS]


# ------------------------------------------------------------------ scanned pages
def _render(path: Path, index: int, target: Path) -> None:
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            page = pdf[index]
            scale = min(2.0, _MAX_SIDE / max(page.get_width(), page.get_height(), 1))
            page.render(scale=scale).to_pil().convert("RGB").save(target)
            page.close()
        finally:
            pdf.close()


class PdfOcr:
    """Reads the scanned pages of the crawled PDFs, within a time budget for the whole run."""

    def __init__(self, engine, cache_dir: Path, max_pages: int = 40, max_minutes: float = 120):
        self.engine = engine
        self.cache_dir = Path(cache_dir)
        self.max_pages = max_pages  # per file
        self.deadline = time.monotonic() + max_minutes * 60
        self.pages_read = 0
        self.unfinished: list[str] = []  # files left for the next run when the time was up

    def read(self, path: Path, pages: list[str]) -> list[str]:
        """``pages`` with the scanned ones filled in."""
        wanted = scanned_pages(pages)[:self.max_pages]
        if not wanted or getattr(self.engine, "name", "none") == "none":
            return pages
        cache = self.cache_dir / f"{path.stem}.json"  # the crawler names the file after its content
        try:
            known = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        result, changed, finished = list(pages), False, True
        with tempfile.TemporaryDirectory() as folder:
            for index in wanted:
                key = str(index)
                if key not in known:
                    if time.monotonic() > self.deadline:
                        self.unfinished.append(path.name)
                        finished = False
                        break
                    if not path.exists():
                        finished = False
                        break
                    image = Path(folder) / "page.png"
                    try:
                        _render(path, index, image)
                        known[key] = self.engine.read(image).text
                    except Exception as exc:  # one bad page must not lose the others
                        log.warning("Could not read page %d of %s: %s", index + 1, path.name, exc)
                        known[key] = ""
                    self.pages_read += 1
                    changed = True
                if len(known[key]) > len(result[index]):
                    result[index] = known[key]
        if changed:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
        if finished:
            path.unlink(missing_ok=True)  # its text is kept; the scans of a whole website would fill the disk
        return result


# ------------------------------------------------------------------ words OCR glued together
_SMALL_WORDS = {"of", "in", "to", "the", "and", "is", "for", "by", "as", "at", "on", "are", "with", "from", "this", "per",
                "or", "be", "all", "will", "that"}


class WordSplitter:
    """OCR drops spaces ("Establishmentof SC/STCommittee"), and a glued word is never found. It is split only
    into words the website itself uses, and only at a small word or a capital, so names stay whole."""

    def __init__(self, texts: Iterable[str], min_count: int = 3):
        counts = Counter(w for text in texts for w in re.findall(r"[a-z]{2,}", text.lower()))
        self.words = {w for w, n in counts.items() if n >= min_count and len(w) >= 4}
        self.known = {w for w, n in counts.items() if n >= min_count} | _SMALL_WORDS

    def _parts(self, word: str) -> list[str] | None:
        """The fewest website words that make up the word, at least one of them a small word ("tothe": both)."""
        low = word.lower()
        best: list[list[str] | None] = [[]] + [None] * len(low)
        for end in range(1, len(low) + 1):
            for start in range(max(0, end - 20), end):
                if best[start] is None:
                    continue
                piece = low[start:end]
                if piece in _SMALL_WORDS or piece in self.words:
                    option = best[start] + [word[start:end]]
                    if best[end] is None or len(option) < len(best[end]):
                        best[end] = option
        found = best[-1]
        if not found or len(found) < 2 or not any(p.lower() in _SMALL_WORDS for p in found):
            return None
        return found

    def _fix(self, match: re.Match) -> str:
        word = match.group(0)
        if word.lower() in self.known:
            return word
        # "inAICTE", "STCommittee", "AssistantProfessor": a capital starts a word the website uses
        for cut in re.finditer(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", word):
            left, right = word[:cut.start()], word[cut.start():]
            if left.lower() in self.known and (right.lower() in self.known or right.isupper()) \
                    or right.lower() in self.words and left.isupper():
                return f"{left} {right}"
        return " ".join(self._parts(word) or [word])

    def fix(self, text: str) -> str:
        def token(match: re.Match) -> str:
            part = match.group(0)
            if "@" in part or part.startswith("www.") or ("/" in part and "." in part):
                return part  # not inside e-mail and web addresses
            return re.sub(r"[A-Za-z]{5,}", self._fix, part)

        return re.sub(r"\S+", token, text)


# ------------------------------------------------------------------ headings
_NUMBERED_RE = re.compile(r"^\d{1,2}(\.\d{1,2}){1,3}\.?\s*[A-Z][A-Za-z].{2,}$")  # "3.10. Anti-Ragging Squad", not list item "3. ..."
_COURSE_RE = re.compile(r"^([A-Z]{2,3}\d{4}\s+[A-Z][A-Z &,:()/-]{6,}?)(\s+L\s+T\s+P\s+C|\s+\d(\s+\d){2,3})?$")  # a syllabus: "CS3491 ARTIFICIAL ..."
_PART_RE = re.compile(r"^(SEMESTER|ANNEXURE|CHAPTER|APPENDIX)\s*[-:]?\s*[IVX\d]{1,4}\b.{0,60}$")


def _looks_like_heading(line: str) -> bool:
    if _COURSE_RE.match(line) or _PART_RE.match(line):
        return True
    letters = re.sub(r"[^A-Za-z]", "", line)
    if not 5 <= len(letters) or len(line) > 90 or len(line.split()) > 12 or re.search(r"[@|]|\d{4,}|https?:", line):
        return False
    if line.rstrip().endswith((",", ";", ".", "-")) or len(letters) < 0.6 * len(line.replace(" ", "")):
        return False
    capitals = letters.isupper() and len(re.findall(r"[A-Z]{4,}", line)) >= 2 and not re.match(r"\d+[.)]?\s", line)
    return capitals or bool(_NUMBERED_RE.match(line)) and not line.rstrip()[-1].isdigit()


def _repeated_lines(pages: list[list[str]]) -> set[str]:
    """Page headers and footers: the same first or last lines on many pages."""
    if len(pages) < 4:
        return set()
    counts = Counter(key for lines in pages for key in {_line_key(x) for x in lines[:3] + lines[-3:]})
    return {key for key, n in counts.items() if key and n >= max(3, len(pages) * 0.3)}


def _line_key(line: str) -> str:
    return re.sub(r"[\d\W_]+", " ", line).strip().lower()


def pdf_blocks(pages: list[str], title: str) -> list[Block]:
    """The pages as text blocks under the document's own headings, page headers and footers left out."""
    split = [[re.sub(r"[ \t]+", " ", line).strip() for line in page.split("\n")] for page in pages]
    repeated = _repeated_lines([[line for line in lines if line] for lines in split])
    seen: set[str] = set()
    kept: list[tuple[int, str]] = []  # (paragraph number, line)
    number = 0
    for page_lines in split:
        number += 1
        lines = []
        for line in page_lines:
            if line:
                lines.append((number, line))
            else:
                number += 1  # a blank line ends a paragraph, as the end of a page does
        for position, (paragraph, line) in enumerate(lines):
            key = _line_key(line)
            if key in repeated and (position < 3 or position >= len(lines) - 3):
                if key in seen:
                    continue
                seen.add(key)  # once is enough
            if re.search(r"\w", line) and not re.fullmatch(r"(page\s*)?\d{1,4}(\s*(of|/)\s*\d+)?", line, re.I):
                kept.append((paragraph, line))

    # the same line again and again is a table's header ("CODE COURSE TITLE"), not a section
    often = {key for key, n in Counter(_line_key(line) for _, line in kept).items() if n > 3}
    marks = [_looks_like_heading(line) and (_line_key(line) not in often | repeated or bool(_COURSE_RE.match(line) or _PART_RE.match(line)))
             for _, line in kept]
    # a syllabus: everything under a course ("UNIT II ...") belongs to it, and must keep its name to be found
    if sum(bool(_COURSE_RE.match(line)) for _, line in kept) >= 5:
        marks = [bool(_COURSE_RE.match(line) or _PART_RE.match(line)) for _, line in kept]
    # A list in capitals (students' names) is not a list of headings: a heading has text under it.
    heading = [mark and i + 1 < len(kept) and not marks[i + 1] and (i == 0 or not marks[i - 1] or i < 2 or not marks[i - 2])
               for i, mark in enumerate(marks)]
    if sum(heading) > max(3, 0.2 * len(kept)):
        heading = [False] * len(kept)

    blocks: list[Block] = [Block(type="heading", text=title, level=1, heading_path=[title])]
    path, body, body_part = [title], [], 0

    def flush() -> None:
        if body:
            blocks.append(Block(type="text", text="\n".join(body), heading_path=list(path)))
            body.clear()

    for (number, line), is_heading in zip(kept, heading):
        if is_heading:
            flush()
            if course := _COURSE_RE.match(line):
                line = course.group(1)  # without "L T P C"
            path = [title, line]
            blocks.append(Block(type="heading", text=line, level=2, heading_path=list(path)))
            continue
        if number != body_part:  # long sections are cut between paragraphs first
            flush()
            body_part = number
        body.append(line)
    flush()
    return blocks
