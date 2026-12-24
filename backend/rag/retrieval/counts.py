"""Numbers the website never states: how many, in total, by department, by year, the most.

"How many faculty have a doctorate?", "How many students did an internship?", "Which department organised the
most programmes?" The website has the rows (hundreds of tables, thousands of rows) but no totals, and the AI
model sees only the best few passages of it, so it cannot count. The rows are counted here instead, by the
program, when the knowledge base is loaded:

* a card for each page with tables: how many rows each table has and what a row is, the totals of number
  columns (seats, quantity, participants), and the rows by department, designation, year...;
* a card for the same page of several departments (internship, faculty-list, programs-organized): rows of each;
* a card for a folder of pages (/lab/): how many there are, and their names;
* a card for the college's faculty, where people and doctorates are counted (rag/faculty_counts.py).

A question that asks for a number gets the cards that match it as extra sources, each linking to its page.
The AI model puts the answer into words; it is told to use these numbers and never to count by itself.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from rag.index.bm25 import BM25Index, tokenize
from rag.models import RetrievedChunk, TextChunk
from rag.utils import strip_md_links

ID_PREFIX = "counts:"
MAX_CARDS = 4
MAX_CARD_CHARS = 3200
WHOLE_BOOST = 2.0
MIN_COVERAGE = 0.4  # share of the question's words (rare ones weigh more) a card must have

_COUNT_QUESTION_RE = re.compile(
    r"\bhow many\b|\bhow much\b(?!.*\bfees?\b)|\b(number|no|count|amount) of\b|\btotals?\b|\bcounts?\b|\bstrength\b|\boverall\b"
    r"|\b(most|highest|largest|biggest|maximum|max|least|lowest|fewest|smallest|minimum|average|percentage|ratio)\b"
    r"|\b(department|dept|year|branch|course)[- ]?wise\b|\bcompare\b|\bcomparison\b", re.I)
# words of the counting itself, not of what is counted
_COUNT_WORDS_RE = re.compile(
    r"\b(how|many|much|number|no|counts?|amount|totals?|overall|most|highest|largest|biggest|maximum|max|least|lowest|fewest|smallest"
    r"|minimum|average|percentage|ratio|wise|compare|comparison|college|aaacet|campus|department|departments|dept|entire|whole|so|far"
    r"|available|present|currently|now|till|until|there|persons?|people|members?|conducted|held|happened|got|done|did)\b", re.I)
_SAME = {  # the visitor's word -> the words of the website's tables
    r"\b(staffs?|teachers?|lecturers?|teaching|professors?|doctorates?|doctors?|dr|ph\.?\s?d)\b": "faculty",
    r"\b(placed|recruited|recruiters?|jobs?|offers?|companies|company)\b": "placement placed",
    r"\b(labs?|laborator(y|ies))\b": "lab laboratory",
    r"\b(bus|buses|routes?|vehicles?)\b": "bus route transport",
    r"\b(seats?|intake|strength)\b": "intake",
    r"\b(events?|programs?|programmes?|activities|workshops?|seminars?|symposiums?)\b": "program activity event organized",
    r"\binterns?(hips?)?\b": "internship",
    r"\b(mous?|agreements?|tie[- ]?ups?|collaborations?)\b": "mous",
}

_NUMBER_COLUMN_RE = re.compile(r"\b(intake|quantity|qty|seats|participants?|participated|beneficiaries|no\.? of|number of|total|volumes|titles)\b", re.I)
_DATE_COLUMN_RE = re.compile(r"\b(dates?|year of|academic year|period|duration)\b|^year$", re.I)
_SERIAL_RE = re.compile(r"^(s|sl|si|sr)?\s*(no|n|id|num|number)?$|register|^reg\b|enrol|\broll no", re.I)
_NAMING_RE = re.compile(r"\b(names?|title|particulars?|activity|activities|description|events?|equipments?|department|point)\b", re.I)
_TOTAL_ROW_RE = re.compile(r"^(grand |sub ?)?total$", re.I)
_NUMBERED_ROW_RE = re.compile(r"^\d{1,3}\.? \| \S")
_YEAR_RE = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
_NOTHING = {"", "-", "–", "—", "nil", "na", "n/a", "--"}


def is_count_question(*texts: str) -> bool:
    """Does a question ask for a number, a total or a comparison?"""
    return any(_COUNT_QUESTION_RE.search(text) for text in texts)


@dataclass
class _Table:
    heading: str
    rows: list[dict[str, str]] = field(default_factory=list)  # column (lower case) -> value
    names: dict[str, str] = field(default_factory=dict)  # column -> as the website writes it
    serials: list[int] = field(default_factory=list)  # the table's own numbering of its rows
    repeats: int = 0  # rows left out: the same name again

    @property
    def reliable(self) -> bool:
        """Do the rows agree with the table's own numbering (1..12, then 1..8 for the next year)? A table the
        website's text does not give row by row is not counted: a wrong total is worse than none."""
        if len(self.serials) < 3:
            return True
        lists: list[int] = [0]  # the last number of each list; a new list starts at 1
        for n in self.serials:
            lists = [*lists, n] if n == 1 else [*lists[:-1], max(lists[-1], n)]
        numbered = sum(lists)
        return abs(len(self.rows) + self.repeats - numbered) <= max(1, 0.1 * numbered)


