"""The language of a question, and of its answer.

The website is in English, so a question in Tamil, Hindi, Arabic, French... is translated into an
English search query (with the hosted LLM). The answer is in the language of the question: English,
Tamil or Thanglish (Tamil in English letters). It never changes by itself within a conversation:
reply_language() says which one, in this order.
1. "Reply in Tamil", "english la sollunga": the visitor asks for a language, and it stays.
2. A question spoken with the microphone set to Tamil: Tamil.
3. The language the question is written in.
4. Words that are the same in every language ("hostel fees?"), or a suggested question that was only
   picked: the language of the conversation so far, else the chat's own (the language button).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

from rag.retrieval.tanglish import has_tamil_letters, is_tamil

# Common English words, plus words people use when asking about a college.
_ENGLISH_WORDS = set("""
a an the is are was were be been am do does did can could will would should shall may might must have has had
what which who whom whose when where why how there here this that these those it its i me my we our you your they their
of to in on at by for from with about as and or not no yes if than then so any all some each every many much more most
please tell show give list find get know want need help available
college campus department dept course courses faculty staff professor principal hod admission admissions fee fees
hostel hostels bus transport library lab labs placement placements contact phone email address intake seats exam
exams result results scholarship scholarships canteen sports club clubs event events name names photo photos
""".split())
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def in_latin_letters(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return sum(1 for ch in letters if ord(ch) < 0x250 or "LATIN" in unicodedata.name(ch, "")) >= 0.5 * len(letters)


def is_english(text: str) -> bool:
    """True for English questions (and for questions too short to tell, like "AI&DS faculty").

    A question mostly in a non-Latin script (Tamil, Hindi, Arabic, Chinese...) is not English;
    a Latin-script question is English when enough of its words are common English words.
    """
    if not in_latin_letters(text):
        return False
    words = [w.lower() for w in _WORD_RE.findall(text) if len(w) > 1 or w.lower() in {"a", "i"}]
    if len(words) < 3:
        return True
    return sum(1 for w in words if w in _ENGLISH_WORDS) / len(words) >= 0.3


Language = Literal["", "english", "tamil", "thanglish", "other"]


class LanguageHints(BaseModel):
    """What the chat page knows about the visitor's language."""
    setting: Literal["en", "ta"] = "en"  # the chat's language (the header's button, or the microphone's pop-up)
    via: Literal["typed", "voice", "picked"] = "typed"  # picked: a suggested question, not the visitor's own words
    earlier: Language = ""  # the language of the answer before
    requested: bool = False  # the visitor asked for that language, so it stays


# words that make a sentence English; "hostel fees" or "CSE and ECE" could be from any conversation
_ENGLISH_SENTENCE = set("""a an the is are was were am be do does did can could will would shall should may have has had what which
who whom whose when where why how there this that these those it its i me my we our you your they their please tell show give
list find get know want need much many""".split())


def written_in(text: str, unknown: list[str] | None = None) -> Language:
    """"" when the words are used in every language. ``unknown``: its words the website never uses. A question
    in the website's own (English) words, or with a typo or two, is not in another language."""
    if has_tamil_letters(text):
        return "tamil"
    if is_tamil(text, unknown or ()):
        return "thanglish"
    if not is_english(text) and (unknown is None or len(unknown) >= 3 or not in_latin_letters(text)):
        return "other"
    return "english" if any(w.lower() in _ENGLISH_SENTENCE for w in _WORD_RE.findall(text)) else ""


