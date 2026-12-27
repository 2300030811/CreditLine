"""Deterministic Class 8 linear-equation verifier (zero eval/sympy/LLM)."""

import re
from typing import Any, Optional


def is_strict_int(v: Any) -> bool:
    return type(v) is int


def check_equation(a: Any, b: Any, c: Any) -> tuple[bool, Optional[int], str]:
    if not (is_strict_int(a) and is_strict_int(b) and is_strict_int(c)):
        return False, None, "NON_INT_PARAMS"
    if a == 0:
        return False, None, "ZERO_COEFFICIENT"
    if (c - b) % a != 0:
        return False, None, "NON_INTEGER_SOLUTION"
    x = (c - b) // a
    if not (1 <= x <= 100):
        return False, None, "SOLUTION_OUT_OF_RANGE"
    return True, x, "OK"


def extract_integers(story: str) -> list[int]:
    return [int(m) for m in re.findall(r"-?\d+", story)]


def normalize_story(story: str) -> str:
    return " ".join(story.lower().split())


def verify_item(
    item: Any,
    solver1_answer: Any,
    seen_equations: set[tuple[int, int, int]],
    seen_stories: set[str],
    solver2_answer: Any = None,
) -> dict[str, Any]:
    try:
        if not isinstance(item, dict):
            return {"status": "failed", "fault": "author", "reason": "ITEM_NOT_DICT"}
        story = item.get("story")
        if not isinstance(story, str) or not story.strip():
            return {"status": "failed", "fault": "author", "reason": "EMPTY_STORY"}
        a, b, c = item.get("a"), item.get("b"), item.get("c")
        ok, x, err = check_equation(a, b, c)
        if not ok:
            return {"status": "failed", "fault": "author", "reason": err}
        story_nums = {abs(n) for n in extract_integers(story)}
        if not {abs(a), abs(b), abs(c)}.issubset(story_nums):
            return {"status": "failed", "fault": "author", "reason": "NUMBERS_MISSING_FROM_STORY"}
        norm = normalize_story(story)
        if (a, b, c) in seen_equations:
            return {"status": "failed", "fault": "author", "reason": "DUPLICATE_EQUATION"}
        if norm in seen_stories:
            return {"status": "failed", "fault": "author", "reason": "DUPLICATE_STORY"}
        if not is_strict_int(solver1_answer):
            return {"status": "failed", "fault": "solver1", "reason": "NON_INT_ANSWER"}
        if a * solver1_answer + b == c:
            return {"status": "passed", "fault": None, "reason": "OK", "solution": x}
        if solver2_answer is None or not is_strict_int(solver2_answer):
            return {"status": "human_review", "fault": None, "reason": "MISMATCH_NEEDS_TIEBREAKER"}
        if a * solver2_answer + b == c:
            return {"status": "failed", "fault": "solver1", "reason": "SOLVER2_MATCHED_EQUATION"}
        if solver2_answer == solver1_answer:
            return {"status": "failed", "fault": "author", "reason": "BOTH_SOLVERS_AGREED_DIFFERENT"}
        return {"status": "human_review", "fault": None, "reason": "THREE_WAY_SPLIT"}
    except Exception as exc:
        return {"status": "failed", "fault": "error", "reason": f"VERIFIER_EXCEPTION:{type(exc).__name__}"}
