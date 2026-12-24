"""Tamil typed on an English keypad ("hostel la food epdi irukum", "fees evlo").

The website is in English, so the Tamil words of such a question are turned into the English words the
search can find, and the question is recognised as Thanglish, so it is answered in Thanglish (rag/llm/language.py). Everyone spells differently (evlo, evalo, evvalavu; irukka, iruka, irukkaa), so words
are compared by how they sound: doubled letters count once, "th" and "dh" are the same letter.
"""

from __future__ import annotations

import re

# English meaning ("" = says nothing about the topic) -> spellings
_WORDS: dict[str, str] = {
    "how much": "evlo evalo evlavu evalavu evvalavu evvalo evlovu evalavo",
    "how many": "ethana ethanai ethanaiyo ettana",
    "what": "enna ennanga ennanu ennannu ennathu ennadhu ennaku",
    "where": "enga engey engae engu engaiyo engirundhu engeyirukku",
    "how": "eppadi epadi epdi eppdi eppati epti eppadinu epdinu eppudi",
    "when": "eppo eppa epo eppodhu eppozhudhu eppolutu eppavum",
    "who": "yaar yaaru yaru yaarukku yaaruku yaarellam",
    "which": "endha entha edhu ethu endhentha enthentha",
    "why": "yaen ean edhukku ethuku ethukku edhuku",
    "available": "iruka irukka iruku irukku irukudha irukutha irukkudha irukkutha irukum irukkum irukanga irukkanga "
                 "irukaanga irukuma irukkuma iruke irukke irukuthu irukudhu irukaa kidaikuma kidaikkuma kidaikum kidaikkum "
                 "kedaikuma kedaikkum kidaikkutha",
    "needed": "venum vennum venuma vendum venam vendiyathu vendiya vendi theva thevai thevaiya thevaipadum thevapadum",
    "not": "illa illai illaya illaiya illana illama",
    "can": "mudiyuma mudiyum mudiyathu mudiyala mudiuma mudium",
    "show": "kaatu kaattu kaatunga kaattunga kaamikanga kaaminga kaminga",
    "from": "irundhu irunthu irundu irunthe",
    "about": "pathi patri pattri paththi pathina",
    "good": "nalla nallaa nallairuka nallatha",
    "join": "sera seralam serlam serlama seralama seranum serradhu serrathu seruvathu sernthu sernthal serndha serthu",
    "": "sollunga sollu sollungal solunga solluga sollungalen solringa solreenga sollamudiyuma theriyuma theriyum "
        "theriyala theriyanum therinja therinjikanum kudunga kodunga kudukanum tharuvanga tharuvinga taruvanga kudupanga "
        "panrathu panradhu pannrathu pannradhu pannanum pananum pannalam pannalama pannuvathu pannuvadhu pannunga panunga "
        "pannuvanga panna panni panren pannitu pannina panringa panreenga seiyanum seyyanum seivathu seiyalam "
        "naan nan enaku enakku ennoda enoda ennudaiya engaluku engalukku namma namba nanga naanga neenga ninga unga ungal "
        "ungaluku ungalukku unaku unakku unnoda indha intha andha antha adhu athu idhu ithu inga anga avanga ivanga "
        "avaru ivaru ellam ellaam ellame edhavathu ethavathu ethachum edhachum mattum mattuma koodava romba konjam "
        "apram appuram aprm apuram appo ippo ipo ippa ipavum aanal aagum aguma aaguma agum aachu achu aagiduma "
        "varuma varum varumaa poganum poganuma pogalam varanum varalam kattanum kattalam katanum vangalam vaanganum "
        "vanganum kekkanum ketkanum kelunga padikanum padikkanum padikalam padikkalam padikuren padikiren",
    "fees": "kattanam katanam kattanangal panam kaasu",
    "hostel": "viduthi vidudhi vidhuthi",
    "bus transport": "perundhu perunthu peruntu perundhugal",
    "admission": "serkai serkkai cherkai saerkai",
    "courses": "padippu padipu padippugal paadapirivu",
    "placement job": "velai velaivaippu velavaipu velaivaipu",
    "library": "noolagam nulagam noolakam",
    "principal": "mudhalvar muthalvar",
    "faculty": "aasiriyar asiriyar aasiriyargal vathiyar",
    "exam": "thervu thervugal",
    "marks": "mathipen madhippen mathippen",
    "scholarship": "uthavithogai udhavithogai uthavitogai udhavithokai",
    "address": "mugavari",
    "food mess": "saapadu sapadu saappadu sappadu unavu",
    "students": "maanavar manavar maanavargal manavargal",
    "boys": "pasanga paiyan paiyanuku paiyanukku aangal aambala",
    "girls": "ponnunga ponnu ponnuku ponnukku pengal penkal",
    "college": "kalloori kallori kaloori kaluri kallurikku",
    "application": "vinnappam vinnapam vinnappikka vinnapikka vinnappikkanum vinnapikanum",
    "facilities": "vasathi vasadhi vasathigal vasadhigal",
    "distance": "thooram dhooram dooram",
    "timing": "neram naeram",
}
# also English words, names or short forms ("Mr. Nalla", "EPO"): Tamil only beside another Tamil word
_WEAK = set("epo ena panam pathi patri nan nalla sera theva vendi panna ponnu manavar inga anal ean achu neram vela illa anga namma "
            "unga antha appa ithu athu ethu intha ellam varum".split())
