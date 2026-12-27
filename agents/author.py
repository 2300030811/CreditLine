"""Class 8 linear-equation word-problem author (template default + optional LLM)."""

import json
import os
import sys
import time
from typing import Any

import httpx

_TEMPLATES = [
    ("pos", "A student buys {a} notebooks at Rs x each and pays Rs {b} extra for a cover. Total bill is Rs {c}."),
    ("neg", "A shop sells {a} pens at Rs x each with a discount of Rs {d}. Final bill is Rs {c}."),
    ("pos", "A family books {a} bus tickets at Rs x each and pays Rs {b} extra as a booking fee. Total cost is Rs {c}."),
    ("neg", "A vendor sells {a} mango crates at Rs x each with Rs {d} off in a sale. Final amount is Rs {c}."),
    ("pos", "A baker packs {a} cake boxes at Rs x each and adds Rs {b} for delivery. Total price is Rs {c}."),
    ("neg", "A bookstore prices {a} novels at Rs x each and gives Rs {d} less on a coupon. Net price is Rs {c}."),
    ("pos", "A cyclist rides {a} laps of x km plus {b} km warm-up. Total distance is {c} km."),
    ("neg", "A club orders {a} cricket balls at Rs x each with a rebate of Rs {d} off. Amount paid is Rs {c}."),
    ("pos", "A painter buys {a} paint jars at Rs x each and adds Rs {b} for brushes. Total spent is Rs {c}."),
    ("neg", "A farmer sells {a} rice bags at Rs x each minus Rs {d} for transport. Net income is Rs {c}."),
    ("pos", "A runner saves Rs x for {a} weeks plus Rs {b} gift money. Total savings is Rs {c}."),
    ("neg", "A tailor charges Rs x for {a} shirts with Rs {d} discount off the bill. Final bill is Rs {c}."),
]


def _llm_item(idx: int) -> dict[str, Any]:
    url, key, model = os.environ.get("LLM_API_URL"), os.environ.get("LLM_API_KEY"), os.environ.get("LLM_MODEL", "")
    if not (url and key):
        raise RuntimeError("LLM env vars missing")
    prompt = (
        f"Create unique Class 8 linear equation word problem #{idx} for a*x + b = c with integer x in 1..100. "
        "Include |a|, |b|, |c| as numerals in story. Return ONLY JSON: {\"story\": str, \"a\": int, \"b\": int, \"c\": int}."
    )
    for attempt in range(3):
        r = httpx.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=20,
                       json={"model": model, "messages": [{"role": "user", "content": prompt}]})
        if r.status_code == 429 and attempt < 2:
            time.sleep(min(8.0, float(r.headers.get("retry-after", 2 * (attempt + 1)))))
            continue
        break
    r.raise_for_status()
    text = r.json()["choices"][0]["message"]["content"]
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


def make_item(idx: int) -> dict[str, Any]:
    if os.environ.get("CREDITLINE_LLM") == "1":
        try:
            return _llm_item(idx)
        except Exception as exc:
            print(f"[CreditLine] Author LLM fallback ({type(exc).__name__}: {exc})", file=sys.stderr, flush=True)
    kind, tpl = _TEMPLATES[idx % len(_TEMPLATES)]
    a = 2 + (idx % 5)
    x = 4 + (idx * 3) % 25
    mag = 3 + (idx * 2) % 11
    if kind == "pos":
        b = mag
        c = a * x + b
        return {"story": tpl.format(a=a, b=b, c=c), "a": a, "b": b, "c": c}
    b = -mag
    c = a * x + b
    return {"story": tpl.format(a=a, d=mag, c=c), "a": a, "b": b, "c": c}


class AuthorAgent:
    def __init__(self) -> None:
        self._cursor = 0

    def generate(self, count: int) -> list[dict[str, Any]]:
        items = [make_item(self._cursor + i) for i in range(count)]
        self._cursor += count
        return items
