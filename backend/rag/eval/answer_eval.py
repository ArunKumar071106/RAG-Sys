"""Answer-quality evaluation: does the answer to each question contain the fact a student needs?

Retrieval metrics (Recall@K, MRR) only check that the right page is found; an answer can still quote
the wrong section of it. Each line of the question file is {"question": ..., "expect": [...]}: the
answer passes when it contains one of the expected strings (case-insensitive).

Optional, for the live check with the AI model (live_eval.py): "language" the answer must be written in,
"before" the questions asked earlier in the same chat, "hints" what the chat page sends with the question.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from rag.llm.language import LanguageHints, has_tamil_letters
from rag.retrieval.tanglish import tamil_words


@dataclass
class AnswerCase:
    question: str
    expect: list[str]
    language: str = ""  # english, tamil or thanglish; "" is not checked
    before: list[str] = field(default_factory=list)
    hints: LanguageHints = field(default_factory=LanguageHints)


@dataclass
class AnswerReport:
    results: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        passed = sum(r["passed"] for r in self.results)
        return {
            "questions": len(self.results),
            "passed": passed,
            "accuracy": round(passed / len(self.results), 3) if self.results else 0.0,
            "failed": [{"question": r["question"], "expect": r["expect"], "answer": r["answer"][:240]}
                       for r in self.results if not r["passed"]],
        }


def load_cases(path: Path) -> list[AnswerCase]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("//"):
            row = json.loads(line)
            cases.append(AnswerCase(row["question"], list(row["expect"]), row.get("language", ""), list(row.get("before", [])),
                                    LanguageHints(**row.get("hints", {}))))
    return cases


def _plain(text: str) -> str:
    """Without the differences that are only style: ‘A’ and "A", state-level and state level, 45,000 and 45000."""
    text = re.sub(r"[‘’“”\"'`*]", "", text.lower())
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    return re.sub(r"[\s\u2010-\u2013-]+", " ", text)


def passes(answer: str, expect: list[str]) -> bool:
    text = _plain(answer)
    return any(_plain(e) in text for e in expect)


def answer_language(answer: str) -> str:
    """The language an answer is written in. Names, course titles and links stay English in every language, so
    a Tamil answer needs only a quarter of its letters in Tamil, and a Thanglish one a few Tamil words."""
    text = re.sub(r"\[[SI]\d+\]|\]\([^)]*\)|https?://\S+|\S+@\S+", " ", answer)
    letters = [ch for ch in text if ch.isalpha()]
    if sum(has_tamil_letters(ch) for ch in letters) >= max(1, 0.25 * len(letters)):
        return "tamil"
    needed = 1 if len(text.split()) <= 15 else 2
    return "thanglish" if len(tamil_words(text)) >= needed else "english"


async def _run(answers, cases: list[AnswerCase]) -> AnswerReport:
    report = AnswerReport()
    for case in cases:
        result = await answers.answer(case.question)
        report.results.append({"question": case.question, "expect": case.expect, "answer": result.answer,
                               "passed": passes(result.answer, case.expect)})
    return report


def evaluate_answers(answers, cases: list[AnswerCase]) -> AnswerReport:
    return asyncio.run(_run(answers, cases))