@dataclass
class _Page:
    url: str
    title: str
    unit: str  # the department (or section) it belongs to
    doc_id: str
    tables: list[_Table] = field(default_factory=list)
    uncounted: list[str] = field(default_factory=list)  # headings of tables that cannot be counted reliably

    @property
    def rows(self) -> int:
        return sum(len(t.rows) for t in self.tables)


def _spelling(text: str) -> str:
    """Both spellings are on the website: "Programmes Organised", "Programs Organized"."""
    return re.sub(r"programme", "program", re.sub(r"rganis", "rganiz", text, flags=re.I), flags=re.I)


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .:–-")


def _row(line: str) -> dict[str, tuple[str, str]]:
    """"S.No: 1 | Name: A | Year: 2024" -> column (lower case, no punctuation) -> (column, value); {} for other lines."""
    cells = {}
    for cell in strip_md_links(line).split(" | "):
        label, sep, value = cell.partition(":")
        label = _tidy(label)
        if sep and 0 < len(label) <= 120:
            cells[_column(label)] = (label, _tidy(value))
    return cells if len(cells) >= 2 else {}


def _column(label: str) -> str:
    """"No. of Students Placed" and "No of Students Placed" are one column."""
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip() or label.lower()


def _numbered_row(line: str, header: list[str]) -> dict[str, tuple[str, str]]:
    """"3 | Red Hat Academy, Mumbai | 14/10/2019" under "Si.No | Name of the Organization | ...": all its cells when they
    match the header, else only its name."""
    if len(header) < 2 or not _NUMBERED_ROW_RE.match(line):
        return {}
    values = [_tidy(cell) for cell in strip_md_links(line).split(" | ")]
    # the cells do not match the header (a split column): only the name, which is before the split
    at = next((i for i, label in enumerate(header) if _NAMING_RE.search(_column(label)) and i < len(values)), 1)
    pairs = zip(header, values) if len(values) == len(header) else [(header[at], values[at])]
    return {_column(label): (label, value) for label, value in pairs}


