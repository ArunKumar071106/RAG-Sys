"""The live check of the answers' facts and language, and its Tamil, Thanglish and conversation questions."""

import json
from pathlib import Path

import pytest

from rag.eval.answer_eval import AnswerCase, answer_language, load_cases, passes
from rag.eval.live_eval import run_live
from rag.llm.language import SENTENCES, LanguageHints, language_request, reply_language
from tests.test_answers import ScriptedLLM, service

EVAL = Path(__file__).resolve().parents[1] / "eval"
CASES = load_cases(EVAL / "answers_aaacet_languages.jsonl")
WEBSITE = Path(__file__).resolve().parents[2] / "data" / "processed" / "chunks.jsonl"


@pytest.mark.parametrize("text, language", [
    ("கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1].", "tamil"),
    ("| Department | இடங்கள் |\n|---|---|\n| COMPUTER SCIENCE | 180 |\nமொத்தம் இத்தனை இடங்கள் உள்ளன [S1].", "tamil"),
    ("CSE la 180 seats irukku [S1].", "thanglish"),
    ("Hostel boys and girls ku thani thaniya irukku. Mess fees pathi office la kelunga, avanga details solluvanga [S1].", "thanglish"),
    ("The college has 180 seats in CSE [S1].", "english"),
    ("It is affiliated to Anna University [S1]. Contact [the office](https://aaaenggcoll.ac.in/enna/) or enquiry@aaacet.ac.in.", "english"),
])
def test_the_language_an_answer_is_written_in(text, language):
    assert answer_language(text) == language


def test_arivazhais_own_sentences_are_in_their_language():
    for sentences in SENTENCES.values():
        for language, text in sentences.items():
            assert answer_language(text) == language, text


def test_the_language_questions_ask_for_the_language_they_expect():
    assert len(CASES) == 30
    for case in CASES:
        hints, asked = case.hints, []
        for question in [*case.before, case.question]:  # what the chat page would send along
            wanted = language_request(question)[0]
            last = question == case.question
            language = wanted or reply_language(question, hints if last else LanguageHints(earlier=hints.earlier, requested=hints.requested),
                                                asked, lambda text: [])
            hints = hints.model_copy(update={"earlier": language, "requested": bool(wanted) or hints.requested})
            asked.append(question)
        assert language == case.language, case.question


@pytest.mark.skipif(not WEBSITE.exists(), reason="the college's website data is not here")
def test_the_expected_facts_are_on_the_website():
    text = "\n".join(json.loads(line)["text"] for line in WEBSITE.open(encoding="utf-8")).lower()
    for case in CASES:
        assert any(fact.lower() in text for fact in case.expect), case.question


async def test_the_live_check_reports_wrong_facts_and_wrong_languages(services):
    fee = "What is the tuition fee for B.Tech Data Science?"
    llm = ScriptedLLM("Tuition fee Rs. 60,000 irukku [S1].",  # right
                      "The fee is Rs. 60,000 per year [S1].",  # the right fact in the wrong language
                      "The fee is Rs. 60,000 per year [S1].", "கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1].")  # a chat of two questions
    cases = [AnswerCase("tuition fee evlo", ["60,000"], "thanglish"), AnswerCase("tuition fee evlo", ["60,000"], "thanglish"),
             AnswerCase("tamil la sollunga", ["never"], "tamil", before=[fee])]
    report = await run_live(service(services, llm), cases, pause=0, progress=lambda *_: None)
    assert [(r["fact"], r["language_ok"], r["passed"]) for r in report.results] == [(True, True, True), (True, False, False), (False, True, False)]
    assert f"<question>{fee}</question>" in llm.calls[-1][1][-1]["content"]  # "tamil la sollunga" asks it again
    text = report.markdown()
    assert "2 of 3 answers contain the expected fact" in text and "2 of 3 answers are in the right language" in text
    assert "| Thanglish | 2 | 2 | 1 |" in text and "| Tamil | 1 | 0 | 1 |" in text
    assert "Wrong: answered in English, not Thanglish" in text and "Wrong: the expected fact is missing" in text
    assert f"Asked after: {fee}" in text


def test_the_other_question_files_are_not_checked_for_language():
    cases = load_cases(EVAL / "answers_aaacet.jsonl")
    assert cases and not any(c.language or c.before for c in cases)


def test_the_same_fact_in_another_style_passes():
    assert passes("The library has 45,000+ e-books [S1].", ["45000"])
    assert passes('It is accredited by NAAC with an "A" Grade.', ["‘A’ grade"])
    assert passes("TNEA is a state-level counselling.", ["state level counselling"])
    assert not passes("The library has 4,500 e-books.", ["45000"])


async def test_not_found_is_not_a_pass(services):
    llm = ScriptedLLM(*["[[NO_ANSWER]] The website does not give the tuition fee."] * 3)
    report = await run_live(service(services, llm), [AnswerCase("What is the tuition fee for B.Tech Data Science?", ["tuition"])],
                            pause=0, progress=lambda *_: None)
    assert report.passed == 0 and "Wrong: no answer was found" in report.markdown()


def test_filler_words_do_not_hide_the_page_that_answers():
    from rag.index.bm25 import BM25Index

    table = "B.E. COURSES\nDepartment: CIVIL ENGINEERING | INTAKE: 60\nDepartment: COMPUTER SCIENCE | INTAKE: 180"
    others = [(f"p{i}", f"each hall number {i} has many chairs, much space and a stage") for i in range(30)]
    index = BM25Index.build([("table", table), *others])
    assert index.coverage("How many seats are there in each department? intake", "table") > 0.5
