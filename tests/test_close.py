import json

import pytest

from hmec import agent, legacy_export, qbo
from hmec.close import close
from hmec.evals import BOOKS, run
from hmec.reconcile import reconcile
from hmec.rules import norm_vendor, run_rules
from hmec.sources import load_export
from hmec.synth import HOLD_TYPES, all_months

MONTHS = {m.case_id: m for m in all_months()}


def test_books_on_disk_match_the_generator():
    labels = json.loads((BOOKS / "labels.json").read_text())
    assert labels == {cid: m.label for cid, m in MONTHS.items()}


@pytest.mark.parametrize("case_id", sorted(MONTHS))
def test_export_round_trip(case_id):
    d = MONTHS[case_id].to_dict()
    parsed = legacy_export.parse(legacy_export.render(d))
    key = lambda t: (t["id"], t["date"], t["kind"], t["ref"], t["payee"], t["account"], t["amount"], t["memo"], t["invoice"])  # noqa: E731
    assert sorted(map(key, parsed["gl"])) == sorted(map(key, d["gl"]))
    assert parsed["opening_gl"] == pytest.approx(d["opening_gl"])


def test_export_parser_rejects_a_bad_total():
    text = legacy_export.render(MONTHS["willow-creek/2026-10"].to_dict())
    total = next(ln for ln in text.splitlines() if "Total 5010" in ln)
    with pytest.raises(legacy_export.ParseError, match="report total"):
        legacy_export.parse(text.replace(total, total.replace(".", "1.", 1)))


def test_export_parser_survives_page_breaks():
    text = legacy_export.render(MONTHS["willow-creek/2026-10"].to_dict())
    assert text.count("Continued on next page") >= 1
    assert legacy_export.parse(text)["gl"]


@pytest.mark.parametrize("case_id", sorted(MONTHS))
def test_rules_and_reconciliation_against_labels(case_id):
    m = MONTHS[case_id]
    d = load_export(BOOKS / case_id)
    rec = reconcile(d)
    assert rec["status"] == m.label["rec"]
    assert rec["unexplained_difference"] == 0
    found = {(e["type"], e["ref"]) for e in run_rules(d, rec)}
    want = {(e["type"], e["ref"]) for e in m.label["exceptions"] if e["type"] != "misposted_fund"}
    want |= {("budget_variance", ln) for ln in m.label["variance_lines"]}
    assert found == want


def test_vendor_names_normalize():
    assert norm_vendor("Greenscape Landscaping") == norm_vendor("GreenScape Landscaping LLC")
    assert norm_vendor("Handy Helpers Services") != norm_vendor("Allpro Building Maintenance")


def test_baselines_fail_the_gate():
    _, g = run("balance_only")
    assert g.decision == "no-go"
    res, g = run("rules")
    assert g.decision == "no-go"
    missed = {cr.case_id for cr in res.case_runs if "hold_items_caught" in cr.failed_checks}
    assert missed == {"harbor-point/2026-10", "stonegate/2026-11"}  # the reserve projects paid from operating


class FakeClaude:
    """Stands in for the API: returns a fixed tool reply, to test the guardrails."""

    def __init__(self, reply):
        self.reply = reply

    class _Msg:
        def __init__(self, reply):
            self.content = [type("B", (), {"type": "text", "text": json.dumps(reply)})()]
            self.stop_reason = "end_turn"
            self.usage = type("U", (), {"input_tokens": 1000, "output_tokens": 200})()
            self.model = "fake"

    @property
    def beta(self):
        outer = self

        class M:
            def create(self, **kw):
                assert "tool_choice" not in kw
                assert kw["output_config"]["format"]["schema"]["additionalProperties"] is False
                assert kw["fallbacks"] == "default"
                return FakeClaude._Msg(outer.reply)

        return type("B", (), {"messages": M()})()


def test_guardrails_drop_bad_findings_and_block_invented_numbers():
    d = load_export(BOOKS / "harbor-point/2026-10")
    roof = next(t for t in d["gl"] if "Roof" in t["memo"])
    reply = {
        "reserve_fund_findings": [
            {"txn_id": roof["id"], "component": "roof replacement", "reason": "reserve study item"},
            {"txn_id": "NOPE-1", "component": "x", "reason": "y"},
        ],
        "variance_notes": [{"line": "Repairs & Maintenance", "note": "Over because of a reserve roof deposit of $123,456.78 paid from operating."}],
        "manager_summary": "Move the roof deposit to the reserve fund.",
    }
    out = close(d, "claude", mode="live", client=FakeClaude(reply))
    assert ("misposted_fund", roof["id"]) in {(f["type"], f["ref"]) for f in out["findings"]}
    assert any("NOPE-1" in p for p in out["problems"])
    assert any("123,456.78" in p for p in out["problems"])
    assert out["decision"] == "HOLD"


