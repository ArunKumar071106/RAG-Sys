from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from rag.llm.answer import NO_ANSWER_TEXT, AnswerService, ChatTurn, renumber_citations, sanitize_links
from rag.llm.client import AnthropicLLM, LLMAnswer, LLMUnavailable
from rag.llm.language import is_english
from rag.llm.prompts import NO_ANSWER_MARKER, SYSTEM_PROMPT, TRANSLATE_PROMPT, build_context
from rag.models import RetrievedChunk, RetrievedImage


# ---------------------------------------------------------------- pure helpers
def test_renumber_citations_drops_invented_and_compacts():
    answer, s, i = renumber_citations("Fees are Rs. 60,000 [S3]. Hostel exists [S1][S9]. See [I2] .", 3, 2)
    assert answer == "Fees are Rs. 60,000 [S1]. Hostel exists [S2]. See [I1]."
    assert s == [3, 1] and i == [2]


def test_sanitize_links_keeps_only_retrieved_urls():
    allowed = {"https://aaaenggcoll.ac.in/admission"}
    text = ("See [admissions](https://aaaenggcoll.ac.in/admission) or [fake](https://evil.example/x) "
            "and https://made-up.example/page plus https://aaaenggcoll.ac.in/admission")
    out = sanitize_links(text, allowed)
    assert "evil.example" not in out and "made-up.example" not in out
    assert "[admissions](https://aaaenggcoll.ac.in/admission)" in out and "fake" in out


def test_context_labels_ai_descriptions_separately():
    chunk = RetrievedChunk(chunk_id="c", doc_id="d", url="u", page_title="P", heading_path=["H"], text="body", score=1)
    image = RetrievedImage(image_id="i", url="u", source_page="p", page_title="P", heading="H", alt="alt", caption="",
                           ocr_text="OCR", description="desc", description_model="m", width=1, height=1, score=1)
    ctx = build_context([chunk], [image])
    assert '<source id="S1"' in ctx and '<image id="I1"' in ctx
    assert "ocr_text: OCR" in ctx and "ai_description (generated, unverified): desc" in ctx
    assert NO_ANSWER_MARKER in SYSTEM_PROMPT


def test_extractive_answer_keeps_abbreviations_rows_and_skips_headings_and_duplicates():
    from rag.llm.client import ExtractiveAnswerer

    text = ("## Fee Structure\n\nProgramme: B.Tech Data Science | Tuition fee per year: Rs. 60,000\n\n"
            "- The tuition fee is payable in two instalments.\n\nThe tuition fee is payable in two instalments.")
    chunk = RetrievedChunk(chunk_id="c", doc_id="d", url="u", page_title="P", heading_path=[], text=text, score=1)
    answer = ExtractiveAnswerer(whole_sections=False).answer("tuition fee for data science", [chunk])
    assert answer.splitlines()[2:5] == ["| Programme | Tuition fee per year |", "|---|---|", "| B.Tech Data Science | Rs. 60,000 |"]
    assert answer.count("instalments") == 1
    assert "Fee Structure" not in answer and "- - " not in answer


# ---------------------------------------------------------------- service with a fake LLM
class FakeLLM:
    name = "fake"

    def __init__(self, reply: str = "", refused=False, error: Exception | None = None):
        self.reply, self.refused, self.error = reply, refused, error
        self.calls = []

    async def generate(self, system, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return LLMAnswer(text=self.reply, model="fake-model", refused=self.refused)


def test_table_keeps_useful_columns_and_drops_serials_and_empty_ones():
    from rag.llm.client import markdown_table

    long_label = "Date on which Designated as Professor/ Associate Professor (if any, as per the norms)"
    rows = [f"S.No: {i}. | Name: Dr.X{i} | Qualification: Ph.D | Designation: Professor | Area of Specialization: AI | "
            f"Date of Joining: 2020 | {long_label}: – | Nature of Association: Regular" for i in range(1, 4)]
    table = markdown_table(rows, q={"designation"})
    assert table[0] == "| Name | Qualification | Designation | Area of Specialization | Date of Joining |"
    assert table[2] == "| Dr.X1 | Ph.D | Professor | AI | 2020 |"
    assert markdown_table(["1 | Dr.X | Ph.D"], q=set()) is None  # unlabelled rows stay as quoted lines


def test_equally_matching_tables_show_the_main_list_first():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, title, heading, rows):
        return RetrievedChunk(chunk_id=cid, doc_id=cid, url=f"https://c.example/eee/{cid}/", page_title=title,
                              heading_path=["Electrical Engineering", heading], text="\n".join(rows), score=1.0)

    visiting = part("faculties", "Faculty", "Visiting Professors", ["S.No: 1. | Faculty Name: Dr.A.Visitor | Designation: Visiting Professor"])
    main = part("faculty-list", "Faculty List", "Academic Year", [f"S.No: {i}. | Name of the Faculty: Dr.B.Staff{i}" for i in range(1, 6)])
    board = part("governance", "Governance", "Board", [f"S.No: {i}. | Name of the Faculty: Dr.C.Board{i} | Category: Member" for i in range(1, 9)])
    answer = ExtractiveAnswerer(whole_sections=False).answer("Electrical Engineering faculty", [visiting, main, board])
    headings = [line for line in answer.splitlines() if line.startswith("**")]
    assert headings[0].startswith("**Faculty List") and headings[1].startswith("**Faculty – ")  # main list, then visiting
    assert "Governance" not in answer  # its title does not name the question


