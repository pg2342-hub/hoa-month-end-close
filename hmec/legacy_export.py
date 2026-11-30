"""Connector for the printed reports a legacy association-accounting system exports.

Many community-association systems have no API. What a manager can get out is a
"General Ledger Detail" report saved as CSV: page headers repeated every page,
one section per account, memos wrapped onto continuation rows, subtotal rows, two-digit
years and amounts with thousands separators. This module writes that format from the
synthetic books (``render``) and reads it back into transactions (``parse``). The
parser rebuilds each transaction by joining the cash-account line to the line in the
income or expense account that shares its journal number.

The report layout is invented for this repo, modeled on how such printed reports look;
it is not any vendor's format.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any

ACCOUNTS = {
    "1010": "Operating Cash",
    "3100": "Reserve Contribution",
    "4010": "Assessment Income",
    "4020": "Late Fees",
    "4090": "Interest Income",
    "5010": "Landscaping",
    "5020": "Water & Sewer",
    "5030": "Electric",
    "5040": "Insurance",
    "5050": "Management Fee",
    "5060": "Repairs & Maintenance",
    "5070": "Pool Service",
    "5080": "Administrative",
    "5090": "Bank Charges",
}
NUMBER = {v: k for k, v in ACCOUNTS.items()}
SRC = {"check": "CD", "ach": "EF", "deposit": "CR", "transfer": "TR", "journal": "GJ"}
KIND = {v: k for k, v in SRC.items()}
ROWS_PER_PAGE = 38
MEMO_WIDTH = 34
HEADER = ["Date", "Src", "Jnl", "Ref", "Name", "Memo", "Debit", "Credit"]


def _fmt_amt(x: float) -> str:
    return f"{x:,.2f}" if x else ""


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines or [""]


def render(month: dict[str, Any], printed: str = "") -> str:
    """The GL Detail report for one community-month, as the legacy system prints it."""
    comm = month["community"]
    y, m = map(int, month["period"].split("-"))
    first = date(y, m, 1)
    period_label = f"{first.strftime('%m/%d/%Y')} - {m:02d}/{_month_end(y, m):02d}/{y}"
    body: list[list[str]] = []
    jnl = {t["id"]: t["id"] for t in month["gl"]}  # the system's journal number

    def memo_text(t):
        bits = []
        if t.get("invoice"):
            bits.append(f"Inv {t['invoice']}")
        if t.get("memo"):
            bits.append(t["memo"])
        return " ".join(bits)

    def section(acct_no: str, rows: list[tuple[dict, float, float]], opening: float | None = None):
        body.append([f"{acct_no}  {ACCOUNTS[acct_no]}", "", "", "", "", "", "", ""])
        if opening is not None:
            body.append(["", "", "", "", "Beginning Balance", "", _fmt_amt(opening), ""])
        tdr = tcr = 0.0
        for t, dr, cr in rows:
            lines = _wrap(memo_text(t), MEMO_WIDTH)
            d = date.fromisoformat(t["date"]).strftime("%m/%d/%y")
            body.append([d, SRC[t["kind"]], jnl[t["id"]], t["ref"], t["payee"], lines[0], _fmt_amt(dr), _fmt_amt(cr)])
            for extra in lines[1:]:
                body.append(["", "", "", "", "", extra, "", ""])
            tdr += dr
            tcr += cr
        body.append(["", "", "", "", f"Total {acct_no} {ACCOUNTS[acct_no]}", "", _fmt_amt(round(tdr, 2)), _fmt_amt(round(tcr, 2))])
        body.append(["", "", "", "", "", "", "", ""])

    cash_rows = [(t, max(t["amount"], 0), max(-t["amount"], 0)) for t in month["gl"]]
    section("1010", cash_rows, opening=month["opening_gl"])
    for acct_no, name in ACCOUNTS.items():
        if acct_no == "1010":
            continue
        rows = [(t, max(-t["amount"], 0), max(t["amount"], 0)) for t in month["gl"] if t["account"] == name]
        if rows:
            section(acct_no, rows)

    out = io.StringIO()
    w = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    pages = [body[i : i + ROWS_PER_PAGE] for i in range(0, len(body), ROWS_PER_PAGE)]
    if not printed:
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        printed = f"{date(ny, nm, 3).strftime('%m/%d/%Y')} 08:14"
    for n, page in enumerate(pages, 1):
        w.writerow(["SUNRISE ASSOCIATION SERVICES", "", "", "", "", "", "", ""])
        w.writerow(["General Ledger Detail", comm["name"], f"Period: {period_label}", "", "", "", "", ""])
        w.writerow([f"Printed {printed}", "", "", "", "", "", f"Page {n} of {len(pages)}", ""])
        w.writerow(HEADER)
        for row in page:
            w.writerow(row)
        if n < len(pages):
            w.writerow(["Continued on next page", "", "", "", "", "", "", ""])
    return out.getvalue()


def _month_end(y: int, m: int) -> int:
    import calendar

    return calendar.monthrange(y, m)[1]


AMT = re.compile(r"^\(?-?[\d,]+\.\d{2}\)?$")
SECTION = re.compile(r"^(\d{4})\s{2}(.+)$")
INVOICE = re.compile(r"^Inv (\S+)\s*")


def _amt(s: str) -> float:
    s = s.strip()
    if not s:
        return 0.0
    if not AMT.match(s):
        raise ValueError(f"not an amount: {s!r}")
    neg = s.startswith("(") or s.startswith("-")
    v = float(s.strip("()-").replace(",", ""))
    return -v if neg else v


class ParseError(ValueError):
    pass


def parse(text: str) -> dict[str, Any]:
    """Read a GL Detail export back into transactions on the operating cash account.

    Returns {"community_name", "opening_gl", "gl": [...], "warnings": [...]}. Every cash
    line must find its offset line by journal number, and each account section's
    printed total must equal the sum of its lines, or the parse fails loudly.
    """
    reader = csv.reader(io.StringIO(text))
    acct = None
    community_name = ""
    opening = None
    entries: dict[str, list[dict[str, Any]]] = {}
    last: dict[str, Any] | None = None
    sums: dict[str, list[float]] = {}
    for row in reader:
        row = (row + [""] * 8)[:8]
        first = row[0].strip()
        if not any(c.strip() for c in row):
            last = None
            continue
        if first == "SUNRISE ASSOCIATION SERVICES" or first.startswith("Printed ") or row == HEADER or first == "Continued on next page":
            continue
        if first == "General Ledger Detail":
            community_name = row[1].strip()
            continue
        sec = SECTION.match(first)
        if sec and not any(c.strip() for c in row[1:]):
            acct = sec.group(1)
            if acct not in ACCOUNTS:
                raise ParseError(f"unknown account {acct}")
            sums.setdefault(acct, [0.0, 0.0])
            last = None
            continue
        name = row[4].strip()
        if name == "Beginning Balance":
            opening = _amt(row[6]) - _amt(row[7])
            continue
        if name.startswith("Total "):
            dr, cr = _amt(row[6]), _amt(row[7])
            got = sums.get(acct, [0.0, 0.0])
            if abs(round(got[0], 2) - dr) > 0.005 or abs(round(got[1], 2) - cr) > 0.005:
                raise ParseError(f"account {acct}: lines add to {got[0]:.2f}/{got[1]:.2f} but the report total is {dr:.2f}/{cr:.2f}")
            continue
        if not first and row[5].strip() and last is not None:
            last["memo_lines"].append(row[5].strip())  # wrapped memo continues
            continue
        if acct is None:
            raise ParseError(f"line outside any account section: {row}")
        d = datetime.strptime(first, "%m/%d/%y").date()
        dr, cr = _amt(row[6]), _amt(row[7])
        sums[acct][0] += dr
        sums[acct][1] += cr
        e = {"acct": acct, "date": d.isoformat(), "src": row[1].strip(), "jnl": row[2].strip(), "ref": row[3].strip(), "name": name, "dr": dr, "cr": cr, "memo_lines": [row[5].strip()]}
        entries.setdefault(e["jnl"], []).append(e)
        last = e

    gl, warnings = [], []
    for jnl, es in entries.items():
        cash = [e for e in es if e["acct"] == "1010"]
        other = [e for e in es if e["acct"] != "1010"]
        if len(cash) != 1 or len(other) != 1:
            raise ParseError(f"journal {jnl}: expected one cash line and one offset line, found {len(cash)} and {len(other)}")
        c, o = cash[0], other[0]
        amount = round(c["dr"] - c["cr"], 2)
        if abs(amount + (o["dr"] - o["cr"])) > 0.005:
            raise ParseError(f"journal {jnl}: cash and offset lines do not balance")
        memo = " ".join(x for x in c["memo_lines"] if x)
        invoice = ""
        mm = INVOICE.match(memo)
        if mm:
            invoice, memo = mm.group(1), memo[mm.end() :]
        gl.append(
            {
                "id": jnl,
                "date": c["date"],
                "kind": KIND.get(c["src"], "journal"),
                "ref": c["ref"],
                "payee": c["name"],
                "account": ACCOUNTS[o["acct"]],
                "amount": amount,
                "memo": memo,
                "invoice": invoice,
            }
        )
    if opening is None:
        warnings.append("no beginning balance line for 1010")
    gl.sort(key=lambda t: (t["date"], t["id"]))
    return {"community_name": community_name, "opening_gl": opening, "gl": gl, "warnings": warnings}


def render_bank(month: dict[str, Any]) -> str:
    """The bank's statement download (CSV) for the operating account."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["Posting Date", "Description", "Check Number", "Amount", "Balance"])
    bal = month["opening_bank"]
    for b in month["bank"]:
        bal = round(bal + b["amount"], 2)
        w.writerow([date.fromisoformat(b["date"]).strftime("%m/%d/%Y"), b["description"], b["check_number"], f"{b['amount']:.2f}", f"{bal:.2f}"])
    return out.getvalue()


def parse_bank(text: str, opening: float) -> list[dict[str, Any]]:
    rows = list(csv.DictReader(io.StringIO(text)))
    out, bal = [], opening
    for r in rows:
        amt = float(r["Amount"])
        bal = round(bal + amt, 2)
        if abs(bal - float(r["Balance"])) > 0.005:
            raise ParseError(f"bank running balance breaks at {r['Posting Date']} {r['Description']}")
        out.append({"date": datetime.strptime(r["Posting Date"], "%m/%d/%Y").date().isoformat(), "description": r["Description"], "check_number": r["Check Number"], "amount": amt})
    return out