def _pages(chunks: list[TextChunk]) -> list[_Page]:
    pages: dict[str, _Page] = {}
    tables: dict[tuple[str, tuple[str, ...]], _Table] = {}
    seen: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    headers: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    names: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    for chunk in sorted(chunks, key=lambda c: c.chunk_index):
        if not chunk.url.startswith("http"):
            continue  # the admin's own answers and files say their numbers themselves
        title = re.split(r"\s[–|-]\s", chunk.page_title)[0].strip()
        page = pages.get(chunk.url)
        if page is None:
            page = pages[chunk.url] = _Page(chunk.url, title, re.sub(r"\s*\(UG & PG\)", "", chunk.heading_path[0]) if chunk.heading_path else title,
                                            chunk.doc_id)
        key = (chunk.url, tuple(chunk.heading_path))
        # "... | 49 7. | 2024 ...": two rows on one line
        for line in re.sub(r"(?<=[^\s:|]) (?=\d{1,3}\. \| )", "\n", chunk.text).splitlines():
            if " | " not in line or line in seen.setdefault(key, set()):
                continue  # a long table is cut into overlapping chunks: the same line is the same row
            cells = _row(line)
            if not cells:
                first, *rest = (_tidy(cell) for cell in line.split(" | "))
                if rest and _SERIAL_RE.search(_column(first)) and not first[:1].isdigit():
                    headers[key] = [first, *rest]
                    continue
                cells = _numbered_row(line, headers.get(key, []))
                if not cells:
                    continue
            name = next((value.lower() for column, (_, value) in cells.items() if _NAMING_RE.search(column)), "")
            if any(_TOTAL_ROW_RE.match(value) for _, value in cells.values()):
                continue
            seen[key].add(line)
            if key not in tables:
                tables[key] = _Table(chunk.heading_path[-1] if chunk.heading_path else title)
                page.tables.append(tables[key])
            table = tables[key]
            serial = re.match(r"\d{1,3}(?=\.? \| )", line) or re.match(
                r"\d{1,3}$", next((value for column, (_, value) in cells.items() if _SERIAL_RE.search(column)), ""))
            if serial:
                table.serials.append(int(serial.group(0)))
            if _NUMBERED_ROW_RE.match(line) and name in names.setdefault(key, set()):
                table.repeats += 1  # the same organisation or event in the list of another year
                continue
            names.setdefault(key, set()).add(name)
            table.rows.append({name: value for name, (_, value) in cells.items()})
            for name, (label, _) in cells.items():
                table.names.setdefault(name, label)
    for page in pages.values():
        page.uncounted = [table.heading for table in page.tables if not table.reliable]
        page.tables = [table for table in page.tables if table.reliable]
    _name_departments(list(pages.values()))
    return list(pages.values())


def _numbers(table: _Table) -> dict[str, int]:
    """The totals of number columns: "INTAKE: 60", "Quantity: 12"."""
    totals = {}
    for column in table.names:
        if _SERIAL_RE.search(column) or not _NUMBER_COLUMN_RE.search(column):
            continue
        values = [row[column] for row in table.rows if row.get(column, "").lower() not in _NOTHING]
        numbers = [int(v.replace(",", "")) for v in values if re.fullmatch(r"\d{1,3}(,\d{3})+|\d{1,6}", v)]
        if numbers and len(numbers) >= 0.8 * len(values):
            totals[column] = sum(numbers)
    return totals


def _groups(table: _Table) -> list[str]:
    """The rows by year, and by the columns with few different values (department, designation, company)."""
    lines = []
    numbers = _numbers(table)
    for column, label in table.names.items():
        if _SERIAL_RE.search(column) or column in numbers:
            continue
        values = [row[column] for row in table.rows if row.get(column, "").lower() not in _NOTHING]
        if len(values) < 4 or all(re.fullmatch(r"[\d.,%\s]+", v) for v in values) and not _DATE_COLUMN_RE.search(column):
            continue
        if _DATE_COLUMN_RE.search(column):
            years = Counter(years[-1] for v in values if (years := _YEAR_RE.findall(v)))
            if len(years) > 1 and sum(years.values()) >= 0.6 * len(values):
                lines.append(f"by year ({label}): " + ", ".join(f"{y}: {n}" for y, n in sorted(years.items(), reverse=True)))
            continue
        spelled: dict[str, str] = {}
        counted = Counter()
        for value in values:
            key = re.sub(r"[^a-z0-9\u0B80-\u0BFF]", "", value.lower())
            spelled.setdefault(key, value)
            counted[key] += 1
        if len(counted) == len(values) or max(len(spelled[k]) for k in counted) > 60 and len(counted) > 8:
            continue
        if 1 < len(counted) <= 12 and len(counted) <= len(values) / 1.5:
            lines.append(f"by {label}: " + ", ".join(f"{spelled[k]}: {n}" for k, n in counted.most_common()))
        elif len(counted) > 12:
            top = ", ".join(f"{spelled[k]}: {n}" for k, n in counted.most_common(5) if n > 1)
            lines.append(f"{len(counted)} different values of {label}" + (f" (most often {top})" if top else ""))
    return lines[:6]


