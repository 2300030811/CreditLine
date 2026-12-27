from attacks.run_all import run_all


def test_all_four_attack_suites_and_honest_failures():
    results = run_all()
    imp = results["1. IMPERSONATION ATTACKS"]
    assert imp[0]["response"].startswith("401 INVALID_SIGNATURE") and imp[0]["attacker"] == "6->0"
    assert imp[0]["victim"] == "8->8"
    assert imp[3]["response"].startswith("401 REPLAY_DETECTED") and imp[3]["victim"] == "8->8"
    assert "distinct id" in imp[5]["response"]

    fake = results["2. FAKE REVIEWS & SYBIL RINGS"]
    assert fake[0]["response"].startswith("404 JOB_NOT_FOUND")
    assert fake[1]["response"].startswith("409 REVIEW_RECEIPT_USED")
    assert fake[2]["response"].startswith("403 SELF_HIRE_FORBIDDEN")
    assert "blast_radius=0" in fake[3]["response"] and "blast_radius=0" in fake[5]["response"]
    assert "blast_radius=4" in fake[6]["response"]

    bad = results["3. BAD WORK & LONG CON + FAILOVER"]
    assert "fault=solver1" in bad[0]["response"]
    assert "fault=author" in bad[1]["response"]
    assert "fault=author" in bad[2]["response"]
    assert "JOB_DEADLINE_EXCEEDED" in bad[3]["response"]
    assert bad[4]["attacker"].startswith("8->0") and bad[4]["sponsor"] == "30->26"

    gt = results["4. HONEST LIMITS (WHAT GETS THROUGH)"]
    assert gt[0]["response"].startswith("200 accepted")
    assert gt[1]["response"].startswith("completed")
    assert gt[2]["response"].startswith("completed")
    assert "verify_chain=(True, None)" in gt[3]["response"]
