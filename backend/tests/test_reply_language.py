"""English in, English out; Tamil in, Tamil out; Thanglish in, Thanglish out - and no switching in between."""

import pytest
from fastapi.testclient import TestClient

from rag.api.app import create_app
from rag.llm.answer import ChatTurn
from rag.llm.language import LanguageHints, language_request, reply_language, sentence, without_language_label, written_in
from rag.llm.prompts import NO_ANSWER_MARKER, REPLY_IN, SYSTEM_PROMPT
from tests.test_answers import ScriptedLLM, service

TAMIL = "விடுதி கட்டணம் எவ்வளவு?"


def reply(question, earlier=(), **hints):
    return reply_language(question, LanguageHints(**hints), list(earlier), lambda text: [])


@pytest.mark.parametrize("text, language", [
    ("What are the hostel fees?", "english"), ("Is there a bus from Madurai?", "english"),
    (TAMIL, "tamil"), ("hostel fees எவ்வளவு?", "tamil"),
    ("hostel fees evlo", "thanglish"), ("principal yaaru", "thanglish"),
    ("hostel fees", ""), ("CSE and ECE", ""), ("AI&DS faculty", ""),
    ("Quels sont les frais de scolarité pour cette année?", "other"),
])
def test_the_language_a_question_is_written_in(text, language):
    assert written_in(text) == language


def test_each_question_is_answered_in_its_language():
    assert reply("What are the hostel fees?") == "english"
    assert reply(TAMIL, setting="en") == "tamil"
    assert reply("fees evlo", earlier=["What is AAACET?"]) == "thanglish"
    assert reply("What are the fees?", setting="ta", earlier=[TAMIL]) == "english"


def test_english_words_of_the_website_are_not_another_language():
    # few of these are everyday words, but the website uses them all (or they are typos)
    for question in ("highest salary package got by students?", "anti ragging rules and helpline", "TNEA B.E./B.Tech. Eligibility"):
        assert reply(question) == "english"
    assert reply("Can students from outside Tamil Nadu apply?", setting="ta") == "english"
    assert reply_language("colege adress pls", LanguageHints(earlier="thanglish"), [], lambda t: ["colege", "adress"]) == "thanglish"
    assert reply("कॉलेज की फीस कितनी है?") == "other"


def test_words_of_every_language_keep_the_conversations_language():
    assert reply("bus fees?") == "english"
    assert reply("bus fees?", setting="ta") == "tamil"
    assert reply("bus fees?", earlier=["What is AAACET?", "hostel fees evlo", "CSE?"]) == "thanglish"
    assert reply_language("bus fees?", LanguageHints(setting="en", earlier="thanglish"), [], lambda t: []) == "thanglish"


def test_a_picked_suggestion_does_not_switch_the_language():
    question = "What hostel facilities are available?"  # the suggestions are in English
    assert reply_language(question, LanguageHints(via="picked", earlier="tamil"), [], lambda t: []) == "tamil"
    assert reply_language(question, LanguageHints(via="typed", earlier="tamil"), [], lambda t: []) == "english"
    assert reply(question, via="picked") == "english"


def test_a_question_spoken_in_tamil_is_answered_in_tamil():
    assert reply("hostel fees", via="voice", setting="ta") == "tamil"
    assert reply("What are the hostel fees", via="voice", setting="ta") == "tamil"  # the recogniser wrote English words
    assert reply("hostel fees", via="voice", setting="en") == "english"


@pytest.mark.parametrize("text, language, rest", [
    ("Reply in Tamil", "tamil", ""), ("please change the language to english", "english", ""),
    ("Can you speak Tamil?", "tamil", ""), ("in thanglish please", "thanglish", ""), ("answer me in tanglish", "thanglish", ""),
    ("tamil la sollunga", "tamil", ""), ("english la reply pannunga", "english", ""), ("தமிழில் சொல்லுங்கள்", "tamil", ""),
    ("What are the bus fees? Reply in Tamil", "tamil", "What are the bus fees?"),
    ("hostel fees evlo, english la sollunga", "english", "hostel fees evlo"),
    ("tell me in tamil about the hostel", "tamil", "about the hostel"),
    ("சேர்க்கை பற்றி ஆங்கிலத்தில் சொல்லுங்கள்", "english", "சேர்க்கை பற்றி"),
    # questions about languages are not requests
    ("Is B.Tech taught in English?", "", None), ("Is there a Tamil department?", "", None),
    ("Can I write the exam in Tamil?", "", None), ("Who teaches English in first year?", "", None),
    ("Tell me about the seminar in Tamil", "", None), ("tamil medium students join pannalama", "", None),
])
def test_asking_for_a_language(text, language, rest):
    assert language_request(text) == (language, text if rest is None else rest)


async def test_a_requested_language_stays_and_the_question_before_is_answered_again(services):
    fee = "What is the tuition fee for B.Tech Data Science?"
    llm = ScriptedLLM("கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1].")
    history = [ChatTurn(role="user", content=fee), ChatTurn(role="assistant", content="Rs. 60,000 per year")]
    result = await service(services, llm).answer("tamil la sollunga", history)
    asked = llm.calls[-1][1][-1]["content"]
    assert f"<question>{fee}</question>" in asked and asked.endswith(REPLY_IN["tamil"])
    assert result.language == "tamil" and result.language_requested and "60,000" in result.answer
    # the next question, in English, is still answered in Tamil: the visitor asked for it
    llm = ScriptedLLM("கட்டணம் Rs. 60,000 [S1].")
    result = await service(services, llm).answer(fee, [], LanguageHints(earlier=result.language, requested=result.language_requested))
    assert result.language == "tamil" and result.language_requested