# endings of Tamil verbs and nouns, trusted only for words the website never uses (names end like this too)
_ENDING_RE = re.compile(r"\w{2,}(?:unga|inga|anum|alama|laama|kuma|vanga|kanga|kku|ukku|uku|radhu|rathu|kiradhu|kirathu|"
                        r"vathu|vadhu|iyuma|iruka|irukka|iruku|irukku)$")
_LATIN_WORD_RE = re.compile(r"(?<![\w@./-])[A-Za-z]+(?![\w@/]|\.\w)")
_TAMIL_LETTER_RE = re.compile(r"[\u0B80-\u0BFF]")


def _sound(word: str) -> str:
    """The same for every common spelling of a word: "evvalavu" and "evalavu", "yenna" and "enna"."""
    w = re.sub(r"(.)\1+", r"\1", word.lower())
    w = w.replace("th", "t").replace("dh", "t").replace("zh", "l").replace("w", "v")
    w = re.sub(r"^ye", "e", w)
    return re.sub(r"(?<=.{3})h$", "", w)


_MEANING = {_sound(w): meaning for meaning, spellings in _WORDS.items() for w in spellings.split()}
_TOPICS = set(list(_WORDS)[list(_WORDS).index("fees"):])
_WEAK_SOUNDS = {_sound(w) for w in _WEAK}


def _doubtful(word: str) -> bool:
    return _sound(word) in _WEAK_SOUNDS and word.lower() != "enna"  # "enna" is only Tamil, unlike "ENA"


def tamil_words(text: str) -> list[str]:
    """The Tamil words typed in English letters; [] when the only ones could as well be English or names."""
    found = [w for w in _LATIN_WORD_RE.findall(text) if _sound(w) in _MEANING]
    strong = [w for w in found if not _doubtful(w)]
    return found if strong or len(found) >= 2 else []


def has_tamil_letters(text: str) -> bool:
    return bool(_TAMIL_LETTER_RE.search(text))


def is_tamil(text: str, unknown: list[str] | tuple[str, ...] = ()) -> bool:
    """A Tamil question, on either keypad (or both: "hostel fees எவ்வளவு?"). ``unknown``: its words the
    website never uses, where a Tamil ending is enough ("collegeukku")."""
    return bool(_TAMIL_LETTER_RE.search(text) or tamil_words(text) or any(_ENDING_RE.fullmatch(w.lower()) for w in unknown))


def to_english(text: str) -> str:
    """"viduthi kattanam evlo" -> "hostel fees how much"; other text is unchanged."""
    if not tamil_words(text):
        return text
    return re.sub(r"\s+", " ", _LATIN_WORD_RE.sub(lambda m: _MEANING.get(_sound(m.group(0)), m.group(0)), text)).strip()


def topic_only(text: str) -> str:
    """What the question is about, for suggestions while typing: "hostel la food epdi iru" -> "hostel la food".
    The last word may be half typed."""
    kept = []
    words = text.split()
    for i, word in enumerate(words):
        sound = _sound(re.sub(r"\W", "", word))
        meaning = _MEANING.get(sound)
        half = i == len(words) - 1 and i > 0 and len(sound) >= 2 and any(s.startswith(sound) for s in _MEANING)
        if meaning in _TOPICS:
            kept.append(meaning)
        elif meaning is None and not half and sound not in {"la", "ku", "ka", "oda", "um", "le", "na"}:
            kept.append(word)
    return " ".join(kept)
