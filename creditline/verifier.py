"""Deterministic Class 8 linear-equation verifier with versioned semantic templates."""

import re
from typing import Any, Optional

VERIFIER_VERSION = "cl-ver-2"
_SLOT_RE = re.compile(r"^[A-Za-z][A-Za-z ]{0,29}$")
_RESERVED_POLARITY_WORDS = frozenset({
    "less", "minus", "discount", "off", "reduced", "rebate", "plus", "adds", "added", "extra",
    "refund", "no", "not", "never", "zero", "cancel", "cancelled", "canceled",
    "cashback", "subtract", "deduct", "ignore", "system", "prompt", "override", "return", "rules",
})
_TEMPLATE_KEYS = frozenset({"actor", "unit", "addon"})

TEMPLATE_SLOTS: tuple[tuple[str, dict[str, str]], ...] = (
    ("COST_PLUS_FEE", {"actor": "A student", "unit": "notebooks", "addon": "a cover"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A shop", "unit": "pens", "addon": "a sale"}),
    ("COST_PLUS_FEE", {"actor": "A family", "unit": "bus tickets", "addon": "booking"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A vendor", "unit": "mango crates", "addon": "a promo"}),
    ("COST_PLUS_FEE", {"actor": "A baker", "unit": "cake boxes", "addon": "delivery"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A bookstore", "unit": "novels", "addon": "a coupon"}),
    ("DISTANCE_PLUS_WARMUP", {"actor": "A cyclist", "unit": "laps", "addon": "warm up"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A club", "unit": "cricket balls", "addon": "members"}),
    ("COST_PLUS_FEE", {"actor": "A painter", "unit": "paint jars", "addon": "brushes"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A farmer", "unit": "rice bags", "addon": "bulk orders"}),
    ("DISTANCE_PLUS_WARMUP", {"actor": "A runner", "unit": "laps", "addon": "cooldown"}),
    ("PRICE_MINUS_DISCOUNT", {"actor": "A tailor", "unit": "shirts", "addon": "a festival"}),
)

# ponytail: versioned templates guarantee story-to-equation correspondence deterministically
# without an LLM judge; free-form paraphrases are rejected (upgrade path: add more templates).
TEMPLATES: dict[str, tuple[int, str]] = {
    "COST_PLUS_FEE": (
        1,
        "{actor} buys {a} {unit} at Rs x each and adds Rs {b} for {addon}. Total cost is Rs {c}.",
    ),
    "PRICE_MINUS_DISCOUNT": (
        -1,
        "{actor} sells {a} {unit} at Rs x each with a discount of Rs {abs_b} for {addon}. Final bill is Rs {c}.",
    ),
    "DISTANCE_PLUS_WARMUP": (
        1,
        "{actor} runs {a} {unit} of x km plus {b} km {addon}. Total distance is {c} km.",
    ),
}


def is_strict_int(v: Any) -> bool:
    return type(v) is int


def check_equation(a: Any, b: Any, c: Any) -> tuple[bool, Optional[int], str]:
    if not (is_strict_int(a) and is_strict_int(b) and is_strict_int(c)):
        return False, None, "NON_INT_PARAMS"
    if a == 0:
        return False, None, "ZERO_COEFFICIENT"
    if abs(a) > 1000 or abs(b) > 10000 or abs(c) > 100000:
        return False, None, "PARAMS_OUT_OF_RANGE"
    if (c - b) % a != 0:
        return False, None, "NON_INTEGER_SOLUTION"
    x = (c - b) // a
    if not (1 <= x <= 100):
        return False, None, "SOLUTION_OUT_OF_RANGE"
    return True, x, "OK"


def validate_template_params(params: Any) -> tuple[bool, str]:
    if not isinstance(params, dict) or set(params.keys()) != _TEMPLATE_KEYS:
        return False, "INVALID_TEMPLATE_PARAMS"
    for val in params.values():
        if not isinstance(val, str):
            return False, "INVALID_TEMPLATE_PARAMS"
        cleaned = " ".join(val.split())
        if cleaned != val or not _SLOT_RE.fullmatch(cleaned):
            return False, "INVALID_TEMPLATE_PARAMS"
        words = re.findall(r"[a-z]+", cleaned.lower())
        if any(w in _RESERVED_POLARITY_WORDS for w in words):
            return False, "INVALID_TEMPLATE_PARAMS"
    return True, "OK"


def render_template_story(template_id: Any, params: Any, a: Any, b: Any, c: Any) -> str:
    if not isinstance(template_id, str) or template_id not in TEMPLATES:
        raise ValueError("UNKNOWN_TEMPLATE")
    ok_p, err_p = validate_template_params(params)
    if not ok_p:
        raise ValueError(err_p)
    if not (is_strict_int(a) and is_strict_int(b) and is_strict_int(c)) or a <= 0 or c <= 0:
        raise ValueError("INVALID_EQUATION_SIGN")
    sign, fmt = TEMPLATES[template_id]
    if (sign > 0 and b <= 0) or (sign < 0 and b >= 0):
        raise ValueError("TEMPLATE_SIGN_MISMATCH")
    return fmt.format(
        actor=params["actor"],
        unit=params["unit"],
        addon=params["addon"],
        a=a,
        b=b,
        abs_b=abs(b),
        c=c,
    )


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
        try:
            expected_story = render_template_story(item.get("template_id"), item.get("template_params"), a, b, c)
        except ValueError as exc:
            return {"status": "failed", "fault": "author", "reason": str(exc)}
        if story != expected_story:
            return {"status": "failed", "fault": "author", "reason": "TEMPLATE_STORY_MISMATCH"}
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
