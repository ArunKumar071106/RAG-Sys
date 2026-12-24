"""Numbers counted from the website's tables, for "how many", "in total" and "the most"."""

import pytest

from rag.llm.prompts import SYSTEM_PROMPT
from rag.models import TextChunk
from rag.retrieval.counts import ID_PREFIX, TableCounts, is_count_question
from tests.test_answers import ScriptedLLM, service

SITE = "https://college.example"


def chunk(path, text, heading=(), index=0, title="Page"):
    return TextChunk(chunk_id=f"{path}{index}", doc_id=path, url=SITE + path, page_title=title, heading_path=list(heading), text=text,
                     token_count=10, chunk_index=index, content_hash=f"{path}{index}")


def rows(*lines):
    return "\n".join(lines)


def faculty(path, department, *people):
    lines = [f"S.No: {i} | Name of the Faculty: {name} | Highest Degree: {degree} | Present Designation: {rank}"
             for i, (name, degree, rank) in enumerate(people, 1)]
    return chunk(path, rows("S.No | Name of the Faculty | Highest Degree | Present Designation", *lines), [department], title="Faculty List")


@pytest.fixture(scope="module")
def counts():
    internships = [f"S.No: {i} | Name of the Student: Student {i} | Company: {'Zoho' if i % 3 else 'TCS'} | Date: {i % 28 + 1:02d}.06.{2024 + i % 2}"
                   for i in range(1, 13)]
    return TableCounts.build([
        faculty("/cse/faculty-list/", "Computer Science", ("Dr.A.Mala", "Ph.D.,", "Professor & Head"), ("Mr.B.Ravi", "M.E.,", "Assistant Professor"),
                ("Mrs.C.Devi", "M.E., (Ph.D)", "Assistant professor")),
        faculty("/ece/faculty-list-2/", "Electronics", ("Dr. D. Kumar", "M.E.,", "Associate Professor"), ("Mr. B. Ravi", "M.E.", "Assistant Professor"),
                ("Ms.E.Uma", "Pursuing Ph.D.,", "Assistant Professor"), ("Mr.F.Raj", "Ph.D", "Librarian")),
        chunk("/admission/", rows("Department: [CIVIL](https://x.example/) | INTAKE: 60", "Department: CSE | INTAKE: 180", "Department: Total | INTAKE: 240"),
              ["Courses", "B.E."], title="Admission"),
        chunk("/admission/", rows("DEPARTMENT: IT | INTAKE: 60", "DEPARTMENT: AI&DS | INTAKE: 120"), ["Courses", "B.Tech"], 1, title="Admission"),
        # one table cut into two overlapping chunks: row 7 is in both, and is one row
        chunk("/cse/internship/", rows(*internships[:7]), ["Computer Science"], title="Internship"),
        chunk("/cse/internship/", rows(*internships[6:]), ["Computer Science"], 1, title="Internship"),
        chunk("/ece/internship/", rows(*internships[:4]), ["Electronics"], title="Internship"),
        chunk("/civil/internship/", rows(*internships[:3]), ["Civil"], title="Internship"),
        # a table without column labels in its rows
        chunk("/cse/mous/", rows("Si.No | Name of the Organization | MoU Period", "1 | Red Hat Academy, Mumbai | 2019", "2 | Infosys | 2021", "3 | Zoho | 2022",
                                 "Si.No | Name of the Organization | MoU Period", "1 | Infosys | 2023"), ["Computer Science"], title="MoUs"),
        *(chunk(f"/lab/{name}-laboratory/", f"The {name} laboratory", title=f"{name.capitalize()} Laboratory") for name in ("cad", "cam", "physics", "surveying", "soil")),
    ])


def text_of(counts, query):
    return "\n".join(c.text for c in counts.search(query))


def test_people_are_counted_once_and_a_doctorate_must_be_finished(counts):
    text = text_of(counts, "how many doctorate staff in the college")
    assert "Total number of faculty (staff) in the college: 6" in text  # B. Ravi is in both departments
    assert "Faculty with a doctorate (Dr. / Ph.D.) in the college: 3" in text  # not "(Ph.D)" and "Pursuing Ph.D."
    assert "Department: [Computer Science](https://college.example/cse/faculty-list/) | Faculty: 3 | With a doctorate (Dr. / Ph.D.): 1" in text
    assert "Professors: 1\nAssociate Professors: 1\nAssistant Professors: 3\nOthers in the faculty lists (library, physical education...): 1" in text


def test_totals_groups_and_years(counts):
    seats = text_of(counts, "total number of seats")
    assert '"INTAKE" of 2 tables together: 420' in seats  # without the table's own "Total" row
    assert '"B.E": 2 rows, one for each Department; "INTAKE" together: 240' in seats
    page = next(c.text for c in counts.cards if c.url.endswith("/cse/internship/") and c.card_id.startswith("page"))
    assert "12 rows, one for each Name of the Student" in page
    assert "by Company: Zoho: 8, TCS: 4" in page and "by year (Date): 2025: 6, 2024: 6" in page


