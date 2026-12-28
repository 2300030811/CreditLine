from agents import author, solver
from demo import run_demo


def test_full_ten_question_worksheet_demo_and_credit_climb():
    out = run_demo()
    res = out["result"]
    assert len(res["worksheet"]) == 10
    assert len({q["story"] for q in res["worksheet"]}) == 10
    assert len({q["equation"] for q in res["worksheet"]}) == 10
    assert out["audit"]["valid"] is True

    author_id, solver1_id = out["author_id"], out["solver1_id"]
    author_climb = [h["limits_after"][author_id] for h in res["history"]]
    solver_climb = [h["limits_after"][solver1_id] for h in res["history"]]
    assert author_climb == [2, 4, 8, 10]
    assert solver_climb == [2, 4, 8, 10]

    for h in res["history"]:
        assert h["status"] == "completed"
        assert h["author_id"] != h["solver1_id"]
        assert h["solver1_discovery"]
        rej = {e["agent_id"]: e["reason"] for e in h["solver1_discovery"] if e["decision"] == "rejected"}
        assert author_id in rej and rej[author_id] == "MISSING_SKILL"


def test_llm_mode_openai_compat_parsing_and_stderr_fallback(monkeypatch, capsys):
    class _FakeResp:
        status_code = 200
        headers = {}
        def __init__(self, text):
            self._text = text
        def raise_for_status(self):
            pass
        def json(self):
            return {"choices": [{"message": {"content": self._text}}]}

    monkeypatch.setenv("CREDITLINE_LLM", "1")
    monkeypatch.setenv("LLM_API_URL", "https://mock.local/v1/chat/completions")
    monkeypatch.setenv("LLM_API_KEY", "mock-key")
    monkeypatch.setenv("LLM_MODEL", "mock-model")

    monkeypatch.setattr(
        author.httpx,
        "post",
        lambda *a, **k: _FakeResp(
            '{"template_id":"COST_PLUS_FEE","template_params":{"actor":"A buyer","unit":"pens","addon":"a box"},"a":2,"b":3,"c":11}'
        ),
    )
    got = author.make_item(0)
    assert got == {
        "template_id": "COST_PLUS_FEE",
        "template_params": {"actor": "A buyer", "unit": "pens", "addon": "a box"},
        "story": "A buyer buys 2 pens at Rs x each and adds Rs 3 for a box. Total cost is Rs 11.",
        "a": 2, "b": 3, "c": 11,
    }
    monkeypatch.setattr(solver.httpx, "post", lambda *a, **k: _FakeResp("Answer: 4"))
    assert solver.solve_story(got["story"]) == 4

    def _boom(*a, **k):
        raise RuntimeError("rate limited")
    monkeypatch.setattr(author.httpx, "post", _boom)
    monkeypatch.setattr(solver.httpx, "post", _boom)
    fb_item = author.make_item(0)
    fb_ans = solver.solve_story(fb_item["story"])
    err = capsys.readouterr().err
    assert fb_item["a"] * fb_ans + fb_item["b"] == fb_item["c"]
    assert "Author LLM fallback" in err and "Solver LLM fallback" in err
