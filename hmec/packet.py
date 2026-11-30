"""The board packet draft the community manager reviews and approves."""

from __future__ import annotations

from typing import Any

LABELS = {
    "duplicate_payment": "Duplicate payment",
    "misposted_fund": "Reserve project paid from operating",
    "unapproved_vendor": "Vendor not on the approved list",
    "transposition": "Check booked at the wrong amount",
    "reserve_transfer_missing": "Reserve contribution not transferred",
    "unrecorded_bank_item": "Bank item not in the books",
    "not_on_bank_statement": "Booked item not on the bank statement",
    "budget_variance": "Over budget",
    "delinquency_rise": "Rise in 90+ day balances",
    "balance_mismatch": "Cash does not match the bank",
}


def render(month: dict[str, Any], out: dict[str, Any]) -> str:
    c = month["community"]
    rec = out["rec"]
    lines = [
        f"# {c['name']}: board packet draft, {month['period']}",
        "",
        f"**Status: {out['decision']}.** " + ("Items below need the manager before this goes to the board." if out["decision"] == "HOLD" else "Ready for the manager to approve and send."),
        "",
    ]
    holds = [f for f in out["findings"] if f["severity"] == "hold"]
    if holds or out.get("problems"):
        lines += ["## For the manager before sending", ""]
        lines += [f"- **{LABELS.get(f['type'], f['type'])}.** {f['detail']}" for f in holds]
        lines += [f"- **Draft check.** {p}" for p in out.get("problems", [])]
        lines.append("")
    if out.get("summary"):
        lines += ["## Summary", "", out["summary"], ""]
    lines += [
        "## Operating cash reconciliation",
        "",
        "| | Amount |",
        "|---|---:|",
        f"| Bank balance | {rec['bank_end']:,.2f} |",
        f"| Plus deposits in transit | {rec.get('dit_total', 0):,.2f} |",
        f"| Less outstanding checks | {rec.get('outstanding_total', 0):,.2f} |",
        f"| Adjusted bank balance | {rec.get('adjusted_bank', rec['bank_end']):,.2f} |",
        f"| Book balance | {rec['gl_end']:,.2f} |",
        f"| Entries the books still need | {rec.get('entries_needed_total', 0):,.2f} |",
        f"| Unexplained difference | {rec['unexplained_difference']:,.2f} |",
        "",
    ]
    if out.get("budget_vs_actual"):
        lines += ["## Operating expenses against budget", "", "| Line | Budget | Actual | Over (under) |", "|---|---:|---:|---:|"]
        for r in out["budget_vs_actual"]:
            lines.append(f"| {r['line']}{' (see note)' if r['flag'] else ''} | {r['budget']:,.2f} | {r['actual']:,.2f} | {r['over']:,.2f} |")
        lines.append("")
    if out.get("variance_notes"):
        lines += ["## Variance notes", ""]
        lines += [f"- **{k}.** {v}" for k, v in out["variance_notes"].items()]
        lines.append("")
    a = month["aging"]
    lines += [
        "## Owner balances (aging)",
        "",
        "| Current | 30 days | 60 days | 90+ days |",
        "|---:|---:|---:|---:|",
        f"| {a['current']:,.2f} | {a['30']:,.2f} | {a['60']:,.2f} | {a['90+']:,.2f} |",
        "",
    ]
    for f in out["findings"]:
        if f["type"] == "delinquency_rise":
            lines += [f"Note for the board: {f['detail']}.", ""]
    return "\n".join(lines)