def _row_is(table: _Table) -> str:
    """What one row stands for: its name or title, else the first column that is not a serial number."""
    columns = [(column, label) for column, label in table.names.items() if not _SERIAL_RE.search(column)]
    return next((label for column, label in columns if _NAMING_RE.search(column)), columns[0][1] if columns else "entry")


def _page_numbers(page: _Page) -> dict[str, tuple[str, int]]:
    """The number columns of all tables of a page, added up: column -> (as written, total)."""
    totals: dict[str, tuple[str, int]] = {}
    for table in page.tables:
        for column, total in _numbers(table).items():
            label, before = totals.get(column, (table.names[column], 0))
            totals[column] = (label, before + total)
    return totals


def _shared_numbers(pages: list[_Page]) -> list[str]:
    """Totals over several pages, for the number columns at least three of them have ("No. of Students Placed")."""
    per_page = [_page_numbers(p) for p in pages]
    columns = Counter(column for numbers in per_page for column in numbers)
    lines = []
    for column, n in columns.most_common(5):
        if n < 3:
            break
        having = [(p, numbers[column]) for p, numbers in zip(pages, per_page) if column in numbers]
        same = len({p.title for p, _ in having}) < len(having)  # the "Internship" page of each department
        lines.append(f'"{having[0][1][0]}" on {n} pages, together {sum(total for _, (_, total) in having)}: '
                     + ", ".join(f"{p.unit if same else p.title}: {total}" for p, (_, total) in having))
    return lines


def _page_text(page: _Page) -> str:
    lines = [f"Counted from the {'table' if len(page.tables) == 1 else f'{len(page.tables)} tables'} on this page: {page.title} ({page.unit})."]
    if len(page.tables) > 1:
        lines.append(f"All tables of the page together: {page.rows} rows.")
        of = Counter(column for table in page.tables for column in _numbers(table))
        lines += [f'"{label}" of {of[c]} tables together: {total}' for c, (label, total) in _page_numbers(page).items() if of[c] > 1]
    for table in page.tables:
        line = f'- "{_tidy(table.heading)}": {len(table.rows)} rows, one for each {_row_is(table)}'
        details = [f'"{table.names[c]}" together: {total}' for c, total in _numbers(table).items()] + _groups(table)
        lines.append("; ".join([line, *details]))
    if page.uncounted:
        lines[1:1] = ["Not included, because the rows cannot be counted reliably: " + ", ".join(f'"{_tidy(h)}"' for h in page.uncounted[:8])]
    text = "\n".join(lines)
    if len(text) > MAX_CARD_CHARS:  # many tables: their sizes only
        short = lines[: len(lines) - len(page.tables)] + [f'- "{_tidy(t.heading)}": {len(t.rows)} rows' for t in page.tables]
        text = "\n".join(short)[:MAX_CARD_CHARS].rsplit("\n", 1)[0]
    return text


def _path(url: str) -> list[str]:
    return [part for part in urlsplit(url).path.split("/") if part]


def _kind(url: str) -> str:
    """The last part of a department page's address, the same for every department: /vlsi/faculty-list-2/ -> faculty-list."""
    return re.sub(r"-\d+$", "", _spelling(_path(url)[-1]))