def test_extractive_answer_groups_relevant_sentences_by_page():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, title, text):
        return RetrievedChunk(chunk_id=cid, doc_id=cid, url=f"https://c.example/{cid}/", page_title=title,
                              heading_path=[], text=text, score=1.0)

    chunks = [part("h", "AAA Hostels", "Separate hostels for boys and girls are available on campus. The mess serves food."),
              part("s", "Sports", "Students play cricket in the evening near the hostel gate.")]
    answer = ExtractiveAnswerer(whole_sections=False).answer("hostels for boys and girls", chunks)
    assert answer.splitlines()[:2] == ["**AAA Hostels** [S1]", "- Separate hostels for boys and girls are available on campus."]
    assert "cricket" not in answer and "mess" not in answer  # weakly related lines are left out


def test_extractive_answer_quotes_a_table_across_its_chunks():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, rows, heading="AI&DS"):
        return RetrievedChunk(chunk_id=cid, doc_id="fac", url="https://c.example/fac/", page_title="Faculty List",
                              heading_path=[heading], text="\n".join(rows), score=1.0)

    chunks = [part("a", ["S.No: 1. | Name of the Faculty: Dr.M.Karuppasamy", "S.No: 2. | Name of the Faculty: Dr.Sugumar"]),
              part("b", ["S.No: 3. | Name of the Faculty: Dr.R.Prabhu"]),
              part("c", ["Research centre approved by Anna University for faculty."], heading="Research")]
    answer = ExtractiveAnswerer(whole_sections=False).answer("AI&DS faculty name", chunks)
    assert answer.splitlines() == ["**Faculty List – AI&DS** · 3 entries [S1][S2]", "",  # the table is the answer
                                   "| Name of the Faculty |", "|---|",  # serial numbers dropped
                                   "| Dr.M.Karuppasamy |", "| Dr.Sugumar |", "| Dr.R.Prabhu |"]


def test_extractive_answer_prefers_the_table_whose_page_title_names_the_question():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, url, title, text):
        return RetrievedChunk(chunk_id=cid, doc_id=url, url=url, page_title=title, heading_path=["Electrical Engineering"],
                              text=text, score=1.0)

    chunks = [part("v", "https://c.example/eee/vision/", "Vision & Mission",
                   "Electrical engineering taught by eminent faculty with modern facilities."),
              part("f1", "https://c.example/eee/faculty-list/", "Faculty List", "S.N.: 1. | Name: Dr.C.Senthil Kumar"),
              part("f2", "https://c.example/eee/faculty-list/", "Faculty List", "S.N.: 2. | Name: Dr.R.Pon Vengatesh")]
    answer = ExtractiveAnswerer(whole_sections=False).answer("Electrical Engineering faculty", chunks)
    assert answer.splitlines()[0].startswith("**Faculty List") and answer.splitlines()[0].endswith("[S2][S3]")
    assert "| Dr.C.Senthil Kumar |" in answer and "| Dr.R.Pon Vengatesh |" in answer and "eminent" not in answer


def service(services, llm):
    return AnswerService(services.retriever, llm, top_k=4, image_top_k=3)


async def test_llm_answer_with_citations_sources_and_images(services):
    llm = FakeLLM("The B.Tech Data Science fee is Rs. 60,000 per year [S1]. See the notice [I1].")
    result = await service(services, llm).answer("What is the fee for B.Tech Data Science?")
    assert result.mode == "llm" and not result.insufficient_evidence
    assert result.sources[0].id == "S1" and result.sources[0].url.endswith("/admissions.html")
    assert result.images and result.images[0].id == "I1" and result.images[0].src.startswith("/api/images/")
    user_msg = llm.calls[0][-1]["content"]
    assert "<sources>" in user_msg and "<question>What is the fee for B.Tech Data Science?</question>" in user_msg


async def test_no_answer_marker_yields_no_answer_with_related_sources(services):
    llm = FakeLLM(f"{NO_ANSWER_MARKER}\nThe website does not cover this.")
    result = await service(services, llm).answer("What is the fee for B.Tech Data Science?")
    assert result.mode == "no_answer" and result.insufficient_evidence
    assert result.answer == NO_ANSWER_TEXT and result.sources == [] and result.images == []
    assert result.related_sources and result.related_sources[0].id == "R1"


async def test_no_retrieval_evidence_skips_llm(services):
    llm = ScriptedLLM("zzqx wvvy plorp")  # unrecognised words may be "translated" for searching, never answered
    result = await service(services, llm).answer("zzqx wvvy plorp")
    assert result.mode == "no_answer" and [system for system, _ in llm.calls] == [TRANSLATE_PROMPT]


async def test_refusal_is_reported_without_answer(services):
    result = await service(services, FakeLLM(refused=True)).answer("What is the fee for B.Tech Data Science?")
    assert result.mode == "no_answer" and result.sources == []


async def test_llm_outage_falls_back_to_extractive(services):
    result = await service(services, FakeLLM(error=LLMUnavailable("down"))).answer("library timings")
    assert result.mode == "extractive" and "temporarily unavailable" in result.notice
    assert "8:00 AM to 8:00 PM" in result.answer and "[S1]" in result.answer


async def test_extractive_mode_without_llm(services):
    result = await service(services, None).answer("How many students were placed in 2025?")
    assert result.mode == "extractive"
    assert "212" in result.answer
    assert result.sources[0].url.endswith("/placements.html")


async def test_followup_question_uses_history_for_retrieval(services):
    svc = service(services, None)
    history = [ChatTurn(role="user", content="Tell me about the computer science department"),
               ChatTurn(role="assistant", content="It has labs.")]
    assert svc.retrieval_query("and its labs?", history) == "Tell me about the computer science department and its labs?"
    assert svc.retrieval_query("What is the hostel capacity?", history) == "What is the hostel capacity?"
    assert svc.retrieval_query("what about fees", history).startswith("Tell me about the computer science department")
    assert svc.retrieval_query("and its labs?", []) == "and its labs?"
    messages = svc._messages("q", "ctx", history)
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]