async def test_only_a_language_request_is_confirmed_in_that_language(services):
    llm = ScriptedLLM()
    result = await service(services, llm).answer("Reply in Thanglish")
    assert result.answer == sentence("language_set", "thanglish") and result.sources == [] and llm.calls == []


async def test_not_covered_is_said_in_the_answers_language(services):
    result = await service(services, ScriptedLLM(*["[[NO_ANSWER]]"] * 3)).answer("tuition fee evlo")
    assert result.mode == "no_answer" and result.answer == sentence("no_answer", "thanglish")


async def test_an_english_question_after_tamil_ones_is_answered_in_english(services):
    llm = ScriptedLLM("The fee is Rs. 60,000 per year [S1].", "The fee is Rs. 60,000 per year [S1].")
    history = [ChatTurn(role="user", content=TAMIL), ChatTurn(role="assistant", content="தெரியவில்லை")]
    result = await service(services, llm).answer("What is the tuition fee for B.Tech Data Science?", history)
    system, messages = llm.calls[-1]
    assert system == SYSTEM_PROMPT and messages[-1]["content"].endswith("Reply in English.") and result.language == "english"


def test_the_api_takes_and_returns_the_language(pipeline, services, tmp_path):
    settings = pipeline.settings.model_copy(update={"data_dir": tmp_path / "data"})
    with TestClient(create_app(settings, services=services)) as client:
        first = client.post("/api/chat", json={"message": "hostel fees evlo"}).json()
        assert first["language"] == "thanglish" and not first["language_requested"]
        body = {"message": "library", "language": {"setting": "en", "via": "typed", "earlier": "thanglish", "requested": False}}
        assert client.post("/api/chat", json=body).json()["language"] == "thanglish"
        only = client.post("/api/chat", json={"message": "reply in tamil"}).json()
        assert only["language"] == "tamil" and only["language_requested"] and only["mode"] == "llm"
        assert client.post("/api/chat", json={"message": "hi", "language": {"via": "telepathy"}}).status_code == 422


THANGLISH_ANSWER = "AAA College-la **Cyber Security** department paththi sollum bodhu, idhu oru B.E. program [S1]."
TAMIL_ANSWER = "விடுதி வசதி உள்ளது [S1]."


@pytest.mark.parametrize("label", ["Thanglish\n\n", "**Thanglish**\n", "## Thanglish\n\n", "Thanglish:\n", "**Thanglish:** ", "Thanglish: ",
                                   "Reply in Thanglish:\n", "Tanglish\n", "(Thanglish)\n", "Language: Thanglish\n\n", "\nThanglish  \n\n"])
def test_the_name_of_the_language_is_not_a_heading_of_the_answer(label):
    assert without_language_label(label + THANGLISH_ANSWER, "thanglish") == THANGLISH_ANSWER


@pytest.mark.parametrize("label", ["Tamil\n\n", "**Tamil:**\n", "Tamil: ", "தமிழ்\n\n", "**தமிழ்:**\n", "Reply in Tamil:\n"])
def test_the_name_of_the_language_is_not_a_heading_of_a_tamil_answer(label):
    assert without_language_label(label + TAMIL_ANSWER, "tamil") == TAMIL_ANSWER


@pytest.mark.parametrize("text, language", [
    ("Tamil Nadu students ku 50% seats irukku [S1].", "thanglish"), ("Tamil medium students um apply pannalam [S1].", "thanglish"),
    ("Thanglish la kelunga, naan badhil solren.", "thanglish"), ("Tamil\n\n- Dr. A (Tamil department) [S1]", "thanglish"),
    ("தமிழ் வழியில் படித்தவர்களும் விண்ணப்பிக்கலாம் [S1].", "tamil"), ("தமிழ்: 35 மதிப்பெண்கள் [S1]", "tamil"),
    ("**English**\n\nThe English department has 5 faculty members [S1].", "english"), ("Tamil: 35 marks [S1]", "english"),
    ("Thanglish", "thanglish"), ("", "tamil"),
])
def test_real_sentences_and_english_answers_stay_as_they_are(text, language):
    assert without_language_label(text, language) == text


def test_bold_words_after_the_label_stay_bold():
    assert without_language_label("Thanglish: **Cyber Security** pathi", "thanglish") == "**Cyber Security** pathi"
    assert without_language_label("Thanglish\n\n**Cyber Security** pathi", "thanglish") == "**Cyber Security** pathi"


async def test_the_answer_in_the_screenshot_has_no_thanglish_line(services):
    llm = ScriptedLLM("Thanglish\n\nHostel-la boys and girls ku separate-ah rooms irukku [S1].")
    result = await service(services, llm).answer("hostel pathi sollu")
    assert result.language == "thanglish" and result.mode == "llm" and result.answer.startswith("Hostel-la boys")


@pytest.mark.parametrize("raw", [f"Thanglish\n{NO_ANSWER_MARKER}\nIndha details enakku kidaikkala, sorry.",
                                 f"{NO_ANSWER_MARKER}\nThanglish\nIndha details enakku kidaikkala, sorry."])
async def test_not_found_has_no_thanglish_line_either(services, raw):
    result = await service(services, ScriptedLLM(raw, raw)).answer("hostel pathi sollu")
    assert result.mode == "no_answer" and "Thanglish" not in result.answer


def test_the_note_about_the_language_has_no_sentence_to_copy():
    for language in ("tamil", "thanglish"):
        assert "never name the language" in REPLY_IN[language]
    assert "call pannunga" not in REPLY_IN["thanglish"] and "doubt" not in REPLY_IN["thanglish"]
