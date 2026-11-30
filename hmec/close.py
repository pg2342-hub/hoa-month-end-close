"""One month-end close: parse, reconcile, rule checks, Claude review, decision, packet data.

Three setups share the same inputs so the eval can compare them:
- balance_only: the books close when the GL cash balance equals the bank balance.
- rules: reconciliation and rule checks, with template variance notes.
- claude: rules plus the Claude review (agent.py), with its guardrails.
"""

from __future__ import annotations

from typing import Any

from . import agent
from .reconcile import reconcile
from .rules import HOLD, budget_vs_actual, run_rules

SETUPS = ("balance_only", "rules", "claude")


def template_note(row: dict[str, Any]) -> str:
    return f"{row['line']} came in at {row['actual']:,.2f} against a budget of {row['budget']:,.2f}, over by {row['over']:,.2f} ({row['over_pct']}%)."


def close(month: dict[str, Any], setup: str = "claude", mode: str = "replay", run: int = 1, client: Any = None) -> dict[str, Any]:
    if setup not in SETUPS:
        raise ValueError(f"setup must be one of {SETUPS}")
    if setup == "balance_only":
        gl_end = round(month["opening_gl"] + sum(t["amount"] for t in month["gl"]), 2)
        bank_end = round(month["opening_bank"] + sum(b["amount"] for b in month["bank"]), 2)
        diff = round(bank_end - gl_end, 2)
        ties = abs(diff) < 0.01
        return {
            "setup": setup,
            "rec": {"status": "ties" if ties else "breaks", "gl_end": gl_end, "bank_end": bank_end, "unexplained_difference": diff},
            "findings": [] if ties else [{"type": "balance_mismatch", "severity": HOLD, "ref": "cash", "amount": diff, "detail": f"GL cash {gl_end:,.2f} vs bank {bank_end:,.2f}"}],
            "variance_notes": {},
            "summary": "",
            "problems": [],
            "decision": "READY" if ties else "HOLD",
            "cost_usd": 0.0,
        }

    rec = reconcile(month)
    findings = run_rules(month, rec)
    bva = budget_vs_actual(month)
    notes = {r["line"]: template_note(r) for r in bva if r["flag"]}
    summary, problems, cost, model_meta = "", [], 0.0, {}
    if setup == "claude":
        data = agent.review_input(month, rec, findings, bva)
        reply = agent.call(data, mode=mode, run=run, client=client)
        g = agent.apply_guardrails(reply["reply"], data, month)
        findings = findings + g["findings"]
        notes, summary, problems = g["variance_notes"], g["summary"], g["problems"]
        cost = reply["cost_usd"]
        model_meta = {k: reply[k] for k in ("model", "input_tokens", "output_tokens", "latency_s")}
    hold = any(f["severity"] == HOLD for f in findings) or rec["status"] == "breaks" or bool(problems)
    return {
        "setup": setup,
        "rec": rec,
        "budget_vs_actual": [{k: r[k] for k in ("line", "budget", "actual", "over", "over_pct", "flag")} for r in bva],
        "findings": findings,
        "variance_notes": notes,
        "summary": summary,
        "problems": problems,
        "decision": "HOLD" if hold else "READY",
        "cost_usd": cost,
        "model": model_meta,
    }