# ---------------------------------------------------------------- Anthropic client adapter
def fake_response(text="Answer [S1]", stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, model="claude-opus-5-5",
                           content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)])


class FakeMessages:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.kwargs = response, error, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def fake_client(response=None, error=None):
    beta = FakeMessages(response, error)
    plain = FakeMessages(response, error)
    return SimpleNamespace(beta=SimpleNamespace(messages=beta), messages=plain), beta, plain


async def test_anthropic_llm_uses_server_fallbacks_and_effort():
    client, beta, plain = fake_client(fake_response())
    llm = AnthropicLLM("claude-opus-5-5", effort="low", client=client)
    answer = await llm.generate("sys", [{"role": "user", "content": "q"}])
    assert answer.text == "Answer [S1]" and not answer.refused
    assert beta.kwargs["fallbacks"] == "default" and beta.kwargs["betas"] == ["server-side-fallback-2026-07-01"]
    assert beta.kwargs["output_config"] == {"effort": "low"} and beta.kwargs["model"] == "claude-opus-5-5"
    assert plain.kwargs is None


async def test_anthropic_llm_without_fallback_support_uses_plain_endpoint():
    client, beta, plain = fake_client(fake_response())
    await AnthropicLLM("claude-haiku-5-5", client=client).generate("sys", [])
    assert beta.kwargs is None and "fallbacks" not in plain.kwargs


async def test_anthropic_llm_refusal():
    client, _, _ = fake_client(fake_response("", stop_reason="refusal"))
    answer = await AnthropicLLM("claude-opus-5-5", client=client).generate("sys", [])
    assert answer.refused


@pytest.mark.parametrize("error", [
    anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")),
    anthropic.RateLimitError("slow down", response=httpx2.Response(429, request=httpx2.Request("POST", "https://x")), body=None),
    anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=httpx2.Request("POST", "https://x")), body=None),
    anthropic.InternalServerError("boom", response=httpx2.Response(500, request=httpx2.Request("POST", "https://x")), body=None),
])
async def test_anthropic_llm_errors_become_unavailable(error):
    client, _, _ = fake_client(error=error)
    with pytest.raises(LLMUnavailable):
        await AnthropicLLM("claude-opus-5-5", client=client).generate("sys", [])


async def test_unrelated_page_images_only_when_question_asks_for_pictures(services):
    svc = service(services, None)
    plain = await svc.answer("What is the tuition fee for B.Tech Data Science?")
    cited_pages = {src.url for src in plain.sources}
    assert all(img.source_page in cited_pages for img in plain.images)
    photos = await svc.answer("Show me photos of the hostel")
    assert photos.images and any("hostel" in img.original_url for img in photos.images)
    cited = {src.url for src in photos.sources}
    on_cited = [img.source_page in cited for img in photos.images]
    assert on_cited == sorted(on_cited, reverse=True)  # images from cited pages come first


class ScriptedLLM:
    """Replies in turn; records (system, messages) of every call."""
    name = "scripted"

    def __init__(self, *replies: str):
        self.replies, self.calls = list(replies), []

    async def generate(self, system, messages):
        self.calls.append((system, messages))
        return LLMAnswer(text=self.replies.pop(0), model="fake-model")


async def test_question_in_another_language_is_searched_in_english_and_answered_in_its_language(services):
    from rag.llm.prompts import TRANSLATE_PROMPT

    tamil = "பி.டெக் டேட்டா சயின்ஸ் கட்டணம் எவ்வளவு?"
    llm = ScriptedLLM("What is the tuition fee for B.Tech Data Science?", "பி.டெக் டேட்டா சயின்ஸ் கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1].")
    result = await service(services, llm).answer(tamil)
    assert llm.calls[0][0] == TRANSLATE_PROMPT and tamil in llm.calls[0][1][0]["content"]
    assert result.mode == "llm" and "60,000" in result.answer
    assert result.sources[0].url.endswith("/admissions.html")  # found through the English query
    answer_call = llm.calls[1]
    assert answer_call[0] == SYSTEM_PROMPT and f"<question>{tamil}</question>" in answer_call[1][-1]["content"]


async def test_english_question_is_not_translated(services):
    llm = ScriptedLLM("The B.Tech Data Science fee is Rs. 60,000 per year [S1].")
    await service(services, llm).answer("What is the fee for B.Tech Data Science?")
    assert len(llm.calls) == 1


async def test_no_answer_in_another_language_keeps_the_models_sentence(services):
    llm = ScriptedLLM("What is the tuition fee for B.Tech Data Science?", f"{NO_ANSWER_MARKER}\nஇந்தத் தகவல் இணையதளத்தில் இல்லை.")
    result = await service(services, llm).answer("பி.டெக் டேட்டா சயின்ஸ் விடுதி கட்டணம் எவ்வளவு?")
    assert result.mode == "no_answer" and result.answer == "இந்தத் தகவல் இணையதளத்தில் இல்லை."


async def test_extractive_mode_says_other_languages_need_the_ai_service(services):
    result = await service(services, None).answer("¿Cuáles son las tarifas del colegio para B.Tech Data Science?")
    assert "other languages" in result.notice