_NAME = r"(english|tamil|tha?nglish|tanglish|tamlish)"
_START = r"(?:^|[.,;:!?]\s*|\b(?:please|pls|plz|kindly|you|to|and|then|now|just|ok|okay|bro)\s+)"
_END = r"(?:\s+(?:only|please|pls|plz|from now on|hereafter))*"
_REQUEST_RES = [re.compile(pattern, re.I) for pattern in (
    # "reply in Tamil", "please change the language to English", "can you speak Tamil?"
    rf"{_START}(?:reply|respond|answer|speak|talk|chat|explain|say|tell|write|switch|change|continue|translate)"
    rf"(?:\s+(?:me|us|it|this|that|the|your|my|answers?|language|back|please|only|again|everything|all)){{0,4}}"
    rf"\s+(?:in|to|into)\s+{_NAME}\b{_END}",
    rf"{_START}(?:speak|talk)\s+{_NAME}\b{_END}",
    # "in Tamil", "Tamil please", "... in Tamil please"
    rf"^\s*(?:in|to)\s+{_NAME}\b{_END}(?=\s*[.!?]*\s*$)",
    rf"^\s*{_NAME}\s+(?:only|please|pls|plz)(?=\s*[.!?]*\s*$)",
    rf"\bin\s+{_NAME}\s+(?:please|pls|plz)\b",
    # "tamil la sollunga", "english la reply pannunga"
    rf"\b{_NAME}\s*(?:laye|leye|la|le|il)\s+(?:(?:enaku|enakku|mattum|badhil|bathil|pathil|answer|reply|explain|please)\s+){{0,3}}"
    r"(?:sol+u\w*|solra\w*|solringa|pesu\w*|pesa\w*|reply|answer|explain|badhil|bathil|pathil)\b"
    r"(?:\s+(?:pannunga|pannu|panunga|kudunga|kodunga|sollunga|please|pls))*",
    # "தமிழில் சொல்லுங்கள்"
    r"(தமிழில்|தமிழிலேயே|தமிழ்ல|ஆங்கிலத்தில்|ஆங்கிலத்திலேயே|இங்கிலீஷில்|இங்கிலீஷ்ல|தங்கிலீஷில்|தங்கிலீஷ்ல)\s+"
    r"(?:(?:எனக்கு|மட்டும்|பதில்|தயவுசெய்து)\s+){0,2}(?:சொல்|பதில|பேசு|பேசவு|கூறு|விளக்)\S*",
)]
_FILLER = set("""please pls plz kindly can could will would you i we want to like and then now just ok okay bro sir madam from on
hereafter only it that this again me the answer yes no hi hello so ini inime இனி இனிமேல் தயவுசெய்து""".split())


def language_request(text: str) -> tuple[Language, str]:
    """A language the visitor asks for, and what is left of the question: "bus fees? reply in Tamil" ->
    ("tamil", "bus fees?"), "tamil la sollunga" -> ("tamil", ""), "Is B.Tech taught in English?" -> ("", as it is)."""
    for pattern in _REQUEST_RES:
        match = pattern.search(text)
        if not match:
            continue
        name = match.group(1).lower()
        language: Language = ("english" if name.startswith(("eng", "ஆங்", "இங்")) else
                              "tamil" if name == "tamil" or name.startswith("தமி") else "thanglish")
        lead = re.match(r"[.,;:!?]", match.group(0))
        rest = re.sub(r"\s+", " ", f"{text[: match.start()]}{lead.group(0) if lead else ''} {text[match.end():]}").strip(" ,;:-")
        words = re.findall(r"[\w\u0B80-\u0BFF]+", rest.lower())
        return language, "" if all(w in _FILLER for w in words) else rest
    return "", text


def reply_language(question: str, hints: LanguageHints, earlier: list[str], unknown) -> Language:
    """See the top of this file. ``earlier``: the visitor's questions before (used when the page sends no
    language for the last answer); ``unknown``: text -> its words the website never uses."""
    if hints.requested and hints.earlier:
        return hints.earlier
    if hints.via == "voice" and hints.setting == "ta":
        return "tamil"
    written = written_in(question, unknown(question))
    if written and not (hints.via == "picked" and written == "english"):
        return written
    if hints.earlier:
        return hints.earlier
    for text in reversed(earlier):
        if before := written_in(text, unknown(text)):
            return before
    return "tamil" if hints.setting == "ta" else "english"