def test_guardrails_require_a_note_for_every_flagged_line():
    d = load_export(BOOKS / "willow-creek/2026-09")
    out = close(d, "claude", mode="live", client=FakeClaude({"reserve_fund_findings": [], "variance_notes": [], "manager_summary": "Ready."}))
    assert "no variance note for Landscaping" in out["problems"]
    assert out["decision"] == "HOLD"


def test_claude_cannot_clear_a_rule_finding():
    d = load_export(BOOKS / "willow-creek/2026-10")
    out = close(
        d,
        "claude",
        mode="live",
        client=FakeClaude(
            {"reserve_fund_findings": [], "variance_notes": [{"line": "Pool Service", "note": "Pool Service is over because invoice was paid twice."}], "manager_summary": "Nothing to do."}
        ),
    )
    assert any(f["type"] == "duplicate_payment" for f in out["findings"])
    assert out["decision"] == "HOLD"


def test_number_check_allows_rounding():
    data = {"x": 1898.67, "pct": 56.5}
    assert agent.number_check("over by $1,899 (56.5%)", data) == []
    assert agent.number_check("over by $1,950", data)


# ---- QuickBooks Online connector, against the in-memory fake ----


def test_qbo_seed_then_pull_gives_the_same_close():
    from fake_qbo import FakeQBO

    fake = FakeQBO(throttle_first=2)
    client = qbo.Client("123", "token", base="https://fake", transport=fake, sleep=lambda s: None)
    folder = BOOKS / "willow-creek/2026-10"
    month = load_export(folder)
    made = qbo.seed(client, month, prefix="Willow")
    assert made["Purchase"] + made["Deposit"] + made["Transfer"] == len(month["gl"])
    again = qbo.seed(client, month, prefix="Willow")
    assert again["skipped"] == len(month["gl"])  # idempotent
    from_qbo = qbo.load_qbo(folder, client=client)
    assert from_qbo["opening_gl"] == pytest.approx(month["opening_gl"])
    a, b = close(month, "rules"), close(from_qbo, "rules")
    assert a["rec"] == b["rec"]
    assert [(f["type"], f["ref"], f["amount"]) for f in a["findings"]] == [(f["type"], f["ref"], f["amount"]) for f in b["findings"]]


def test_qbo_pages_through_results():
    from fake_qbo import FakeQBO

    fake = FakeQBO()
    client = qbo.Client("1", "t", base="https://fake", transport=fake)
    for i in range(qbo.PAGE + 7):
        fake.store["Vendor"].append({"Id": str(i), "DisplayName": f"V{i}"})
    assert len(client.query("Vendor")) == qbo.PAGE + 7


def test_qbo_raises_on_fault():
    from fake_qbo import FakeQBO

    fake = FakeQBO()
    client = qbo.Client("1", "t", base="https://fake", transport=fake)
    client.create("Account", {"Name": "A", "AccountType": "Bank"})
    with pytest.raises(qbo.QBOError, match="Duplicate Name"):
        client.create("Account", {"Name": "A", "AccountType": "Bank"})


def test_qbo_recording_redacts_realm(tmp_path):
    from fake_qbo import FakeQBO

    fake = FakeQBO()
    client = qbo.Client("9341455", "t", base="https://fake", transport=fake, record_to=tmp_path)
    fake.store["Account"].append({"Id": "1", "Name": "x", "domain": "QBO", "href": "https://fake/v3/company/9341455/account/1"})
    client.query("Account", label="account")
    assert "9341455" not in (tmp_path / "account-p1.json").read_text()


def test_hold_types_cover_every_planted_hold():
    for m in MONTHS.values():
        holds = [e for e in m.label["exceptions"] if e["type"] in HOLD_TYPES]
        assert (m.label["decision"] == "HOLD") == bool(holds)


def test_number_check_accepts_aging_bucket_names():
    data = {"aging": {"now": {"90+": 1426.82}}}
    assert agent.number_check("90+ day aging rose to $1,426.82.", data) == []
    assert agent.number_check("Aging rose by 120 days.", data) == ["120 is not in the data"]