async def test_followups_carry_or_swap_the_department(services):
    svc = service(services, None)
    cse = [ChatTurn(role="user", content="Who are the faculty of the CSE department?"),
           ChatTurn(role="assistant", content="The faculty are ...")]
    # "its labs" -> the CSE labs
    labs = svc.retrieval_query("what about its labs?", cse)
    assert "Computer Science and Engineering" in labs and "labs" in labs and "faculty" not in labs.lower()
    # "and the HOD?" is a department word: carried over
    assert "Computer Science and Engineering" in svc.retrieval_query("HOD?", cse)
    # same request, another department: ECE faculty, not CSE
    ece = svc.retrieval_query("what about ECE?", cse)
    assert "faculty" in ece and "computer" not in ece.lower()
    # a new topic stays as asked
    assert svc.retrieval_query("What hostel facilities are available?", cse) == "What hostel facilities are available?"
    assert svc.retrieval_query("hostel facilities?", cse) == "hostel facilities?"


async def test_with_an_llm_followups_are_rewritten_with_the_earlier_questions(services):
    from rag.llm.prompts import CONTEXT_PROMPT

    history = [ChatTurn(role="user", content="What is the fee for B.Tech Data Science?"),
               ChatTurn(role="assistant", content="Rs. 60,000 per year [S1].")]
    llm = ScriptedLLM("What scholarships are there for B.Tech Data Science students?", "Scholarships ... [S1].")
    await service(services, llm).answer("are there scholarships for it?", history)
    system, messages = llm.calls[0]
    assert system == CONTEXT_PROMPT
    assert "What is the fee for B.Tech Data Science?" in messages[0]["content"]
    assert "<question>are there scholarships for it?</question>" in messages[0]["content"]


async def test_answer_in_another_language_can_be_translated_to_english(services):
    from rag.llm.prompts import ANSWER_TRANSLATE_PROMPT

    tamil_answer = "கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1]. [தளம்](https://c.example/fees)"
    llm = ScriptedLLM("What is the tuition fee?", tamil_answer,
                      "The fee is Rs. 60,000 a year [S1]. [details](https://evil.example/x) [site](https://c.example/fees)")
    svc = service(services, llm)
    result = await svc.answer("பி.டெக் டேட்டா சயின்ஸ் கட்டணம் எவ்வளவு?")
    assert result.translatable
    english = await svc.translate(tamil_answer)
    assert llm.calls[-1][0] == ANSWER_TRANSLATE_PROMPT.format(language="English")
    assert "Rs. 60,000 a year [S1]" in english
    assert "evil.example" not in english and "(https://c.example/fees)" in english  # only links the answer had


async def test_english_answers_and_extractive_answers_are_not_translatable(services):
    english = await service(services, ScriptedLLM("The fee is Rs. 60,000 [S1].")).answer("What is the fee for B.Tech Data Science?")
    assert not english.translatable
    extractive = await service(services, None).answer("What is the fee for B.Tech Data Science?")
    assert not extractive.translatable
    with pytest.raises(LLMUnavailable):
        await service(services, None).translate("text")


async def test_an_english_list_of_names_has_no_show_in_english_button(services):
    names = ("Here are the documents required for admission [S1]:\n\n* Transfer Certificate\n* Community Certificate\n"
             "* Aadhar Card\n* Bank passbook\n* Conduct Certificate\n* Demand Draft\n* Income Certificate")
    assert not is_english(names)  # few common English words, so the words alone look like another language
    question = "What is the fee for B.Tech Data Science?"
    result = await service(services, ScriptedLLM(names)).answer(question)
    assert result.mode == "llm" and result.language == "english" and not result.translatable
    # the model replied in Tamil all the same: the button is there
    result = await service(services, ScriptedLLM("கட்டணம் ஆண்டுக்கு Rs. 60,000 [S1].")).answer(question)
    assert result.translatable


async def test_one_word_department_follow_up(services):
    svc = service(services, None)
    settings = services.retriever.settings
    from rag.retrieval.suggest import department_in
    assert department_in("and civil?", settings) == "Civil Engineering"
    assert department_in("mechanical labs", settings) == "Mechanical Engineering"
    assert department_in("What is data science?", settings) == ""
    cse = [ChatTurn(role="user", content="Who are the faculty of the CSE department?"), ChatTurn(role="assistant", content="...")]
    assert svc.retrieval_query("and civil?", cse) == "Who are the faculty of the Civil Engineering department?"


def test_a_section_named_by_the_question_is_quoted_whole():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, heading, text, title="Admission"):
        return RetrievedChunk(chunk_id=cid, doc_id="adm", url="https://c.example/admission/", page_title=title,
                              heading_path=[heading], text=f"#### {heading}\n\n{text}", score=1.0)

    be = part("be", "TNEA B.E./B.Tech. Eligibility", "Native of Tamil Nadu may apply. Pass 12th with 45% in Physics, Mathematics "
              "and Chemistry. Outside candidates who studied in Tamil Nadu may also apply.")
    me = part("me", "TNEA M.E./M.Tech Eligibility", "A bachelor's degree in engineering is required.")
    phd = part("phd", "TNEA PhD Eligibility", "A Master's degree with 55% marks is required.")
    fees = RetrievedChunk(chunk_id="f", doc_id="fees", url="https://c.example/fees/", page_title="Fees", heading_path=["Fees"],
                          text="### Fees\n\n###### Tuition Fee\n\n- Charged per semester.\n\n###### Bus Fees\n\n- By distance.", score=1.0)
    ex = ExtractiveAnswerer(whole_sections=False)
    # the whole section, so the line with the answer ("45%") is not dropped for sharing fewer words
    answer = ex.answer("What is the eligibility for B.E. and B.Tech admission?", [be, me, phd])
    assert answer.startswith("**Admission – TNEA B.E./B.Tech. Eligibility** [S1]") and "45%" in answer and "55%" not in answer
    # equally named sections of one page are all quoted
    every = ex.answer("Eligibility", [phd, be, me])
    assert "55%" in every and "45%" in every and "bachelor" in every
    # sub-headings are kept as labels
    assert ex.answer("What are the fees?", [fees]).splitlines()[1:] == ["- **Tuition Fee:** Charged per semester.",
                                                                     "- **Bus Fees:** By distance."]


