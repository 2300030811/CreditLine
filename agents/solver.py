"""Blind Class 8 word-problem solver (receives ONLY story text, never a/b/c/x)."""

import os
import re
import sys
import time

import httpx

_SUB_WORDS = ("discount", "less", "minus", "off", "reduced", "rebate")


def _rule_solve(story: str) -> int:
    nums = [int(m) for m in re.findall(r"\d+", story)]
    if len(nums) < 3 or nums[0] == 0:
        return 0
    a, b_mag, c = nums[0], nums[1], nums[2]
    low = story.lower()
    if any(w in low for w in _SUB_WORDS):
        return (c + b_mag) // a
    return (c - b_mag) // a


def _llm_solve(story: str) -> int:
    url, key, model = os.environ.get("LLM_API_URL"), os.environ.get("LLM_API_KEY"), os.environ.get("LLM_MODEL", "")
    if not (url and key):
        raise RuntimeError("LLM env vars missing")
    prompt = f"Solve for integer x. Return ONLY the integer.\nProblem: {story}"
    for attempt in range(3):
        r = httpx.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=20,
                       json={"model": model, "messages": [{"role": "user", "content": prompt}]})
        if r.status_code == 429 and attempt < 2:
            time.sleep(min(8.0, float(r.headers.get("retry-after", 2 * (attempt + 1)))))
            continue
        break
    r.raise_for_status()
    text = r.json()["choices"][0]["message"]["content"]
    m = re.search(r"-?\d+", text)
    if not m:
        raise ValueError("No integer in LLM response")
    return int(m.group(0))


def solve_story(story: str) -> int:
    if os.environ.get("CREDITLINE_LLM") == "1":
        try:
            return _llm_solve(story)
        except Exception as exc:
            print(f"[CreditLine] Solver LLM fallback ({type(exc).__name__}: {exc})", file=sys.stderr, flush=True)
    return _rule_solve(story)


def solve_stories(stories: list[str]) -> list[int]:
    return [solve_story(s) for s in stories]
