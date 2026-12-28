"""Class 8 linear-equation word-problem author (template default + optional LLM)."""

import json
import os
import sys
import time
from typing import Any

import httpx

from creditline.verifier import TEMPLATE_SLOTS, TEMPLATES, render_template_story


def _llm_item(idx: int) -> dict[str, Any]:
    url, key, model = os.environ.get("LLM_API_URL"), os.environ.get("LLM_API_KEY"), os.environ.get("LLM_MODEL", "")
    if not (url and key):
        raise RuntimeError("LLM env vars missing")
    prompt = (
        f"Create unique Class 8 linear equation item #{idx} for a*x + b = c with integer x in 1..100, a>0, c>0. "
        "Pick template_id from COST_PLUS_FEE (b>0), PRICE_MINUS_DISCOUNT (b<0), or DISTANCE_PLUS_WARMUP (b>0). "
        "Slots actor/unit/addon must be short letters/spaces only (no digits or math words like plus/minus/less/off/discount). "
        'Return ONLY JSON: {"template_id": str, "template_params": {"actor": str, "unit": str, "addon": str}, "a": int, "b": int, "c": int}.'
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
    raw = json.loads(text[text.index("{"):text.rindex("}") + 1])
    story = render_template_story(raw.get("template_id"), raw.get("template_params"), raw.get("a"), raw.get("b"), raw.get("c"))
    return {
        "template_id": raw["template_id"],
        "template_params": raw["template_params"],
        "story": story,
        "a": raw["a"],
        "b": raw["b"],
        "c": raw["c"],
    }


def make_item(idx: int) -> dict[str, Any]:
    if os.environ.get("CREDITLINE_LLM") == "1":
        try:
            return _llm_item(idx)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            detail = f"{type(exc).__name__} status={status}" if status is not None else type(exc).__name__
            print(f"[CreditLine] Author LLM fallback ({detail})", file=sys.stderr, flush=True)
    template_id, params = TEMPLATE_SLOTS[idx % len(TEMPLATE_SLOTS)]
    sign = TEMPLATES[template_id][0]
    a = 2 + (idx % 5)
    x = 4 + (idx * 3) % 25
    mag = 3 + (idx * 2) % 11
    b = mag if sign > 0 else -mag
    c = a * x + b
    story = render_template_story(template_id, params, a, b, c)
    return {
        "template_id": template_id,
        "template_params": dict(params),
        "story": story,
        "a": a,
        "b": b,
        "c": c,
    }


class AuthorAgent:
    def __init__(self) -> None:
        self._cursor = 0

    def generate(self, count: int) -> list[dict[str, Any]]:
        items = [make_item(self._cursor + i) for i in range(count)]
        self._cursor += count
        return items