def test_labelled_table_detection_keeps_rows_with_a_colon_in_their_text():
    from rag.llm.client import ExtractiveAnswerer

    rows = ["Merit Award 180 | Trust | Cut-off of 180. Note: first come first served | Full waiver",
            "Merit Award 170 | Trust | Cut-off of 170 | 50% waiver",
            "Merit Award 160 | Trust | Cut-off of 160 | 25% waiver"]
    table = RetrievedChunk(chunk_id="s", doc_id="adm", url="https://c.example/admission/", page_title="Admission",
                           heading_path=["Scholarship"], text="\n".join(rows), score=1.0)
    answer = ExtractiveAnswerer(whole_sections=False).answer("scholarship for a cut-off of 180", [table])
    assert "180" in answer and "170" in answer and "160" in answer


def test_extractive_answer_quotes_the_best_section_whole():
    from rag.llm.client import ExtractiveAnswerer

    def part(cid, title, path, text):
        return RetrievedChunk(chunk_id=cid, doc_id=cid, url=f"https://c.example/{cid}/", page_title=title,
                              heading_path=path, text=text, score=1)

    docs = part("adm", "Admission", ["Required Documents"],
                "### Required Documents\n\n- Transfer Certificate\n- Community Certificate\n- Aadhar Card\n- Conduct Certificate")
    officer = part("off", "Admission officer", [], "Name: Mr. R. Chandhran | Designation: Admission officer")
    sports = part("spo", "Sports", ["Games"], "Cricket and kabaddi courts are on the campus.")
    answer = ExtractiveAnswerer().answer("what documents should i bring for admission", [docs, officer, sports])
    assert answer.startswith("**Admission – Required Documents** [S1]")
    for item in ("Transfer Certificate", "Community Certificate", "Aadhar Card", "Conduct Certificate"):
        assert f"- {item}" in answer
    assert "Cricket" not in answer  # shares no word of the question


def test_long_section_quote_is_capped_with_a_pointer_to_the_page():
    from rag.llm.client import ExtractiveAnswerer

    lines = "\n".join(f"- Boarding point {i} at 7:{i:02d} AM." for i in range(40))
    chunk = RetrievedChunk(chunk_id="b", doc_id="b", url="https://c.example/bus/", page_title="Transport",
                           heading_path=["Bus Routes"], text=lines, score=1)
    answer = ExtractiveAnswerer().answer("bus boarding points", [chunk])
    assert answer.count("\n- Boarding point") == 24 and answer.endswith("- … more on the source page.")


def test_a_hanging_answer_model_ends_in_a_quoted_answer(services, monkeypatch):
    import asyncio

    from rag.llm.answer import AnswerService

    class Hanging:
        name = "hanging"

        async def generate(self, system, messages):
            await asyncio.sleep(3600)

    monkeypatch.setattr(services.settings, "llm_timeout_seconds", -4.9)  # gives up after 0.1 s
    answers = AnswerService(services.retriever, Hanging())
    result = asyncio.run(answers.answer("What is the hostel fee?"))
    assert result.mode == "extractive" and "temporarily unavailable" in result.notice



def test_claude_key_from_dotenv_reaches_the_client(monkeypatch, tmp_path):
    from rag.config import Settings
    from rag.llm import client as llm_client

    monkeypatch.setattr(llm_client, "anthropic_credentials_present", lambda: False)
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)  # the environment would win over .env
    made = {}
    monkeypatch.setattr(llm_client, "AnthropicLLM", lambda *a, api_key=None: made.setdefault("key", api_key) or "claude")
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=sk-ant-from-dotenv\nLLM_PROVIDER=claude\n", encoding="utf-8")
    settings = Settings(_env_file=str(env))
    assert settings.llm_provider == "anthropic"
    assert llm_client.get_llm(settings) is not None and made["key"] == "sk-ant-from-dotenv"
    # Gemini is the default, but with only a Claude key Claude answers
    assert llm_client.get_llm(Settings(_env_file=None, anthropic_api_key="k")) is not None
    assert llm_client.get_llm(Settings(_env_file=None, anthropic_api_key="")) is None  # no key: quote the website
    assert llm_client.get_llm(Settings(_env_file=None, anthropic_api_key="k", llm_provider="extractive")) is None


class _FakeGemini:
    """google-genai's client.aio.models.generate_content, recording the request."""

    def __init__(self, response=None, error=None):
        self.calls, self.response, self.error = [], response, error
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._generate))

    async def _generate(self, model, contents, config):
        self.calls.append(SimpleNamespace(model=model, contents=contents, config=config))
        if self.error:
            raise self.error
        return self.response


def _gemini_response(text, finish="STOP", blocked=None):
    candidate = SimpleNamespace(finish_reason=f"FinishReason.{finish}")
    return SimpleNamespace(text=text, candidates=[candidate], prompt_feedback=SimpleNamespace(block_reason=blocked),
                           model_version="gemini-x-flash")


def test_gemini_answers_with_the_system_prompt_and_the_conversation():
    import asyncio

    from rag.llm.client import GeminiLLM

    fake = _FakeGemini(_gemini_response("Accredited by NAAC with A grade [S1]."))
    llm = GeminiLLM("gemini-flash-latest", "key", client=fake)
    answer = asyncio.run(llm.generate("SYSTEM", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"},
                                                 {"role": "user", "content": "Why choose AAACET?"}]))
    assert answer.text == "Accredited by NAAC with A grade [S1]." and answer.model == "gemini-x-flash"
    call = fake.calls[0]
    assert call.config.system_instruction == "SYSTEM" and [c.role for c in call.contents] == ["user", "model", "user"]
    assert call.config.automatic_function_calling.disable is True


