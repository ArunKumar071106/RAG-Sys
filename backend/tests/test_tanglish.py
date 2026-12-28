"""Thanglish (Tamil typed on an English keypad): recognised, searched in English, answered in Thanglish."""

import pytest

from rag.llm.answer import AnswerService
from rag.llm.prompts import REPLY_IN, SYSTEM_PROMPT, TRANSLATE_PROMPT
from rag.retrieval.tanglish import is_tamil, to_english
from tests.test_answers import ScriptedLLM, service


@pytest.mark.parametrize("question, english", [
    ("hostel fees evlo", "hostel fees how much"),
    ("Hostel fees evvalavu?", "Hostel fees how much?"),
    ("viduthi kattanam yevlo", "hostel fees how much"),
    ("principal yaaru", "principal who"),
    ("bus vasadhi irukkaa", "bus facilities available"),
    ("epdi apply panradhu", "how apply"),
    ("TNEA counselling code enna", "TNEA counselling code what"),
    ("hostel enga", "hostel where"),
])
def test_tamil_in_english_letters_becomes_english(question, english):
    assert is_tamil(question)
    assert to_english(question) == english


@pytest.mark.parametrize("question", [
    "Is AAACET affiliated to Anna University?", "What is the Naan Mudhalvan scheme?", "Who is Dr. Ponnu?",
    "What are the hostel fees?", "mail to info@aaaenggcoll.ac.in", "AI&DS faculty", "when is the exam", "fees in 2026",
])
def test_english_questions_and_names_are_not_tamil(question):
    assert not is_tamil(question)
    assert to_english(question) == question


def test_both_keypads_in_one_question_and_tamil_endings():
    assert is_tamil("hostel fees எவ்வளவு?")
    assert is_tamil("collegeukku", unknown=["collegeukku"])


async def test_a_thanglish_sentence_is_translated_and_answered_in_thanglish(services):
    llm = ScriptedLLM("What are the library timings?", "Library kaalai 8 mani mudhal iravu 8 mani varai open ah irukkum [S1].")
    result = await service(services, llm).answer("library eppo open aagum nu sollunga")
    assert [system for system, _ in llm.calls] == [TRANSLATE_PROMPT, SYSTEM_PROMPT]
    asked = llm.calls[1][1][-1]["content"]
    assert "library eppo open aagum nu sollunga" in asked and "What are the library timings?" in asked
    assert "Reply in Thanglish" in asked and "Reply in Tamil," not in asked
    assert result.mode == "llm" and result.translatable and result.language == "thanglish"


async def test_a_short_one_needs_no_translation_and_english_gets_no_tamil_note(services):
    llm = ScriptedLLM("Tuition fee Rs. 60,000 [S1].")
    await service(services, llm).answer("tuition fee evlo")
    assert [system for system, _ in llm.calls] == [SYSTEM_PROMPT]
    assert "Reply in Thanglish" in llm.calls[0][1][-1]["content"]
    llm = ScriptedLLM("The fee is Rs. 60,000 per year [S1].")
    await service(services, llm).answer("What is the fee for B.Tech Data Science?")
    assert llm.calls[0][1][-1]["content"].endswith(REPLY_IN["english"])


def test_suggestions_for_tamil_in_english_letters(services):
    from rag.retrieval.suggest import Suggester

    suggester = Suggester.build(services.settings, services.corpus)
    assert suggester.suggest("hostel iruka") == suggester.suggest("hostel ")
    assert suggester.suggest("hostel iru")  # half typed
    assert "What are the tuition fees?" in suggester.suggest("fees evlo")
