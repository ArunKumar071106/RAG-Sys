"""How many faculty members the college has, counted from the website's own faculty lists.

One of the counts of rag/retrieval/counts.py. The other tables are counted by rows; here people are counted:
somebody listed in two departments is one person in the total, people marked as no longer associated are left
out, only a page's latest academic year counts, and "Dr." or a finished Ph.D. is a doctorate.
"""

from __future__ import annotations

import re

from rag.models import TextChunk

TITLE = "Number of faculty members"
MIN_PEOPLE = 5  # fewer rows than this is not a college's faculty list

_FACULTY_LIST_RE = re.compile(r"/faculty(-list(-\d+)?)?/?$")
_YEAR_RE = re.compile(r"\b(20\d\d)\s*[–—-]\s*(?:20)?\d\d\b")
_TITLE_RE = re.compile(r"^\W*(?:(?:dr|mr|mrs|ms|miss|prof|er)\b\.?\s*)+", re.I)
_DOCTOR_RE = re.compile(r"^\W*(?:prof\b\.?\s*)?dr\b", re.I)
_PHD_RE = re.compile(r"\bph\.?\s*d\b", re.I)
_NOT_YET_RE = re.compile(r"pursuing|\(\s*ph\.?\s*d|registered|submitted", re.I)  # "M.E., (Ph.D)": still studying for it
_RANKS = ("Professor", "Associate Professor", "Assistant Professor")


def _cell(cells: dict[str, str], pattern: str) -> str:
    return next((value for key, value in cells.items() if re.search(pattern, key, re.I)), "")


def _rank(designation: str) -> str:
    text = designation.lower()
    if "professor" not in text:
        return "Other"
    return "Assistant Professor" if "assistant" in text else "Associate Professor" if "associate" in text else "Professor"


def _year(chunk: TextChunk) -> int:
    return max((int(y) for y in _YEAR_RE.findall(" ".join(chunk.heading_path))), default=0)


def faculty_lists(chunks: list[TextChunk]) -> dict[str, dict]:
    """The people on each department's faculty list: page address -> department and name -> rank, doctorate."""
    pages: dict[str, list[TextChunk]] = {}
    for chunk in chunks:
        if _FACULTY_LIST_RE.search(chunk.url) and chunk.url.startswith("http"):
            pages.setdefault(chunk.url, []).append(chunk)
    lists: dict[str, dict] = {}
    for url, parts in pages.items():
        latest = max(_year(c) for c in parts)
        people: dict[str, dict] = {}
        for chunk in parts:
            if _year(chunk) != latest:
                continue
            for line in chunk.text.splitlines():
                cells = {k.strip(): v.strip() for k, sep, v in (cell.partition(":") for cell in line.split(" | ")) if sep}
                name = _cell(cells, r"^name\b")
                degree = _cell(cells, r"^(highest degree|qualification)")
                designation = _cell(cells, r"^present designation") or _cell(cells, r"^designation$")
                key = re.sub(r"[^a-z]", "", _TITLE_RE.sub("", name).lower())
                if not key or not (degree or designation):
                    continue
                if _cell(cells, r"^currently associated").lower().startswith("n"):
                    continue
                doctor = bool(_DOCTOR_RE.search(name)) or bool(_PHD_RE.search(degree) and not _NOT_YET_RE.search(degree))
                people[key] = {"rank": _rank(designation), "doctor": doctor}
        if people:
            department = next((p for c in parts for p in c.heading_path[:1] if not _YEAR_RE.search(p)), parts[0].page_title)
            lists[url] = {"department": re.sub(r"\s*\(UG & PG\)", "", department).strip(), "people": people, "year": latest}
    return lists


def _counts(people: dict[str, dict]) -> dict[str, int]:
    ranks = [p["rank"] for p in people.values()]
    return {"all": len(people), "doctor": sum(p["doctor"] for p in people.values()),
            **{rank: ranks.count(rank) for rank in (*_RANKS, "Other")}}


def faculty_count_card(chunks: list[TextChunk]) -> dict[str, str] | None:
    """The counts as text, its title and the page it cites; None when the website has no faculty lists."""
    lists = faculty_lists(chunks)
    everyone: dict[str, dict] = {}
    for entry in lists.values():
        for key, person in entry["people"].items():
            known = everyone.setdefault(key, dict(person))
            known["doctor"] = known["doctor"] or person["doctor"]
    if len(everyone) < MIN_PEOPLE:
        return None
    total = _counts(everyone)
    year = max(entry["year"] for entry in lists.values())
    lines = [
        "Counted from the faculty lists on the department pages of the website" + (f" (academic year {year}-{year + 1})" if year else "")
        + ". Somebody listed in two departments is counted once in the total. A department page's own summary can differ slightly.",
        f"Total number of faculty (staff) in the college: {total['all']}",
        f"Faculty with a doctorate (Dr. / Ph.D.) in the college: {total['doctor']}",
        *(f"{rank}s: {total[rank]}" for rank in _RANKS),
        *([f"Others in the faculty lists (library, physical education...): {total['Other']}"] if total["Other"] else []),
    ]
    for url, entry in sorted(lists.items(), key=lambda item: item[1]["department"]):
        n = _counts(entry["people"])
        lines.append(f"Department: [{entry['department']}]({url}) | Faculty: {n['all']} | With a doctorate (Dr. / Ph.D.): {n['doctor']}"
                     f" | Professors: {n['Professor']} | Associate Professors: {n['Associate Professor']}"
                     f" | Assistant Professors: {n['Assistant Professor']}" + (f" | Others: {n['Other']}" if n["Other"] else ""))
    # the college's own faculty page is the source; without one, the first department's list
    source = next((c.url for c in chunks if c.url.rstrip("/").endswith("/faculty-details")), next(iter(lists)))
    return {"title": TITLE, "text": "\n".join(lines), "url": source}