def test_gemini_thinks_briefly_and_adapts_to_models_without_a_thinking_level():
    import asyncio

    from google.genai import errors

    from rag.llm.client import GeminiLLM

    fake = _FakeGemini(_gemini_response("ok"))
    asyncio.run(GeminiLLM("m", "k", client=fake).generate("S", [{"role": "user", "content": "q"}]))
    assert str(fake.calls[0].config.thinking_config.thinking_level).endswith("LOW")

    class OlderModel(_FakeGemini):  # takes a thinking budget, refuses a thinking level
        async def _generate(self, model, contents, config):
            self.calls.append(SimpleNamespace(model=model, contents=contents, config=config))
            if config.thinking_config and config.thinking_config.thinking_level:
                raise errors.ClientError(400, {"error": {"message": "Thinking level is not supported for this model."}})
            return self.response

    older = OlderModel(_gemini_response("ok"))
    llm = GeminiLLM("gemini-2.5-flash", "k", client=older, thinking="minimal")
    for _ in range(2):
        assert asyncio.run(llm.generate("S", [{"role": "user", "content": "q"}])).text == "ok"
    assert [c.config.thinking_config.thinking_budget for c in older.calls] == [None, 0, 0]  # asked the old way once

    auto = _FakeGemini(_gemini_response("ok"))
    asyncio.run(GeminiLLM("m", "k", client=auto, thinking="auto").generate("S", [{"role": "user", "content": "q"}]))
    assert auto.calls[0].config.thinking_config is None  # the model's own default


def test_gemini_failures_fall_back_and_blocked_answers_are_refusals():
    import asyncio

    from google.genai import errors

    from rag.llm.client import GeminiLLM

    blocked = GeminiLLM("m", "k", client=_FakeGemini(_gemini_response("", finish="SAFETY")))
    assert asyncio.run(blocked.generate("S", [{"role": "user", "content": "q"}])).refused
    for fake, words in [(_FakeGemini(_gemini_response("", finish="RECITATION")), "no text"),
                        (_FakeGemini(error=errors.ClientError(429, {"error": {"message": "quota"}})), "quota"),
                        (_FakeGemini(error=errors.ClientError(404, {"error": {"message": "nope"}})), "GEMINI_MODEL"),
                        (_FakeGemini(error=errors.ServerError(504, {"error": {"message": "Deadline expired"}})), "too long.*flash-lite"),
                        (_FakeGemini(error=OSError("getaddrinfo failed")), "reach")]:
        with pytest.raises(LLMUnavailable, match=words):
            asyncio.run(GeminiLLM("m", "k", client=fake).generate("S", [{"role": "user", "content": "q"}]))


def test_gemini_is_the_default_and_its_key_comes_from_dotenv(monkeypatch, tmp_path):
    from rag.config import Settings
    from rag.llm import client as llm_client

    monkeypatch.setattr(llm_client, "anthropic_credentials_present", lambda: False)
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm_client, "GeminiLLM", lambda model, key, *a, **k: SimpleNamespace(name=f"gemini:{model}", key=key))
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=g-from-dotenv\n", encoding="utf-8")
    llm = llm_client.get_llm(Settings(_env_file=str(env)))
    assert llm.name == "gemini:gemini-flash-latest" and llm.key == "g-from-dotenv"
    for provider in ("auto", "gemini", "anthropic"):  # "anthropic" without a Claude key: the Gemini key is used
        assert llm_client.get_llm(Settings(_env_file=None, llm_provider=provider, gemini_api_key="g")).name.startswith("gemini:")
    # both keys: LLM_PROVIDER decides
    monkeypatch.setattr(llm_client, "AnthropicLLM", lambda *a, api_key=None: SimpleNamespace(name="claude"))
    assert llm_client.get_llm(Settings(_env_file=None, gemini_api_key="g", anthropic_api_key="k")).name.startswith("gemini:")
    assert llm_client.get_llm(Settings(_env_file=None, llm_provider="claude", gemini_api_key="g", anthropic_api_key="k")).name == "claude"
    assert llm_client.get_llm(Settings(_env_file=None, llm_provider="extractive", gemini_api_key="g")) is None


def test_a_question_that_stands_on_its_own_makes_one_model_call(services):
    import asyncio

    llm = FakeLLM("Separate hostels for boys and girls [S1].")
    answers = AnswerService(services.retriever, llm)
    history = [ChatTurn(role="user", content="What is the admission process?"), ChatTurn(role="assistant", content="...")]
    asyncio.run(answers.answer("What hostel facilities are there for students?", history))
    assert len(llm.calls) == 1  # the answer only: no rewrite of the question first
    llm.calls.clear()
    asyncio.run(answers.answer("what about its fees?", history))
    assert len(llm.calls) == 2  # a follow-up is rewritten with the conversation, then answered


def test_a_casually_typed_question_is_rewritten_before_searching(services):
    import asyncio

    llm = FakeLLM("What hostel facilities are available?")
    answers = AnswerService(services.retriever, llm)
    query = asyncio.run(answers.search_query("hostel enna iruku bro, wat facilitiez", []))
    assert query == "What hostel facilities are available?" and len(llm.calls) == 1
    llm.calls.clear()
    assert asyncio.run(answers.search_query("What hostel facilities are there?", [])) == "What hostel facilities are there?"
    assert not llm.calls  # a clean question is searched as asked: no extra wait


