"""Tamil typed on an English keypad: recognised, searched in English, answered in Tamil."""

import pytest

from rag.llm.answer import AnswerService
from rag.llm.prompts import SYSTEM_PROMPT, TRANSLATE_PROMPT
from rag.retrieval.tanglish import is_tamil, to_english
from tests.test_answers import ScriptedLLM, service


@pytest.mark.parametrize("question, english", [
    ("hostel fees evlo", "hostel fees how much"),
    ("Hostel fees evvalavu?", "Hostel fees how much?"),
    ("viduthi kattanam yevlo", "hostel fees how much"),
    ("principal yaaru", "principal who"),
    ("bus vasadhi irukkaa", "bus facilities available"),
    ("epdi apply panradhu", "how apply"),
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


async def test_a_tamil_sentence_in_english_letters_is_translated_and_answered_in_tamil(services):
    llm = ScriptedLLM("What are the library timings?", "நூலகம் காலை 8 முதல் இரவு 8 வரை [S1].")
    result = await service(services, llm).answer("library eppo open aagum nu sollunga")
    assert [system for system, _ in llm.calls] == [TRANSLATE_PROMPT, SYSTEM_PROMPT]
    asked = llm.calls[1][1][-1]["content"]
    assert "library eppo open aagum nu sollunga" in asked and "What are the library timings?" in asked
    assert "Reply in Tamil, written in Tamil script" in asked
    assert result.mode == "llm" and result.translatable


async def test_a_short_one_needs_no_translation_and_english_gets_no_tamil_note(services):
    llm = ScriptedLLM("கட்டணம் ரூ. 60,000 [S1].")
    await service(services, llm).answer("tuition fee evlo")
    assert [system for system, _ in llm.calls] == [SYSTEM_PROMPT]
    assert "Reply in Tamil" in llm.calls[0][1][-1]["content"]
    llm = ScriptedLLM("The fee is Rs. 60,000 per year [S1].")
    await service(services, llm).answer("What is the fee for B.Tech Data Science?")
    assert "Tamil" not in llm.calls[0][1][-1]["content"]


def test_suggestions_for_tamil_in_english_letters(services):
    from rag.retrieval.suggest import Suggester

    suggester = Suggester.build(services.settings, services.corpus)
    assert suggester.suggest("hostel iruka") == suggester.suggest("hostel ")
    assert suggester.suggest("hostel iru")  # half typed
    assert "What are the tuition fees?" in suggester.suggest("fees evlo")
