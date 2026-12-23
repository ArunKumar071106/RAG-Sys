"""Is this a person's name, and a real mobile number? The checks behind the chat's sign-in form.

They stop what people type to get past a form ("asdfgh", "test", 9999999999). They cannot prove that a
number belongs to the visitor: that needs a code sent by SMS. When in doubt a name is accepted, because
turning away a real parent is worse than letting a made-up name through.
"""

from __future__ import annotations

import re
import unicodedata


class InvalidUser(ValueError):
    """field: which box is wrong ("name" or "phone"); reason: the key of its message in the page's language."""

    def __init__(self, message: str, field: str, reason: str):
        super().__init__(message)
        self.field, self.reason = field, reason


# ------------------------------------------------------------------ names
_KEY_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_KEY_LINES = [*_KEY_ROWS, *(row[::-1] for row in _KEY_ROWS), "abcdefghijklmnopqrstuvwxyz"]  # not backwards: Ponmani
_KEY_RUNS = {line[i:i + 4] for line in _KEY_LINES for i in range(len(line) - 3)}
_KEY_WORDS = {"asd", "qwe", "zxc", "abc", "xyz", "jkl", "dsa", "ewq", "cba"}
# letter pairs no name has, in any spelling (not "qb", "qd", "kq": Iqbal, Taqdeer, Ashfaq Khan written together)
_ODD_PAIRS = re.compile(r"q[fgjpqvwxz]|[jvwxz]q|j[xz]|x[jkvz]|v[xj]|w[xq]|z[xj]|f[qxz]|g[xq]|h[xq]")
_DIGRAPHS = re.compile(r"sch|sh|st|ch|th|dh|ph|bh|kh|gh|jh|zh|ck")
# Words typed instead of a name. Not here: words that are also names (Joy, Hope, Angel, Baby, King, Prince, Star, Sunny).
_NOT_NAMES = set("""
test tests testing tester demo sample example dummy fake temp random unknown anonymous nobody noname nothing none null
undefined user username admin administrator guest visitor name names firstname lastname fullname myname
hello hai hey hii hiii helo hellow bye thanks thank welcome good morning evening night please sorry okay yes yeah nope
student students parent parents father mother brother sister boy girl teacher principal professor staff friend
college school university admission admissions course courses fees hostel engineering department campus exam scholarship
cse ece eee mech civil btech
what when where which who why how this that these those the and for with from about want need know tell give show
your you are not can't dont don't
phone mobile number email address password login signin computer laptop keyboard website google whatsapp facebook instagram youtube
apple banana orange mango table chair pencil paper book books water food car bike bus train cat dog cow lion
red blue yellow one two three four five
idiot stupid fool loose waste useless bad time pass timepass
""".split())
_NOT_ALONE = {"nil", "na", "mr", "mrs", "ms", "sir", "madam"}  # "Mr. Arun" is fine
_NOT_NAMES_TAMIL = {"பெயர்", "மாணவர்", "மாணவி", "வணக்கம்", "சோதனை", "கல்லூரி", "சேர்க்கை"}


def _is_random(word: str) -> bool:
    """Letters hit at random on the keyboard: "asdfgh", "hjkjhk", "aaaa", "hahaha"."""
    low = "".join(ch for ch in unicodedata.normalize("NFKD", word.lower()) if not unicodedata.combining(ch))
    if re.search(r"(.)\1{3}", low) or re.fullmatch(r"(.)\1{2}.?", low) or re.fullmatch(r"(..+?)\1{2,}", low):
        return True
    if not re.fullmatch(r"[a-z]+", low):
        return False  # another script: only repetition can be judged
    if low in _KEY_WORDS or _ODD_PAIRS.search(low) or any(low[i:i + 4] in _KEY_RUNS for i in range(len(low) - 3)):
        return True
    if len(low) >= 6 and len(set(low)) <= 2:
        return True
    if len(low) >= 4 and not re.search(r"[aeiouy]", low):
        return True
    return bool(re.search(r"[^aeiouy]{5}", _DIGRAPHS.sub("c", low)) or re.search(r"[aeiou]{5}", low))