def test_a_count_question_about_one_department_gets_its_row():
    from rag.llm.client import ExtractiveAnswerer

    def table(cid, path, rows):
        return RetrievedChunk(chunk_id=cid, doc_id="adm", url="https://c.example/admission/", page_title="Admission",
                              heading_path=path, text="\n".join(rows), score=1)

    be = table("be", ["Courses offered", "B.E.COURSES"], ["Department: CIVIL ENGINEERING | INTAKE: 60",
                                                         "Department: COMPUTER SCIENCE AND ENGINEERING | INTAKE: 180",
                                                         "Department: MECHANICAL ENGINEERING | INTAKE: 60"])
    btech = table("bt", ["Courses offered", "B.Tech COURSES"], ["DEPARTMENT: INFORMATION TECHNOLOGY | INTAKE: 60",
                                                               "DEPARTMENT: ARTIFICIAL INTELLIGENCE & DATA SCIENCE | INTAKE: 120"])
    one = ExtractiveAnswerer().answer("how many seats in Computer Science and Engineering intake", [be, btech])
    assert "| COMPUTER SCIENCE AND ENGINEERING | 180 |" in one and "CIVIL" not in one and "INFORMATION" not in one
    every = ExtractiveAnswerer().answer("how many seats for each department intake", [be, btech])
    assert "CIVIL" in every and "INFORMATION TECHNOLOGY" in every  # no department named: every row
    faculty = ExtractiveAnswerer().answer("Computer Science and Engineering faculty list", [be, btech])
    assert "CIVIL" in faculty  # not a count question: tables stay whole


def test_extractive_answers_quote_each_fact_once_and_only_sections_about_the_question():
    from rag.llm.client import ExtractiveAnswerer

    def section(cid, url, title, path, text):
        return RetrievedChunk(chunk_id=cid, doc_id=url, url=url, page_title=title, heading_path=path, text=text, score=1)

    # the same intake table on two pages, with department links on one: quoted once
    about = section("ab", "https://c.example/about-college/", "About college", ["B.E.COURSES"],
                    "Department: CIVIL ENGINEERING | INTAKE: 60\nDepartment: MECHANICAL ENGINEERING | INTAKE: 60")
    admission = section("ad", "https://c.example/admission/", "Admission", ["B.E.COURSES"],
                        "Department: [CIVIL ENGINEERING](https://c.example/civil/) | INTAKE: 60\n"
                        "Department: [MECHANICAL ENGINEERING](https://c.example/mech/) | INTAKE: 60")
    # a page that shares the question's other words ("seats" for seating) without its table's words
    hostel = section("h", "https://c.example/hostels/", "AAA Hostels", [],
                     "Each room has seats and tables for every student staying in the hostel.")
    seats = ExtractiveAnswerer().answer("How many seats are there in each department? intake", [about, admission, hostel])
    assert seats.count("CIVIL ENGINEERING") == 1 and "Hostels" not in seats

    # a section of another page titled after none of the question's words is left out...
    documents = section("d", "https://c.example/admission/", "Admission", ["Required Documents"],
                        "- Transfer Certificate\n- Community Certificate")
    grievances = section("g", "https://c.example/grievances/", "Grievances Redressal", ["Complaints"],
                         "- Refusing admission or withholding a document deposited for admission")
    calendar = section("p", "https://c.example/up/26-27-ODD.pdf", "26 27 ODD", [],
                       "Every admission document is verified in the first week")
    answer = ExtractiveAnswerer().answer("What documents are needed for admission?", [documents, grievances, calendar])
    assert "Transfer Certificate" in answer and "Refusing admission" not in answer
    assert "first week" in answer  # ... but a PDF's title is its file name, so it is judged on its text

    # a list repeated run together on one line is quoted once
    merit = section("m", "https://c.example/admission/", "Admission", ["Scholarship"],
                    "- Scholarships for Meritorious students\n- Scholarships for children of single parent\n"
                    "- Scholarships for school toppers\n"
                    "- Scholarships for Meritorious students - Scholarships for children of single parent - "
                    "Scholarships for school toppers")
    assert ExtractiveAnswerer().answer("What scholarships are available?", [merit]).count("school toppers") == 1


def test_the_site_header_and_footer_facts_give_only_the_line_asked_about():
    from rag.llm.client import SITE_CHROME_TITLE, ExtractiveAnswerer

    chrome = RetrievedChunk(chunk_id="c", doc_id="home", url="https://c.example/", score=1, heading_path=[],
                            page_title=f"{SITE_CHROME_TITLE} (official website header and footer)",
                            text="COUNSELLING CODE : 4680\nPhone: 04562-251111\n[APPROVALS](https://c.example/approvals/)")
    answer = ExtractiveAnswerer().answer("What is the TNEA counselling code of AAACET?", [chrome])
    assert "4680" in answer and "04562" not in answer and "APPROVALS" not in answer


def test_photo_questions_show_the_photos_a_section_links_to(services):
    import asyncio

    from rag.llm.answer import linked_images

    chunk = RetrievedChunk(chunk_id="lib", doc_id="lib", url="https://c.example/library/", page_title="Library",
                           heading_path=["Department Library"], score=1,
                           text="Department: CSE | Library photo: [CLICK HERE TO VIEW](https://c.example/up/CSE-LIB.jpg)\n"
                                "Department: ECE | Library photo: [CLICK HERE TO VIEW](https://c.example/up/ECE-LIB.jpg)\n"
                                "[Online journals](https://journals.example/)")
    images = linked_images([chunk], 6)
    assert [im.original_url for im in images] == ["https://c.example/up/CSE-LIB.jpg", "https://c.example/up/ECE-LIB.jpg"]
    assert images[0].caption == "Department: CSE" and images[0].src == images[0].original_url


