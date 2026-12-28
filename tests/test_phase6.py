from attacks.run_all import run_all


def test_all_four_attack_suites_and_honest_failures():
    results = run_all()
    imp = results["1. IMPERSONATION ATTACKS"]
    assert imp[0]["response"].startswith("401 INVALID_SIGNATURE") and imp[0]["attacker"] == "6->0"
    assert imp[0]["victim"] == "8->8"
    assert imp[3]["response"].startswith("401 REPLAY_DETECTED") and imp[3]["victim"] == "8->8"
    assert "distinct id" in imp[5]["response"]

    fake = results["2. FAKE REVIEWS & SYBIL RINGS"]
    assert fake[0]["response"] == "0/10 accepted (404)"
    assert fake[1]["response"] == "0/10 accepted (403)"
    assert fake[2]["response"] == "0/10 jobs created (403)"
    assert fake[3]["response"] == "5.0/5.0 from 20 fake reviews"
    assert all(r["attacker"] == "1->1" for r in fake[:4])
    assert fake[4]["response"] == "0/2 jobs created (403)" and fake[4]["victim"] == "active"
    assert fake[5]["response"] == "0/5 jobs created (403)"
    assert fake[6]["response"].startswith("409 REVIEW_RECEIPT_USED")
    assert fake[7]["response"].startswith("403 SELF_HIRE_FORBIDDEN")
    assert fake[8]["response"] == "blast_radius=0" and fake[9]["response"] == "blast_radius=4"

    bad = results["3. BAD WORK & LONG CON + FAILOVER"]
    assert "fault=solver1" in bad[0]["response"]
    assert "fault=author" in bad[1]["response"]
    assert "fault=author" in bad[2]["response"]
    assert "JOB_DEADLINE_EXCEEDED" in bad[3]["response"]
    assert bad[4]["attacker"].startswith("8->0") and bad[4]["sponsor"] == "30->26"

    gt = results["4. HONEST LIMITS (WHAT GETS THROUGH)"]
    assert gt[0]["response"].startswith("200 accepted")
    assert gt[1]["response"].startswith("failed TEMPLATE_STORY_MISMATCH")
    assert gt[2]["response"].startswith("completed")
    assert gt[3]["response"].startswith("completed")
    assert "verify_chain=(True, None)" in gt[4]["response"]