def clean_name(name: str) -> str:
    """The name, tidied; InvalidUser when it is not one. Any script (Tamil included), initials allowed."""
    name = re.sub(r"\s+", " ", unicodedata.normalize("NFC", name or "")).strip()
    # letters of any script, with their vowel signs, and spaces, dots, apostrophes or hyphens
    letters = sum(unicodedata.category(ch).startswith("L") for ch in name)
    allowed = all(unicodedata.category(ch)[0] in "LM" or ch in " .'’-" for ch in name)
    if not 2 <= len(name) <= 60 or letters < 2 or not allowed or not unicodedata.category(name[0]).startswith("L"):
        raise InvalidUser("Please enter your name (letters only).", "name", "letters")
    words = [w for w in re.split(r"[ .-]+", name) if w]
    # initials ("S", "KR") go with a name: one word must be more than initials
    named = any(len(w) >= 2 and (not w.isascii() or re.search(r"[aeiouyAEIOUY]", w)) for w in words)
    typed = {w.lower().replace("’", "'") for w in words}
    if not named or typed <= _NOT_ALONE or typed & _NOT_NAMES or typed & _NOT_NAMES_TAMIL or any(_is_random(w) for w in words):
        raise InvalidUser("Please enter your real name, for example: Priya S or Arun Kumar.", "name", "random")
    return name


# ------------------------------------------------------------------ mobile numbers
# country code -> the mobile numbers there, without the code. The page's list (index.html, #login-country) is the same.
MOBILE_NUMBERS = {
    "91": r"[6-9][0-9]{9}",                       # India
    "971": r"5[0-9]{8}",                          # United Arab Emirates
    "966": r"5[0-9]{8}",                          # Saudi Arabia
    "974": r"[3567][0-9]{7}",                     # Qatar
    "965": r"[4569][0-9]{7}",                     # Kuwait
    "968": r"[79][0-9]{7}",                       # Oman
    "973": r"[36][0-9]{7}",                       # Bahrain
    "65": r"[89][0-9]{7}",                        # Singapore
    "60": r"1[0-9]{8,9}",                         # Malaysia
    "94": r"7[0-9]{8}",                           # Sri Lanka
    "1": r"[2-9][0-9]{2}[2-9][0-9]{6}",           # United States, Canada
    "44": r"7[0-9]{9}",                           # United Kingdom
    "61": r"4[0-9]{8}",                           # Australia
}


def _made_up(digits: str) -> bool:
    """9999999999, 9876543210, 9123456789, 9898989898: typed to fill the box."""
    if re.search(r"(.)\1{6}", digits) or re.fullmatch(r"(..)\1+", digits):
        return True
    steps = "".join({1: "u", 9: "d"}.get((int(b) - int(a)) % 10, ".") for a, b in zip(digits, digits[1:]))
    return "u" * 6 in steps or "d" * 6 in steps  # seven digits in counting order


def clean_phone(phone: str) -> str:
    """The number with its country code ("+91 9876512340"). Without a code it is an Indian number;
    spaces, dashes, a leading 0 and 91 are allowed."""
    typed = re.sub(r"[\s().-]", "", phone or "")
    typed = re.sub(r"^00", "+", typed)
    code, digits = "91", typed
    if typed.startswith("+"):
        code = next((c for c in MOBILE_NUMBERS if typed[1:].startswith(c)), "")
        digits = typed[1 + len(code):]
    elif len(typed) == 12 and typed.startswith("91"):
        digits = typed[2:]
    if len(digits) > 1 and digits.startswith("0"):
        digits = digits[1:]
    if not code or not re.fullmatch(MOBILE_NUMBERS[code], digits):
        if code == "91":
            raise InvalidUser("Please enter a valid 10-digit mobile number.", "phone", "number")
        raise InvalidUser("Please enter a valid mobile number for the country you chose.", "phone", "country")
    if _made_up(digits):
        raise InvalidUser("This does not look like a real mobile number. Please enter your own number.", "phone", "random")
    return f"+{code} {digits}"