# the name of a language as the first line of a reply ("**Thanglish**", "Reply in English:"), or the name of the
# reply's own language in front of its first sentence ("Thanglish: ..."; not "தமிழ்: 35", the marks in Tamil)
_LANGUAGE_NAMES = {"english": r"english", "tamil": r"tamil", "thanglish": r"tha?nglish|tanglish|tamlish"}
_SUBJECT_NAMES = r"english|tamil|ஆங்கிலம்|ஆங்கிலத்தில்|இங்கிலீஷ்|தமிழ்|தமிழில்"  # also departments and school subjects
_ONLY_LANGUAGES = _LANGUAGE_NAMES["thanglish"] + r"|தங்கிலீஷ்|தங்கிலிஷ்"
_LABEL_START = r"^[\s#*_>(\[\"'`]*(?:(?:reply|answer|response|language)\s*(?:in\b|:)?\s*)?"
_LABEL_END = r"[*_)\]\"'`]*\s*:?[*_)\]\"'`]*[ \t]*\n+"
_LABEL_LINE_RE = re.compile(rf"{_LABEL_START}(?:(?:{_SUBJECT_NAMES})\s*\(?)?(?:{_ONLY_LANGUAGES}){_LABEL_END}", re.I)
_SUBJECT_LINE_RE = re.compile(rf"{_LABEL_START}(?:{_SUBJECT_NAMES}){_LABEL_END}", re.I)
_LABEL_PREFIX_RES = {language: re.compile(rf"{_LABEL_START}(?:{names})[*_)\]\"'`]*\s*:[*_]*\s*", re.I)
                     for language, names in _LANGUAGE_NAMES.items()}
_ABOUT_A_LANGUAGE_RE = re.compile(r"english|tamil(?!\s*nadu)|ஆங்கில|இங்கிலீஷ|தமிழ்(?!நாடு|\s*நாடு)|தமிழி", re.I)


def without_language_label(text: str, language: str, question: str = "") -> str:
    """The AI model is told "Reply in Thanglish" and sometimes writes the name of the language above its answer.
    "English" and "Tamil" stay when the question is about them: there they can be a real heading (the department)."""
    patterns = [_LABEL_LINE_RE]
    if not _ABOUT_A_LANGUAGE_RE.search(question):
        patterns.append(_SUBJECT_LINE_RE)
    if language == "thanglish" or len(patterns) > 1:
        patterns += filter(None, [_LABEL_PREFIX_RES.get(language)])
    for pattern in patterns:
        if match := pattern.match(text):
            return text[match.end():].lstrip() or text
    return text


# Arivazhai's own sentences (the rest is written by the AI model)
SENTENCES: dict[str, dict[str, str]] = {
    "no_answer": {
        "english": "I couldn't find this in the official AAACET website content I have access to. "
                   "Please check the official website or contact the college office directly.",
        "tamil": "இந்தத் தகவல் AAACET அதிகாரப்பூர்வ இணையதளத்தில் எனக்குக் கிடைக்கவில்லை. "
                 "இணையதளத்தைப் பாருங்கள் அல்லது கல்லூரி அலுவலகத்தை நேரடியாகத் தொடர்பு கொள்ளுங்கள்.",
        "thanglish": "Indha details AAACET official website la enakku kidaikkala. "
                     "Website la check pannunga, illana college office ah direct ah contact pannunga.",
    },
    "refused": {
        "english": "I can't help with that request. Please ask about AAACET's admissions, courses, "
                   "facilities or other college information.",
        "tamil": "இதற்கு என்னால் உதவ முடியாது. AAACET சேர்க்கை, படிப்புகள், வசதிகள் பற்றிக் கேளுங்கள்.",
        "thanglish": "Idhuku ennala help panna mudiyadhu. AAACET admission, courses, facilities pathi kelunga.",
    },
    "language_set": {
        "english": "Sure, I'll answer in English from now on. What would you like to know about the college?",
        "tamil": "சரி, இனி தமிழில் பதில் சொல்கிறேன். கல்லூரியைப் பற்றி என்ன தெரிந்துகொள்ள விரும்புகிறீர்கள்?",
        "thanglish": "Seri, ini Thanglish la badhil solren. College pathi enna therinjikanum?",
    },
}


def sentence(key: str, language: str) -> str:
    return SENTENCES[key].get(language) or SENTENCES[key]["english"]