def test_a_slow_follow_up_rewrite_is_skipped_and_the_answer_still_comes(services, monkeypatch):
    import asyncio

    from rag.llm import answer as answer_module

    class SlowRewrite(FakeLLM):
        async def generate(self, system, messages):
            if system != SYSTEM_PROMPT:  # the rewrite of the follow-up
                await asyncio.sleep(3600)
            return await super().generate(system, messages)

    monkeypatch.setattr(answer_module, "REWRITE_SECONDS", 0.1)
    llm = SlowRewrite("Hostel fees are listed under Fees [S1].")
    history = [ChatTurn(role="user", content="Tell me about the hostel"), ChatTurn(role="assistant", content="...")]
    result = asyncio.run(AnswerService(services.retriever, llm).answer("what about its fees?", history))
    assert result.mode == "llm" and "Hostel fees" in result.answer


def test_source_previews_are_plain_text():
    from rag.llm.answer import source_out

    chunk = RetrievedChunk(chunk_id="c", doc_id="d", url="https://c.example/admission/online-admission/", page_title="Online Admission",
                           heading_path=["Online Admission"], score=1,
                           text="### Online Admission\nPlease fill the form below.\n[Fill in the form on the official website](https://c.example/admission/online-admission/)")
    assert source_out(1, chunk).snippet == "Online Admission Please fill the form below. Fill in the form on the official website"


async def test_no_answer_in_the_best_chunks_searches_wider_once(services):
    class Answers(FakeLLM):  # the question's rewriting for the search is not an answer
        async def generate(self, system, messages):
            if system != SYSTEM_PROMPT:
                return LLMAnswer(text="library timings", model="fake")
            self.calls.append(messages)
            found = self.reply and len(self.calls) > 1
            return LLMAnswer(text=self.reply if found else NO_ANSWER_MARKER, model="fake")

    llm = Answers("It is open till 8:00 PM [S1].")
    answers = AnswerService(services.retriever, llm, top_k=1)
    result = await answers.answer("library timings")
    assert result.mode == "llm" and "8:00 PM" in result.answer and result.sources and len(llm.calls) == 2
    first, second = (str(messages).count("<source id=") for messages in llm.calls)
    assert second > first

    still = Answers()
    result = await AnswerService(services.retriever, still, top_k=1).answer("library timings")
    assert result.mode == "no_answer" and len(still.calls) == 2  # once more, not for ever


LEAKED = "The official website content available to you does not cover this question."  # what a visitor once read


@pytest.mark.parametrize("reply, not_found", [
    (LEAKED, True), (f"{NO_ANSWER_MARKER}\n{LEAKED}", True), (f"Sorry!\n{NO_ANSWER_MARKER}", True), ("", True),
    ("I could not find any information about this on the college website.", True),
    ("The website doesn't mention a helipad. Please contact the college office.", True),
    ("இந்தத் தகவல் கல்லூரி இணையதளத்தில் இல்லை.", True),
    ("Indha details website la illa, college office ku call pannunga.", True),
    # answers, also when they add that something is not mentioned
    ("The canteen serves vegetarian food [S1]. The website does not mention today's menu.", False),
    ("The website does not list a fixed cut-off; general candidates need 45% [S1].", False),
    ("Yes, hostels are available for boys and girls.", False),
    ("The college does not have a swimming pool, but it has a gym and a sports ground.", False),
    ("Library la 45,000 books irukku.", False),
])
def test_a_reply_without_an_answer_is_recognised_with_and_without_its_mark(reply, not_found):
    from rag.llm.answer import says_not_found

    assert says_not_found(reply) is not_found


@pytest.mark.parametrize("question, language", [
    ("What is the tuition fee for B.Tech Data Science?", "english"),
    ("பி.டெக் டேட்டா சயின்ஸ் கட்டணம் எவ்வளவு?", "tamil"), ("tuition fee evlo", "thanglish"),
])
async def test_the_visitor_reads_a_friendly_sentence_not_the_instructions(services, question, language):
    from rag.llm.language import sentence

    class Leaks:
        name, calls = "leaks", 0

        async def generate(self, system, messages):
            if system == SYSTEM_PROMPT:
                self.calls += 1
                return LLMAnswer(text=LEAKED, model="fake")
            return LLMAnswer(text="What is the tuition fee for B.Tech Data Science?", model="fake")

    llm = Leaks()
    result = await service(services, llm).answer(question)
    assert result.answer == sentence("no_answer", language) and "available to you" not in result.answer
    assert result.mode == "no_answer" and result.sources == [] and result.images == []


def test_the_wider_search_is_tried_and_the_admin_sees_the_question(pipeline, services, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from rag.api.app import create_app
    from rag.feedback import FeedbackLog

    looked = []

    async def second_look(self, question, *rest):
        looked.append(question)

    monkeypatch.setattr(AnswerService, "_second_look", second_look)
    monkeypatch.setattr(services, "answers", service(services, FakeLLM(LEAKED)))
    settings = pipeline.settings.model_copy(update={"data_dir": tmp_path / "data"})
    question = "What is the tuition fee for B.Tech Data Science?"
    with TestClient(create_app(settings, services=services)) as client:
        assert client.post("/api/chat", json={"message": question}).json()["mode"] == "no_answer"
    assert looked == [question]
    assert [row["question"] for row in FeedbackLog(settings.data_dir / "feedback").report().unanswered] == [question]


def test_the_instructions_have_no_sentence_to_copy():
    assert "available to you" not in SYSTEM_PROMPT