def _name_departments(pages: list[_Page]) -> None:
    """Every page of a department's folder gets the department's name, which most of its pages have as their heading."""
    folders: dict[str, list[_Page]] = {}
    for page in pages:
        if len(_path(page.url)) == 2:
            folders.setdefault(_path(page.url)[0], []).append(page)
    for members in folders.values():
        unit, n = Counter(p.unit for p in members).most_common(1)[0]
        if n >= 3:
            for page in members:
                page.unit = unit


@dataclass
class _Card:
    card_id: str
    url: str
    title: str
    text: str
    words: str  # what a question about it says
    members: tuple[str, ...] = ()  # the pages a card of several pages is about

    def as_chunk(self, score: float) -> RetrievedChunk:
        return RetrievedChunk(chunk_id=ID_PREFIX + self.card_id, doc_id=ID_PREFIX + self.card_id, url=self.url, page_title=self.title,
                              heading_path=["Counted from the website"], text=self.text, score=score)


class TableCounts:
    def __init__(self, cards: list[_Card]):
        self.cards = cards
        self.by_url: dict[str, _Card] = {}
        for card in cards:
            if card.card_id.startswith("page"):
                self.by_url.setdefault(card.url, card)
        self.whole = {url: card for card in cards for url in card.members}
        self.index = BM25Index.build([(str(i), _spelling(card.words)) for i, card in enumerate(cards)])

    @classmethod
    def build(cls, chunks: list[TextChunk]) -> TableCounts:
        from rag.faculty_counts import faculty_count_card

        pages = _pages(chunks)
        cards = []
        faculty = faculty_count_card(chunks)
        if faculty:
            cards.append(_Card("faculty", faculty["url"], faculty["title"], faculty["text"],
                               "faculty staff total doctorate professor associate assistant department"))
        with_tables = [p for p in pages if p.rows >= 3]
        for page in with_tables:
            headings = " ".join(t.heading for t in page.tables[:40])
            columns = " ".join(dict.fromkeys(label for t in page.tables for label in t.names.values()))
            cards.append(_Card("page:" + page.doc_id, page.url, page.title, _page_text(page),
                               " ".join([page.title, page.unit, " ".join(_path(page.url)), headings, columns]).replace("-", " ")))
        cards += cls._families(with_tables, pages) + cls._folders(pages)
        return cls(cards)

    @staticmethod
    def _families(pages: list[_Page], every_page: list[_Page]) -> list[_Card]:
        """/cse/internship/, /ece/internship/...: the same page of several departments."""
        families: dict[str, list[_Page]] = {}
        pages_of: dict[str, list[_Page]] = {}
        for group, members in ((families, pages), (pages_of, every_page)):
            for page in members:
                if len(_path(page.url)) == 2:
                    group.setdefault(_kind(page.url), []).append(page)
        cards = []
        for name, members in families.items():
            if len(members) < 3 or name == "faculty-list":  # the faculty are counted as people, not rows
                continue
            topic = name.replace("-", " ")
            members.sort(key=lambda p: -p.rows)
            partly = {p.unit for p in members if p.uncounted}
            unknown = {p.unit for p in pages_of.get(name, []) if p.uncounted} - partly
            lines = [f'Counted from the "{topic}" pages of {len(members)} departments: {"at least " if partly or unknown else ""}{sum(p.rows for p in members)} rows in all their tables together.',
                     *(f"- {p.unit}: {'at least ' if p.unit in partly else ''}{p.rows} rows ([{topic}]({p.url}))" for p in members),
                     *_shared_numbers(members),
                     *([f"Not counted, because their lists cannot be read row by row: {', '.join(sorted(unknown))}."] if unknown else []),
                     *(["So which department has the most is not certain."] if unknown or partly - {members[0].unit} else []),
                     "A person or an event can be listed more than once, and a department without such a table is not here."]
            cards.append(_Card("family:" + name, members[0].url, f"{topic.capitalize()}: all departments", "\n".join(lines),
                               f"{topic} department {' '.join(p.unit for p in members)}", tuple(p.url for p in members)))
        return cards

    @staticmethod
    def _folders(pages: list[_Page]) -> list[_Card]:
        """/lab/physics-laboratory/, /lab/cad-laboratory/...: pages that are each one thing of a kind."""
        folders: dict[str, dict[str, _Page]] = {}
        kinds: Counter[str] = Counter(_kind(p.url) for p in pages if len(_path(p.url)) == 2)
        for page in pages:
            path = _path(page.url)
            if len(path) == 2 and page.title:
                folders.setdefault(path[0], {})[page.url] = page
        cards = []
        for name, members in folders.items():
            # a department's folder has the pages every department has (faculty-list, vision-mission)
            if len(members) < 5 or sum(kinds[_kind(url)] > 1 for url in members) > len(members) / 3:
                continue
            names = sorted({p.title for p in members.values()}, key=str.lower)
            text = "\n".join([f'The website has {len(members)} pages under "{name}", one for each: ' + "; ".join(names),
                              *_shared_numbers(sorted(members.values(), key=lambda p: p.title))])
            # found by what they all are ("Laboratory"), not by one name: that one has its own page
            shared = Counter(word for p in members.values() for word in set(tokenize(p.title)))
            kind = " ".join([name, *(word for word, n in shared.items() if n > len(members) / 2)])
            cards.append(_Card("folder:" + name, next(iter(members)), f"{name.capitalize()}: all pages", text[:MAX_CARD_CHARS],
                               " ".join([kind] * 3), tuple(members)))
        return cards

    def search(self, query: str, found: list[RetrievedChunk] = (), limit: int = MAX_CARDS) -> list[RetrievedChunk]:
        """The cards for a counting question: those that match its words, then those of the pages the search
        found first (a page about the topic, in other words than the question's)."""
        topic = _spelling(_COUNT_WORDS_RE.sub(" ", query))
        extra = " ".join(words for pattern, words in _SAME.items() if re.search(pattern, topic, re.I))
        wanted = f"{topic} {extra}"
        picked: dict[str, _Card] = {}
        if tokenize(wanted):
            scored = []
            for doc_id, score in self.index.search(wanted, len(self.cards)):
                coverage = max(self.index.coverage(topic, doc_id), self.index.coverage(extra, doc_id) if extra else 0.0)
                if coverage >= MIN_COVERAGE:
                    # the whole college before one of its departments, unless the question names one
                    whole = not self.cards[int(doc_id)].card_id.startswith("page")
                    scored.append((coverage * max(score, 0.01) * (WHOLE_BOOST if whole else 1.0), int(doc_id)))
            scored.sort(key=lambda s: -s[0])
            for score, i in scored[:limit]:
                if score >= 0.4 * scored[0][0]:
                    picked[self.cards[i].card_id] = self.cards[i]
        # several pages of one group (the batches of the placement pages): the card that compares them all comes first
        groups = Counter(self.whole[card.url].card_id for card in picked.values() if not card.members and card.url in self.whole)
        for card_id, n in groups.items():
            if n > 1 and card_id not in picked:
                picked = {card_id: next(c for c in self.cards if c.card_id == card_id), **picked}
        if re.search(r"\b(faculty|staffs?|teachers?|lecturers?|professors?|doctorates?|dr|ph\.?\s?d)\b", query, re.I) and self.cards \
                and self.cards[0].card_id == "faculty":
            picked = {"faculty": self.cards[0], **picked}
        for chunk in list(found)[:3]:
            card = self.by_url.get(chunk.url)
            if card and len(picked) < limit + 1:
                picked.setdefault(card.card_id, card)
        top = found[0].score if found else 1.0
        return [card.as_chunk(top) for card in list(picked.values())[: limit + 1]]
