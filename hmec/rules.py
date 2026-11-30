"""Rule checks on a reconciled month. Rules are the guardrails: Claude cannot clear one."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

VARIANCE_PCT = 15.0
VARIANCE_USD = 750.0
DELINQ_RISE_PCT = 25.0
DELINQ_RISE_USD = 1000.0

HOLD = "hold"
NOTE = "note"


def norm_vendor(name: str) -> str:
    s = re.sub(r"[^a-z0-9& ]", " ", name.lower())
    s = re.sub(r"\b(llc|inc|co|company|corp|corporation|ltd)\b", " ", s)
    return " ".join(s.split())


def budget_vs_actual(month: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for line, budget in month["community"]["budget"].items():
        txns = [t for t in month["gl"] if t["account"] == line]
        actual = round(-sum(t["amount"] for t in txns), 2)
        over = round(actual - budget, 2)
        out.append(
            {
                "line": line,
                "budget": budget,
                "actual": actual,
                "over": over,
                "over_pct": round(over / budget * 100, 1) if budget else 0.0,
                "flag": over > VARIANCE_USD and over / budget * 100 > VARIANCE_PCT,
                "txns": [{k: t[k] for k in ("id", "date", "payee", "amount", "memo", "invoice")} for t in txns],
            }
        )
    return out


def run_rules(month: dict[str, Any], rec: dict[str, Any]) -> list[dict[str, Any]]:
    ex: list[dict[str, Any]] = []
    comm = month["community"]

    for b in rec["bank_only"]:
        ex.append(
            {
                "type": "unrecorded_bank_item",
                "severity": HOLD,
                "ref": b["description"],
                "amount": b["amount"],
                "detail": f"On the bank statement {b['date']} but not in the books: {b['description']} {b['amount']:.2f}",
            }
        )
    for mm in rec["amount_mismatches"]:
        ex.append(
            {
                "type": "transposition",
                "severity": HOLD,
                "ref": mm["gl_id"],
                "amount": mm["difference"],
                "detail": f"Check {mm['ref']} to {mm['payee']} is booked at {-mm['book_amount']:.2f} but cleared the bank at {-mm['bank_amount']:.2f}",
            }
        )
    for p in rec["book_only"]:
        ex.append(
            {
                "type": "not_on_bank_statement",
                "severity": HOLD,
                "ref": p["gl_id"],
                "amount": p["amount"],
                "detail": f"{p['payee']} {p['amount']:.2f} on {p['date']} is in the books but not on the bank statement",
            }
        )

    payments = [t for t in month["gl"] if t["amount"] < 0 and t["kind"] in ("check", "ach")]
    seen: dict[tuple, dict] = {}
    for t in sorted(payments, key=lambda t: (t["date"], t["id"])):
        key = (norm_vendor(t["payee"]), t["invoice"]) if t["invoice"] else (norm_vendor(t["payee"]), "amount", t["amount"])
        if key in seen:
            first = seen[key]
            ex.append(
                {
                    "type": "duplicate_payment",
                    "severity": HOLD,
                    "ref": t["id"],
                    "amount": t["amount"],
                    "detail": f"{t['payee']} invoice {t['invoice'] or '(none)'} paid on {first['date']} ({first['ref'] or first['kind']}) and again on {t['date']} ({t['ref'] or t['kind']}), {-t['amount']:.2f} each",
                }
            )
        else:
            seen[key] = t

    approved = {norm_vendor(v) for v in comm["approved_vendors"]}
    for t in payments:
        if norm_vendor(t["payee"]) not in approved:
            ex.append(
                {"type": "unapproved_vendor", "severity": HOLD, "ref": t["id"], "amount": t["amount"], "detail": f"{t['payee']} is not on the approved vendor list ({-t['amount']:.2f}, {t['memo']})"}
            )

    paid = -sum(t["amount"] for t in month["gl"] if t["account"] == "Reserve Contribution")
    if paid + 0.005 < comm["reserve_contribution"]:
        ex.append(
            {
                "type": "reserve_transfer_missing",
                "severity": HOLD,
                "ref": "Reserve Contribution",
                "amount": round(comm["reserve_contribution"] - paid, 2),
                "detail": f"Budget calls for {comm['reserve_contribution']:.2f} to the reserve account this month; {paid:.2f} was transferred",
            }
        )

    for row in budget_vs_actual(month):
        if row["flag"]:
            ex.append(
                {
                    "type": "budget_variance",
                    "severity": NOTE,
                    "ref": row["line"],
                    "amount": row["over"],
                    "detail": f"{row['line']} {row['actual']:.2f} against a budget of {row['budget']:.2f}, over by {row['over']:.2f} ({row['over_pct']}%)",
                }
            )

    a, p = month["aging"].get("90+", 0.0), month["prior_aging"].get("90+", 0.0)
    if p and a - p > DELINQ_RISE_USD and (a - p) / p * 100 > DELINQ_RISE_PCT:
        ex.append({"type": "delinquency_rise", "severity": NOTE, "ref": "90+", "amount": round(a - p, 2), "detail": f"Balances over 90 days rose from {p:.2f} to {a:.2f} ({(a - p) / p * 100:.1f}%)"})
    return ex


def by_type(ex: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list] = defaultdict(list)
    for e in ex:
        out[e["type"]].append(e)
    return dict(out)