def test_the_whole_college_comes_first(counts):
    found = counts.search("Which department has the most internships?")
    assert found[0].page_title == "Internship: all departments"
    assert "19 rows" in found[0].text and "- Computer Science: 12 rows" in found[0].text
    labs = counts.search("how many labs are there")[0]
    assert "5 pages under \"lab\"" in labs.text and "Physics Laboratory" in labs.text


def test_rows_without_labels_and_the_same_name_twice(counts):
    assert "3 rows, one for each Name of the Organization" in text_of(counts, "how many MoUs")


@pytest.mark.parametrize("question, counting", [
    ("How many buses are there?", True), ("total students placed", True), ("Which department has the most faculty?", True),
    ("number of patents", True), ("department wise seats", True), ("What is the hostel fee?", False), ("How much is the bus fee?", False),
    ("Who is the principal?", False), ("What documents are needed?", False),
])
def test_only_counting_questions_get_the_numbers(question, counting):
    assert is_count_question(question) is counting


async def test_the_ai_model_gets_the_numbers_and_they_are_a_source(services, monkeypatch, counts):
    monkeypatch.setattr(services.retriever, "_counts", counts, raising=False)
    llm = ScriptedLLM("How many faculty have a doctorate?",  # the demo site has no such word: the question is rewritten first
                      "The website lists 6 faculty members, 3 of them with a doctorate [S1].")
    result = await service(services, llm).answer("How many faculty have a doctorate?")
    system, messages = llm.calls[-1]
    assert system == SYSTEM_PROMPT and "in the college: 3" in messages[-1]["content"] and "Counted from the website" in messages[-1]["content"]
    assert result.sources[0].chunk_id.startswith(ID_PREFIX) and result.sources[0].url.startswith(SITE)
    assert not any(s.chunk_id.startswith(ID_PREFIX) for s in result.related_sources)

    llm = ScriptedLLM("The fee is Rs. 60,000 [S1].")
    await service(services, llm).answer("What is the tuition fee for B.Tech Data Science?")
    assert "Counted from the website" not in llm.calls[-1][1][-1]["content"]


async def test_without_the_ai_model_the_website_is_quoted_as_before(services, monkeypatch, counts):
    monkeypatch.setattr(services.retriever, "_counts", counts, raising=False)
    result = await service(services, None).answer("How many hostels are there?")
    assert not any(s.chunk_id.startswith(ID_PREFIX) for s in [*result.sources, *result.related_sources])


def test_a_table_that_disagrees_with_its_own_numbering_is_not_counted():
    good = [f"S.No: {i} | Name of the Event: Event {i}" for i in range(1, 6)]
    pages = [chunk(f"/{d}/programs-organized/", rows(*good[:n]), [d.upper()], title="Programs") for d, n in (("cse", 5), ("ece", 4), ("eee", 3))]
    broken = chunk("/civil/programs-organised/", rows("S.No: 1 | Name of the Event: A", "S.No: 2 | Name of the Event: B", "S.No: 40 | Name of the Event: C"),
                   ["CIVIL"], title="Programs")
    text = TableCounts.build([*pages, broken]).search("which department organised the most programmes")[0].text
    assert "at least 12 rows" in text and "- CSE: 5 rows" in text
    assert "cannot be read row by row: CIVIL" in text and "the most is not certain" in text


def test_two_rows_on_one_line_and_two_lists_in_one_table():
    table = rows("S.No | Academic Year | Name of the Program | Strength", "1. | 2025 | Robotics | 65", "2. | 2025 | Core Java | 49 3. | 2024 | PCB design | 56",
                 "1. | 2023 | Solar | 20", "2. | 2023 | Core Java | 30")
    text = TableCounts.build([chunk("/eee/programs-organized/", table, ["EEE"], title="Programs")]).search("how many programs")[0].text
    assert "4 rows, one for each Name of the Program" in text  # Core Java is one program, held twice


def test_batches_are_compared_together():
    batches = [chunk(f"/placement/{y}-{y + 4}/", rows(f"Department: CSE | No. of Students Placed: {n}", f"Department: ECE | No of Students Placed: {n}",
                                                      f"Department: EEE | No of Students Placed: {n}"), ["STATISTICS"], title=f"Placement {y}-{y + 4}")
               for y, n in ((2014, 10), (2015, 30), (2016, 20), (2017, 5), (2018, 7))]
    text = TableCounts.build(batches).search("Which batch had the most students placed?")[0].text
    assert "together 216" in text and "Placement 2015-2019: 90" in text


async def test_a_failure_while_counting_does_not_stop_the_answer(services, monkeypatch):
    class Broken:
        def search(self, *args):
            raise ValueError("a strange table")

    monkeypatch.setattr(services.retriever, "_counts", Broken(), raising=False)
    result = await service(services, ScriptedLLM("What is the tuition fee for B.Tech Data Science?", "The fee is Rs. 60,000 [S1].")).answer(
        "What is the total tuition fee for B.Tech Data Science?")
    assert result.mode == "llm" and result.sources
