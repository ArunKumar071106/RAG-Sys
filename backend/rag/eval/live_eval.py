"""The answer checks run the way students get answers: the real search model, Qdrant and the AI model.

`python -m rag.cli eval-live` asks every question of eval/answers_aaacet.jsonl (the held-out set, and the
Tamil, Thanglish and conversation questions of answers_aaacet_languages.jsonl; --languages: only these) through the configured answer model (Gemini by default), and writes a report of what passed, what
failed and how each answer was made (AI, quoted from the website, not found) to data/reports/.
The other evals measure the search with a stand-in model and no AI; this one measures what your
setup really answers. It waits a few seconds between questions, under Gemini's free-tier rate limit.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from rag.eval.answer_eval import AnswerCase, answer_language, passes
from rag.llm.answer import ChatTurn


@dataclass
class LiveReport:
    model: str
    results: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> int:
        """Answers with the expected fact, in the expected language."""
        return sum(r["passed"] for r in self.results)

    def language_table(self) -> list[str]:
        checked = [r for r in self.results if r["language"]]
        if not checked:
            return []
        lines = [f"**{sum(r['language_ok'] for r in checked)} of {len(checked)} answers are in the right language**.", "",
                 "| Answer in | Questions | Right fact | Right language |", "|---|---|---|---|"]
        for language in ("tamil", "thanglish", "english"):
            rows = [r for r in checked if r["language"] == language]
            if rows:
                lines.append(f"| {language.capitalize()} | {len(rows)} | {sum(r['fact'] for r in rows)} | {sum(r['language_ok'] for r in rows)} |")
        return [*lines, ""]

    def markdown(self) -> str:
        n = len(self.results)
        facts = sum(r["fact"] for r in self.results)
        modes = {m: sum(r["mode"] == m for r in self.results) for m in ("llm", "extractive", "no_answer")}
        seconds = sorted(r["seconds"] for r in self.results) or [0.0]
        lines = [
            f"# Arivazhai live answer check, {datetime.now():%d %b %Y %H:%M}",
            "",
            f"Answer model: {self.model or 'none (quotes the website)'}",
            "",
            f"**{facts} of {n} answers contain the expected fact** ({facts / n:.0%})." if n else "No questions.",
            "",
            *self.language_table(),
            f"Written by the AI: {modes['llm']} · quoted from the website (no AI, or the AI failed): {modes['extractive']}"
            f" · not found: {modes['no_answer']}",
            f"Time per answer: median {seconds[len(seconds) // 2]:.1f} s, slowest {seconds[-1]:.1f} s",
            "",
            "## All questions", "", "| | Question | Made by | Time |", "|---|---|---|---|",
            *[f"| {'PASS' if r['passed'] else 'FAIL'} | {r['question']} | {r['mode']} | {r['seconds']:.1f} s |" for r in self.results],
            "",
            "## Failed",  # last: easy to copy from the terminal
            "",
        ]
        failed = [r for r in self.results if not r["passed"]]
        for r in failed:
            wrong = [] if r["fact"] else ["no answer was found" if r["mode"] == "no_answer" else "the expected fact is missing"]
            if not r["language_ok"]:
                wrong.append(f"answered in {r['answered_in'].capitalize()}, not {r['language'].capitalize()}")
            lines += [f"### {r['question']}", *([f"Asked after: {' / '.join(r['before'])}", ""] if r["before"] else []),
                      f"Wrong: {'; '.join(wrong)}", "",
                      f"Expected: {' / '.join(r['expect'])} · made by: {r['mode']} · {r['seconds']:.1f} s",
                      "", "> " + r["answer"][:700].replace("\n", "\n> "), ""]
        if not failed:
            lines += ["None.", ""]
        return "\n".join(lines) + "\n"


async def run_live(answers, cases: list[AnswerCase], pause: float = 4.0, progress=print) -> LiveReport:
    report = LiveReport(model=getattr(answers.llm, "name", "") if answers.llm is not None else "")
    for i, case in enumerate(cases, start=1):
        history: list[ChatTurn] = []
        hints = case.hints
        for earlier in case.before:  # the chat so far, as the page sends it with the next question
            said = await answers.answer(earlier, history)
            history += [ChatTurn(role="user", content=earlier), ChatTurn(role="assistant", content=said.answer)]
            hints = hints.model_copy(update={"earlier": said.language, "requested": said.language_requested})
            if pause:
                await asyncio.sleep(pause)
        start = time.perf_counter()
        result = await answers.answer(case.question, history, hints)
        seconds = time.perf_counter() - start
        # "I couldn't find the hostel fees" has the word hostel, but not the answer
        fact, answered_in = result.mode != "no_answer" and passes(result.answer, case.expect), answer_language(result.answer)
        language_ok = not case.language or answered_in == case.language
        ok = fact and language_ok
        report.results.append({"question": case.question, "before": case.before, "expect": case.expect, "answer": result.answer,
                               "mode": result.mode, "seconds": seconds, "fact": fact, "language": case.language,
                               "answered_in": answered_in, "language_ok": language_ok, "passed": ok})
        progress(f"[{i}/{len(cases)}] {'OK  ' if ok else 'FAIL'} {result.mode:10} {seconds:5.1f} s  {case.question}")
        if pause and i < len(cases):
            await asyncio.sleep(pause)  # Gemini's free tier allows only a few requests a minute
    return report


def write_report(report: LiveReport, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"live-eval-{datetime.now():%Y%m%d-%H%M}.md"
    path.write_text(report.markdown(), encoding="utf-8")
    return path
