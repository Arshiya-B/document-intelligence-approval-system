from docintel.audit.summary import plain, reviewer_summary


def test_plain_messages():
    assert plain("Invoice date is invalid: date '32/13/2026' is not a real calendar date: neither 32 nor 13 can be "
                 "a month (months are 1-12); day 32 does not exist (days are 1-31)") == \
        "Neither 32 nor 13 can be a month; no month has 32 days."
    assert "cut off" in plain("x: '9F8G---' ends in '---'; it looks truncated or incomplete")


def test_summary_groups_and_verdicts(processed):
    pipe, results = processed
    by_scn = {}
    for gt, r in results:
        by_scn.setdefault(gt["scenario"], r)
    s = reviewer_summary(by_scn["bank_changed"])
    assert s["verdict"][0] == "stop" and "Bank account" in s["groups"]["stop"][0].title
    s = reviewer_summary(by_scn["price_mismatch"])
    assert s["verdict"][0] == "hold" and "po" in s["groups"]
    clean = next(r for gt, r in results if r.decision.outcome.value == "AUTO_APPROVE")
    assert reviewer_summary(clean)["verdict"][0] == "ok"
    hv = next(r for gt, r in results if gt["scenario"] == "high_value")
    assert "above the auto-approve limit" in reviewer_summary(hv)["verdict"][1]
