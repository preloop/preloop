"""Render question prompts and translate human chat replies to approval decisions."""

from typing import Any

from fastapi import HTTPException


def question_lines(question: dict[str, Any]) -> tuple[list[str], bool]:
    """Build a bounded prompt that fits in each provider's private message."""
    lines = [str(question.get("question") or "An agent has a question.")[:500]]
    options = question.get("question_options") or []
    if question.get("question_schema"):
        return [*lines, "Open in Preloop to answer this question."], False
    choices = [f"{index}. {option}" for index, option in enumerate(options, start=1)]
    if choices and sum(len(choice) + 1 for choice in choices) <= 1200:
        lines.extend(choices)
        lines.append("Enter an option number.")
    elif choices:
        lines.append("Open in Preloop to see all choices, then enter an option number.")
    if question.get("allow_free_text"):
        lines.append(
            "You can enter your own answer" + (" instead." if options else ".")
        )
    if not options and not question.get("allow_free_text"):
        lines.append("Open in Preloop to review this question.")
        return lines, False
    return lines, True


def question_decision(question: dict[str, Any], reply: str) -> dict[str, Any]:
    """Accept an offered option or the free-text reply allowed by the request."""
    if not question.get("is_question") or question.get("question_schema"):
        raise HTTPException(422, "Open this request in Preloop to respond")
    answer = reply.strip()
    if not answer or len(answer) > 1000:
        raise HTTPException(422, "Enter an answer of up to 1000 characters")
    options = question.get("question_options") or []
    if options and answer.isascii() and answer.isdecimal():
        index = int(answer)
        if 1 <= index <= len(options):
            return {"approved": True, "selected_option": options[index - 1]}
    if answer in options:
        return {"approved": True, "selected_option": answer}
    if question.get("allow_free_text"):
        return {"approved": True, "answer_text": answer}
    raise HTTPException(422, "Enter one of the option numbers shown in the prompt")
