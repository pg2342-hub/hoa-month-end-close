"""Bank reconciliation of the operating cash account for one month."""

from __future__ import annotations

import calendar
from datetime import date
from typing import Any

DIT_DAYS = 5  # a deposit booked in the last 5 days may still be in transit
DEPOSIT_LAG = 5  # bank may post a deposit up to 5 days after the book date
EFT_LAG = 4


def _d(s: str) -> date:
    return date.fromisoformat(s)


def reconcile(month: dict[str, Any]) -> dict[str, Any]:
    gl = month["gl"]
    bank = [dict(b, _i=i) for i, b in enumerate(month["bank"])]
    y, m = map(int, month["period"].split("-"))
    end = date(y, m, calendar.monthrange(y, m)[1])
    matched_gl: dict[str, int] = {}
    matched_bank: set[int] = set()
    mismatches = []
    cleared_prior = []

    by_check = {t["ref"]: t for t in gl if t["kind"] == "check" and t["ref"]}
    prior = {p["ref"]: p for p in month.get("prior_outstanding", [])}
    for b in bank:
        num = (b.get("check_number") or "").strip()
        if not num:
            continue
        if num in by_check and by_check[num]["id"] not in matched_gl:
            t = by_check[num]
            matched_gl[t["id"]] = b["_i"]
            matched_bank.add(b["_i"])
            if abs(t["amount"] - b["amount"]) > 0.005:
                mismatches.append({"gl_id": t["id"], "ref": num, "payee": t["payee"], "book_amount": t["amount"], "bank_amount": b["amount"], "difference": round(b["amount"] - t["amount"], 2)})
        elif num in prior:
            matched_bank.add(b["_i"])
            p = prior.pop(num)
            cleared_prior.append(p)
            if abs(p["amount"] - b["amount"]) > 0.005:
                mismatches.append({"gl_id": f"prior:{num}", "ref": num, "payee": p["payee"], "book_amount": p["amount"], "bank_amount": b["amount"], "difference": round(b["amount"] - p["amount"], 2)})

    def match(pred, lag):
        for t in sorted(gl, key=lambda t: t["date"]):
            if t["id"] in matched_gl or not pred(t):
                continue
            for b in bank:
                if b["_i"] in matched_bank or (b.get("check_number") or "").strip():
                    continue
                gap = (_d(b["date"]) - _d(t["date"])).days
                if abs(b["amount"] - t["amount"]) < 0.005 and 0 <= gap <= lag:
                    matched_gl[t["id"]] = b["_i"]
                    matched_bank.add(b["_i"])
                    break

    match(lambda t: t["amount"] > 0, DEPOSIT_LAG)
    match(lambda t: t["amount"] < 0 and t["kind"] != "check", EFT_LAG)

    outstanding = [t for t in gl if t["kind"] == "check" and t["id"] not in matched_gl]
    outstanding_prior = list(prior.values())
    in_transit, problems = [], []
    for t in gl:
        if t["id"] in matched_gl or t["kind"] == "check":
            continue
        if t["amount"] > 0 and (end - _d(t["date"])).days < DIT_DAYS:
            in_transit.append(t)
        else:
            problems.append({"gl_id": t["id"], "payee": t["payee"], "amount": t["amount"], "date": t["date"], "issue": "booked but not on the bank statement"})
    bank_only = [{k: v for k, v in b.items() if k != "_i"} for b in bank if b["_i"] not in matched_bank]

    gl_end = round(month["opening_gl"] + sum(t["amount"] for t in gl), 2)
    bank_end = round(month["opening_bank"] + sum(b["amount"] for b in month["bank"]), 2)
    os_total = round(sum(t["amount"] for t in outstanding) + sum(p["amount"] for p in outstanding_prior), 2)
    dit_total = round(sum(t["amount"] for t in in_transit), 2)
    adjusted_bank = round(bank_end + dit_total + os_total, 2)
    # Entries the books still need: bank-only items, and the bank's amount where a check
    # was booked wrong. Booked items the bank never saw are left as problems.
    entries = round(sum(b["amount"] for b in bank_only) + sum(mm["difference"] for mm in mismatches), 2)
    gl_only = round(sum(p["amount"] for p in problems), 2)
    adjusted_book = round(gl_end + entries - gl_only, 2)
    unexplained = round(adjusted_bank - adjusted_book, 2)
    if abs(unexplained) >= 0.01:
        status = "breaks"
    elif bank_only or mismatches or problems:
        status = "needs_entries"
    else:
        status = "ties"
    return {
        "status": status,
        "gl_end": gl_end,
        "bank_end": bank_end,
        "deposits_in_transit": [{"gl_id": t["id"], "date": t["date"], "amount": t["amount"]} for t in in_transit],
        "outstanding_checks": [{"gl_id": t["id"], "ref": t["ref"], "payee": t["payee"], "amount": t["amount"]} for t in outstanding]
        + [{"gl_id": f"prior:{p['ref']}", "ref": p["ref"], "payee": p["payee"], "amount": p["amount"]} for p in outstanding_prior],
        "dit_total": dit_total,
        "outstanding_total": os_total,
        "adjusted_bank": adjusted_bank,
        "bank_only": bank_only,
        "amount_mismatches": mismatches,
        "book_only": problems,
        "entries_needed_total": entries,
        "adjusted_book": adjusted_book,
        "unexplained_difference": unexplained,
        "prior_cleared": len(cleared_prior),
    }
