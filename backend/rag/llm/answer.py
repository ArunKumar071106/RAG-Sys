"""Grounded answer generation.

retrieve (hybrid text + images) -> evidence check -> prompt the LLM (or
extractive fallback) -> validate citations -> strip unknown links ->
return answer + cited official sources + relevant images.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from html import escape
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from rag.index.bm25 import tokenize
from rag.llm.client import AnthropicLLM, ExtractiveAnswerer, LLMUnavailable
from rag.llm.language import Language, LanguageHints, in_latin_letters, is_english, language_request, reply_language, sentence, \
    without_language_label, written_in
from rag.llm.prompts import (ANSWER_TRANSLATE_PROMPT, CONTEXT_PROMPT, NO_ANSWER_MARKER, SYSTEM_PROMPT, TRANSLATE_PROMPT,
                             build_context, build_user_message)
from rag.models import RetrievedChunk, RetrievedImage
from rag.retrieval.counts import ID_PREFIX as COUNTS_PREFIX
from rag.retrieval.hybrid import HybridRetriever, expand_query
from rag.utils import MD_LINK_RE, short_id, strip_md_links
from rag.retrieval.suggest import department_in
from rag.retrieval.tanglish import is_tamil

log = logging.getLogger(__name__)

NO_ANSWER_TEXT = sentence("no_answer", "english")
_CITATION_RE = re.compile(r"\[(S|I)(\d+)\]")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<![(\[])https?://[^\s)\]]+")
_WANTS_IMAGES_RE = re.compile(
    r"\b(photos?|pictures?|pics?|images?|gallery|posters?|notices?|brochures?|show me|look(s)? like|view of)\b", re.I
)
_DEPARTMENT_WORDS = {"lab", "labs", "laboratory", "laboratories", "faculty", "faculties", "staff", "hod", "head", "syllabus",
                     "curriculum", "vision", "mission", "achievements", "intake", "seats", "professor", "professors",
                     "teachers", "events", "association", "courses", "course", "toppers", "results"}
_FOLLOWUP_RE = re.compile(
    r"^\s*(and|also|then|so|what about|how about|same for)\b|\b(it|its|it's|they|them|their|those|these|that one|he|she|his|her)\b",
    re.I,
)


# "The website content does not cover this question.": no answer, though the model left out its mark
_NOT_FOUND_RES = [re.compile(pattern, re.I) for pattern in (
    r"\b(website|content|information|details?|evidence|sources?|question)\b.*(\bnot\b|n['’]t\b|\bno\b).*"
    r"\b(cover|mention|contain|include|provide|have|has|state|list|specif|address|available|found|find)",
    r"(\bnot\b|n['’]t\b|\bunable to\b|\bno\b).*\b(find|found|have|information|details?|mention\w*)\b.*\b(website|content|information|details?|evidence|sources?|question|this|that)\b",
    r"(இணையதள|வலைத்தள|தகவல்|விவர).*(இல்லை|கிடைக்கவில்லை|குறிப்பிடப்படவில்லை|இடம்பெறவில்லை|வழங்கப்படவில்லை|கண்டறிய முடியவில்லை)",
    r"\b(website|details?|information|info|thagaval|vivaram)\b.*\b(illa|illai|illainga|kidaikk?ala|kidaikk?avillai|mention pannala|mention aagala|sollala|kudukk?ala)\b",
)]
NOT_FOUND_CHARS = 300  # longer than this, a reply says something


def says_not_found(raw: str) -> bool:
    """A reply without an answer, marked or not. One that cites a source is an answer, also when it adds that a
    detail is not mentioned; so is one whose first sentence tells something."""
    text = raw.replace(NO_ANSWER_MARKER, "").strip()
    if not text or raw.lstrip().startswith(NO_ANSWER_MARKER):
        return True
    if _CITATION_RE.search(text):
        return False
    if NO_ANSWER_MARKER in raw:
        return True
    first = re.split(r"(?<=[.!?])\s|\n", text, maxsplit=1)[0]
    return len(text) <= NOT_FOUND_CHARS and any(pattern.search(first) for pattern in _NOT_FOUND_RES)


HISTORY_TURN_CHARS = 2000  # what a prompt uses of each earlier turn
REWRITE_SECONDS = 15.0  # rewriting a follow-up for searching; skipped when slower
SECOND_LOOK_SECONDS = 15.0  # the least time worth starting a second look with
ANSWER_BUDGET_SECONDS = 80.0  # a whole answer, under the browser's 90 s (chatTimeoutMs in frontend/js/config.js)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str

    @field_validator("content")
    @classmethod
    def _trim(cls, value: str) -> str:
        # an earlier answer can be a long table: keep its start rather than rejecting every later question
        return value[:HISTORY_TURN_CHARS]


class SourceOut(BaseModel):
    id: str
    chunk_id: str
    title: str
    url: str
    heading: str
    snippet: str
    score: float


class ImageOut(BaseModel):
    id: str
    image_id: str
    src: str  # served by this API
    original_url: str
    source_page: str
    page_title: str
    heading: str
    alt: str
    caption: str
    ocr_text: str
    description: str
    description_is_ai_generated: bool
    width: int
    height: int


class ChatResult(BaseModel):
    answer: str
    mode: Literal["llm", "extractive", "no_answer"]
    insufficient_evidence: bool
    sources: list[SourceOut] = Field(default_factory=list)
    related_sources: list[SourceOut] = Field(default_factory=list)
    images: list[ImageOut] = Field(default_factory=list)
    notice: str = ""
    model: str = ""
    timings_ms: dict[str, int] = Field(default_factory=dict)
    # Not in English and an AI service is set up, so POST /api/translate can give an English version.
    translatable: bool = False
    # The language of the answer, and whether the visitor asked for it: the page sends both with the next question.
    language: Language = ""
    language_requested: bool = False
    # Full questions to offer next, about the same department or related topics.
    follow_ups: list[str] = Field(default_factory=list)


def _snippet(text: str, limit: int = 240) -> str:
    """A plain-text preview of a source: no heading marks, and links as their words only (the page shows
    it as text, so "[Fill in the form](https://...)" would appear as written)."""
    text = re.sub(r"^#+\s*", "", strip_md_links(text), flags=re.M)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def source_out(index: int, chunk: RetrievedChunk) -> SourceOut:
    return SourceOut(id=f"S{index}", chunk_id=chunk.chunk_id, title=chunk.page_title, url=chunk.url,
                     heading=" > ".join(chunk.heading_path), snippet=_snippet(chunk.text), score=chunk.score)


_IMAGE_FILE_RE = re.compile(r"\.(jpe?g|png|webp|gif)$", re.I)


def linked_images(chunks: list[RetrievedChunk], limit: int) -> list[ImageOut]:
    """Photos a section links to, as image cards labelled with their row: "Department: CSE"."""
    out: list[ImageOut] = []
    seen: set[str] = set()
    for chunk in chunks:
        for line in chunk.text.splitlines():
            for match in MD_LINK_RE.finditer(line):
                url = match.group(2)
                if not _IMAGE_FILE_RE.search(url) or url in seen:
                    continue
                seen.add(url)
                cells = [c for c in line.split(" | ") if match.group(0) not in c]
                label = strip_md_links(" | ".join(cells) if " | " in line else line).strip(" -")[:120]
                out.append(ImageOut(id=f"L{len(out) + 1}", image_id="link-" + short_id(url), src=url, original_url=url,
                                    source_page=chunk.url, page_title=chunk.page_title,
                                    heading=chunk.heading_path[-1] if chunk.heading_path else chunk.page_title,
                                    alt=label, caption=label, ocr_text="", description="",
                                    description_is_ai_generated=False, width=0, height=0))
                if len(out) >= limit:
                    return out
    return out


def image_out(index: int, image: RetrievedImage) -> ImageOut:
    return ImageOut(id=f"I{index}", image_id=image.image_id, src=f"/api/images/{image.image_id}/file",
                    original_url=image.url, source_page=image.source_page, page_title=image.page_title,
                    heading=image.heading, alt=image.alt, caption=image.caption, ocr_text=image.ocr_text,
                    description=image.description, description_is_ai_generated=bool(image.description),
                    width=image.width, height=image.height)


def sanitize_links(answer: str, allowed_urls: set[str]) -> str:
    """Remove any URL the model wrote that is not one of the retrieved official URLs."""
    def md(match: re.Match) -> str:
        return match.group(0) if match.group(2) in allowed_urls else match.group(1)

    answer = _MD_LINK_RE.sub(md, answer)
    return _BARE_URL_RE.sub(lambda m: m.group(0) if m.group(0) in allowed_urls else "", answer)


def renumber_citations(answer: str, n_sources: int, n_images: int) -> tuple[str, list[int], list[int]]:
    """Drop citations to non-existent evidence and renumber the rest compactly.

    Returns the rewritten answer and the original (1-based) indices of cited
    sources and images, in order of first citation.
    """
    cited_s: list[int] = []
    cited_i: list[int] = []
    for kind, num in _CITATION_RE.findall(answer):
        n = int(num)
        if kind == "S" and 1 <= n <= n_sources and n not in cited_s:
            cited_s.append(n)
        if kind == "I" and 1 <= n <= n_images and n not in cited_i:
            cited_i.append(n)

    def repl(match: re.Match) -> str:
        kind, n = match.group(1), int(match.group(2))
        order = cited_s if kind == "S" else cited_i
        return f"[{kind}{order.index(n) + 1}]" if n in order else ""

    answer = _CITATION_RE.sub(repl, answer)
    answer = re.sub(r"[ \t]+([.,;:])", r"\1", answer)
    return answer.strip(), cited_s, cited_i


class AnswerService:
    def __init__(self, retriever: HybridRetriever, llm: AnthropicLLM | None, history_turns: int = 6,
                 top_k: int = 6, image_top_k: int = 4):
        self.retriever = retriever
        self.llm = llm
        idf = getattr(getattr(retriever.bm25_text, "_bm25", None), "idf", None) or {}
        floor = max(idf.values(), default=1.0)
        self.extractive = ExtractiveAnswerer(lambda t: max(idf.get(t, floor), 0.05),
                                             whole_sections=retriever.settings.extractive_whole_sections)
        self.history_turns = history_turns
        self.top_k = top_k
        self.image_top_k = image_top_k

    def _search(self, query: str):
        text = self.retriever.search_text(query, self.top_k)
        images = self.retriever.search_images(query, self.image_top_k, text.chunks) if text.chunks else []
        return text, images

    async def _generate(self, system: str, messages: list[dict], limit: float | None = None):
        """One call to the answer model, never longer than its timeout (plus a margin) or the given limit:
        a model or network that hangs ends in the extractive answer, never in a page waiting forever."""
        default = getattr(self.retriever.settings, "llm_timeout_seconds", 45.0) + 5
        limit = default if limit is None else max(1.0, min(limit, default))
        try:
            return await asyncio.wait_for(self.llm.generate(system, messages), limit)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise LLMUnavailable(f"No answer from the AI model within {limit:.0f} s") from exc

    def _leans_on_earlier(self, question: str) -> bool:
        """A follow-up that needs the conversation to be searched: "what about its labs?", "and ECE?",
        "fees?" - a reference word, or too few words of its own."""
        asked = tokenize(self.retriever.normalize_query(question))
        return bool(_FOLLOWUP_RE.search(question)) or len(asked) <= 2

    def retrieval_query(self, question: str, history: list[ChatTurn]) -> str:
        """What to search for a question that may lean on the previous one (without an LLM):
        "what about its labs?" after a CSE question searches CSE labs, "and ECE?" after "faculty of
        CSE" searches ECE faculty, and other follow-ups ("what about fees?") borrow the previous question."""
        previous = next((t.content for t in reversed(history) if t.role == "user"), "")
        if not previous:
            return question
        settings = self.retriever.settings
        asked = self.retriever.normalize_query(question)
        followup = bool(_FOLLOWUP_RE.search(question)) and len(tokenize(question)) <= 10 or not tokenize(asked)
        # "labs?", "and the HOD?" right after a department question are about that department
        short = len(tokenize(asked)) <= 3 and bool(set(tokenize(asked)) & _DEPARTMENT_WORDS)
        now, before = department_in(question, settings), department_in(previous, settings)
        if now and before and now != before and followup:
            # same request about another department: the earlier question, with the department swapped
            earlier = expand_query(previous, settings.query_expansions)
            swapped = re.sub(re.escape(before), now, earlier, count=1, flags=re.I)
            if swapped != earlier:
                return swapped
            dept_words = set(tokenize(before))
            intent = " ".join(w for w in tokenize(self.retriever.normalize_query(previous)) if w not in dept_words)
            return f"{question} {intent}".strip()
        if before and not now and (followup or short):
            return f"{question} {before}"
        return f"{previous} {question}" if followup else question

    def _in_tamil(self, question: str) -> bool:
        """Asked in Tamil, on a Tamil or an English keypad ("fees evlo")."""
        return is_tamil(question, self.retriever.unknown_words(question))

    def _messages(self, question: str, context: str, history: list[ChatTurn], query: str = "", language: str = "") -> list[dict]:
        turns = [t for t in history if t.content.strip()][-self.history_turns * 2:]
        while turns and turns[0].role != "user":
            turns = turns[1:]
        messages: list[dict] = []
        for turn in turns:
            if messages and messages[-1]["role"] == turn.role:
                messages[-1]["content"] += "\n\n" + turn.content[:HISTORY_TURN_CHARS]
            else:
                messages.append({"role": turn.role, "content": turn.content[:HISTORY_TURN_CHARS]})
        if messages and messages[-1]["role"] == "user":
            messages.append({"role": "assistant", "content": "(previous question noted)"})
        messages.append({"role": "user", "content": build_user_message(
            question, context, query if query != question and self._in_tamil(question) else "", language)})
        return messages

    async def search_query(self, question: str, history: list[ChatTurn]) -> str:
        """The English query to search the website with. With an LLM, a follow-up is rewritten into
        a standalone question using the earlier ones, and other languages are translated; without
        one, follow-ups borrow from the previous question and the rest is searched as written."""
        query = self.retrieval_query(question, history)
        earlier = [t.content[:300] for t in history if t.role == "user" and t.content.strip()][-3:]
        # typed the way people chat ("hostal fess evlo bro", "wat r the documnets"): words the website never
        # uses; the search corrects close typos itself, the AI model rewrites the rest into the website's words
        casual = bool(self.retriever.unknown_words(question))
        if self._in_tamil(question) and len(question.split()) > 3:
            casual = True  # "fees evlo" is searched as "fees how much"; a sentence needs the AI model
        if self.llm is None or (is_english(question) and not earlier and not casual):
            return query
        if is_english(question) and not casual and not self._leans_on_earlier(question):
            # "What is the hostel fee?" after other questions stands on its own: no second model call
            # (which would double the wait) before the answer
            return query
        if earlier:
            listed = "\n".join(f"- {escape(q)}" for q in earlier)
            prompt, content = CONTEXT_PROMPT, f"<conversation>\n{listed}\n</conversation>\n<question>{escape(question)}</question>"
        else:
            prompt, content = TRANSLATE_PROMPT, f"<question>{escape(query)}</question>"
        try:
            # a quick step: when the model is slow, search with the question as asked instead
            result = await self._generate(prompt, [{"role": "user", "content": content}], limit=REWRITE_SECONDS)
        except LLMUnavailable as exc:
            log.warning("Could not rewrite the question for searching: %s", exc)
            return query
        rewritten = result.text.strip().splitlines()[0].strip() if result.text.strip() and not result.refused else ""
        return rewritten or query

    async def translate(self, text: str, language: str = "English") -> str:
        """An answer in another language (for the "Show in English" button); links stay official."""
        if self.llm is None:
            raise LLMUnavailable("No AI answer service is configured")
        result = await self._generate(ANSWER_TRANSLATE_PROMPT.format(language=language),
                                         [{"role": "user", "content": f"<answer>\n{text}\n</answer>"}])
        if result.refused or not result.text.strip():
            raise LLMUnavailable("The translation was not returned")
        allowed = set(re.findall(r"https?://[^\s)\]>]+", text))
        # a heading of the answer itself ("English", the department) stays, a name the model added goes
        first_line = text.strip().partition("\n")[0]
        return sanitize_links(without_language_label(result.text.strip(), language.lower(), first_line), allowed)

    @staticmethod
    def asked(message: str, history: list[ChatTurn]) -> tuple[str, list[ChatTurn]]:
        """The question to answer, and what came before it. "Bus fees? Reply in Tamil" asks "Bus fees?";
        only "tamil la sollunga" asks the question before once more. "" when there is none."""
        question = language_request(message)[1]
        while not question:
            last = next((i for i in range(len(history) - 1, -1, -1) if history[i].role == "user"), None)
            if last is None:
                return "", []
            question, history = language_request(history[last].content)[1], history[:last]
        return question, history

    async def answer(self, message: str, history: list[ChatTurn] | None = None, hints: LanguageHints | None = None) -> ChatResult:
        started = time.perf_counter()
        hints = hints or LanguageHints()
        requested = language_request(message)[0]
        question, history = self.asked(message, history or [])
        language = requested or reply_language(question, hints, [t.content for t in history if t.role == "user"],
                                               self.retriever.unknown_words)
        if question:
            result = await self._answer(question, history, language)
        else:
            result = ChatResult(answer=sentence("language_set", language), mode="llm", insufficient_evidence=False)
        result.language, result.language_requested = language, bool(requested or hints.requested and hints.earlier)
        timings = result.timings_ms or {}
        log.info("Answered in %.1f s (search %.1f s, %s %.1f s)", time.perf_counter() - started,
                 timings.get("retrieval", 0) / 1000, result.mode, timings.get("generation", 0) / 1000)
        # an AI answer in another language can be shown in English on request; an English list of names
        # ("Transfer Certificate, Aadhar Card") has few common English words, so there the letters decide
        english = in_latin_letters(result.answer) if language == "english" else is_english(result.answer)
        result.translatable = (self.llm is not None and result.mode != "extractive"
                               and (language in ("tamil", "thanglish") or not english))
        return result

    @staticmethod
    def _no_answer(raw: str) -> bool:
        return says_not_found(raw)

    async def _second_look(self, question: str, query: str, history: list[ChatTurn], seen: list, images: list,
                           left: float, language: str, counts: list[RetrievedChunk]) -> tuple[list, str] | None:
        """The model found no answer in the best chunks: ask once more with a wider search, so a page ranked
        25th still answers. None when there is nothing more to read, no time, or still no answer."""
        top_k = self.retriever.settings.retry_top_k
        if top_k <= self.top_k or left < SECOND_LOOK_SECONDS:
            return None
        try:
            wide = await asyncio.to_thread(self.retriever.search_text, query, top_k)
            chunks = counts + self.retriever.complete(wide.chunks)
            if {c.chunk_id for c in chunks} <= {c.chunk_id for c in seen}:
                return None
            result = await self._generate(SYSTEM_PROMPT, self._messages(question, build_context(chunks, images), history, query, language),
                                          limit=left - 2)
        except LLMUnavailable as exc:
            log.warning("No second look for an answer: %s", exc)
            return None
        raw = without_language_label(result.text, language, f"{question} {query}")
        found = not result.refused and not self._no_answer(raw)
        log.info("Second look with %d chunks: %s", len(chunks), "answered" if found else "still no answer")
        return (chunks, raw) if found else None

    async def _answer(self, question: str, history: list[ChatTurn], language: str) -> ChatResult:
        timings: dict[str, int] = {}
        t0 = time.perf_counter()
        query = await self.search_query(question, history)
        # the search (embedding, Qdrant over the network) runs in a worker thread: a slow call must not stop
        # the server from answering anything else meanwhile
        text, images = await asyncio.to_thread(self._search, query)
        timings["retrieval"] = int((time.perf_counter() - t0) * 1000)

        language_notice = "" if self.llm is not None or is_english(question) else (
            "Questions in other languages are answered in English quotes; set up the AI answer service"
            " (GEMINI_API_KEY) to ask and get answers in any language.")
        # "how many faculty have a doctorate?": numbers counted from the tables (only the AI model can use them)
        counts = await asyncio.to_thread(self.retriever.counts_for, question, query, text.chunks) if self.llm is not None else []
        if not text.chunks and not counts:
            return ChatResult(answer=sentence("no_answer", language), mode="no_answer", insufficient_evidence=True, notice=language_notice,
                              timings_ms=timings)
        quotable = self.retriever.complete(text.chunks)
        text.chunks = counts + quotable

        notice = ""
        model = ""
        raw = ""
        mode: Literal["llm", "extractive", "no_answer"] = "llm"
        t1 = time.perf_counter()
        if self.llm is not None:
            try:
                # what is left of the question's budget, so the answer arrives before the browser gives up
                left = ANSWER_BUDGET_SECONDS - (time.perf_counter() - t0)
                result = await self._generate(SYSTEM_PROMPT, self._messages(question, build_context(text.chunks, images), history, query, language),
                                              limit=left)
                log.info("%s answered in %.1f s", getattr(self.llm, "name", "LLM"), time.perf_counter() - t1)
                model = result.model
                if result.refused:
                    return ChatResult(answer=sentence("refused", language), mode="no_answer", insufficient_evidence=True,
                                      model=model, timings_ms=timings)
                raw = without_language_label(result.text, language, f"{question} {query}")
                if self._no_answer(raw):
                    wider = await self._second_look(question, query, history, text.chunks, images,
                                                    ANSWER_BUDGET_SECONDS - (time.perf_counter() - t0), language, counts)
                    if wider:
                        text.chunks, raw = wider
            except LLMUnavailable as exc:
                log.warning("LLM unavailable, falling back to extractive answer: %s", exc)
                notice = "The AI answer service is temporarily unavailable, so this answer quotes the official website directly."
                mode = "extractive"
                text.chunks = quotable
        else:
            mode = "extractive"
            notice = " ".join(filter(None, ["Answers quote the official website directly (AI answer generation is not configured).",
                                            language_notice]))
        if mode == "extractive":
            # a photo question is answered by the images: one short section of text with them
            raw = self.extractive.answer(self.retriever.normalize_query(query), text.chunks,
                                         **({"max_sources": 1, "budget": 4} if _WANTS_IMAGES_RE.search(question) and images else {}))
        timings["generation"] = int((time.perf_counter() - t1) * 1000)

        sources_all = [source_out(i, c) for i, c in enumerate(text.chunks, start=1)]
        pages = [s for s in sources_all if not s.chunk_id.startswith(COUNTS_PREFIX)]  # "related" are pages to read
        images_all = [image_out(i, im) for i, im in enumerate(images, start=1)]
        allowed_urls = ({c.url for c in text.chunks} | {im.url for im in images} | {im.source_page for im in images}
                        # links the website gives in the text: the online application form, a brochure, a photo
                        | {m.group(2) for c in text.chunks for m in MD_LINK_RE.finditer(c.text)})

        if self._no_answer(raw):
            # the model's own "not covered" sentence, when it is marked and in the answer's language
            said = raw.replace(NO_ANSWER_MARKER, "").strip() if mode == "llm" and language != "english" and NO_ANSWER_MARKER in raw else ""
            said = without_language_label(said, language, f"{question} {query}")
            if said and written_in(said) != language:
                said = ""
            return ChatResult(answer=said or sentence("no_answer", language), mode="no_answer", insufficient_evidence=True,
                              related_sources=[r.model_copy(update={"id": f"R{n}"}) for n, r in enumerate(pages[:3], start=1)],
                              model=model, notice=notice, timings_ms=timings)

        answer = sanitize_links(raw.replace(NO_ANSWER_MARKER, "").strip(), allowed_urls)
        answer, cited_s, cited_i = renumber_citations(answer, len(sources_all), len(images_all))
        if not cited_s:
            # The model answered without citing: show what it was given, never nothing.
            cited_s = list(range(1, min(3, len(sources_all)) + 1))
        sources = []
        for new_idx, orig in enumerate(cited_s, start=1):
            sources.append(sources_all[orig - 1].model_copy(update={"id": f"S{new_idx}"}))
        cited_pages = {s.url for s in sources}

        # Images the answer cites, then images from the cited pages; images from other pages
        # only when the question asks for pictures ("show me photos of ...").
        wants_images = bool(_WANTS_IMAGES_RE.search(question))
        chosen_images = [images_all[i - 1] for i in cited_i]
        if wants_images:
            # photos the cited sections link to ("Library photo: CLICK HERE TO VIEW" per department) are the
            # ones asked for: before the images found by search, which are often thumbnails
            linked = linked_images([c for c in text.chunks if c.url in cited_pages], self.image_top_k + 2)
            chosen_images = [*linked, *[im for im in chosen_images if im.original_url not in {x.original_url for x in linked}]]
        from_cited_pages = [im for im in images_all if im.source_page in cited_pages]
        others = [im for im in images_all if im.source_page not in cited_pages] if wants_images else []
        for image in from_cited_pages + others:
            if len(chosen_images) >= self.image_top_k + (2 if wants_images else 0):
                break
            if image not in chosen_images:
                chosen_images.append(image)
        chosen_images = [im.model_copy(update={"id": f"I{n}"}) for n, im in enumerate(chosen_images, start=1)]

        return ChatResult(answer=answer, mode=mode, insufficient_evidence=False, sources=sources, images=chosen_images,
                          related_sources=[r.model_copy(update={"id": f"R{n}"}) for n, r in enumerate(
                              [s for s in pages if s.chunk_id not in {x.chunk_id for x in sources}][:3], start=1)],
                          notice=notice, model=model, timings_ms=timings)
