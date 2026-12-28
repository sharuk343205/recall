"""
Checks a generated question must pass before it enters the review schedule.

`find_problems` lists everything worth fixing (the AI reviewer sees the list).
`is_usable` is the hard gate applied after that review.
"""
import re

from core.text_chunks import normalise

BLANK = re.compile(r"_{3,}")
_YES_NO = re.compile(
    r"^(is|are|was|were|do|does|did|can|could|has|have|had|will|would|should)\b", re.I,
)


def _leaks_answer(question: str, answer: str) -> bool:
    a = normalise(answer)
    if len(a) < 3:
        return False
    return f" {a} " in f" {normalise(BLANK.sub(' ', question))} "


def find_problems(question: str, answer: str, question_type: str) -> list[str]:
    problems = []
    if question_type == "cloze" and not BLANK.search(question):
        problems.append("cloze question has no _____ blank")
    if _leaks_answer(question, answer):
        problems.append("the question contains its own answer")
    if answer.count(",") + answer.count("\n") + answer.count(";") >= 4:
        problems.append("the answer is a long list")
    if len(answer) > 400:
        problems.append("the answer is too long to recall")
    if question_type != "cloze" and _YES_NO.match(question.strip()):
        problems.append("yes/no question")
    return problems


def is_usable(question: str, answer: str, question_type: str) -> bool:
    if not question.strip() or not answer.strip():
        return False
    if question_type == "cloze" and not BLANK.search(question):
        return False
    return not _leaks_answer(question, answer)


def hint_is_safe(hint: str | None, answer: str) -> bool:
    """A hint that contains the answer makes the review worthless."""
    return bool(hint and hint.strip()) and not _leaks_answer(hint, answer)
