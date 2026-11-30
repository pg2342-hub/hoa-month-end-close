"""Synthetic HOA community books: six made-up communities, four months each.

Every community-month is generated from a plan. The plan says which problems are
planted (a duplicate vendor payment, a reserve project paid from operating cash, and
so on), and the labels in ``data/labels.json`` come from that plan, never from the
close pipeline. Everything here is invented: communities, vendors, owners, amounts.
"""

from __future__ import annotations

import calendar
import json
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

PERIODS = ["2026-08", "2026-09", "2026-10", "2026-11"]

EXPENSE_LINES = [
    "Landscaping",
    "Water & Sewer",
    "Electric",
    "Insurance",
    "Management Fee",
    "Repairs & Maintenance",
    "Pool Service",
    "Administrative",
]

# Line -> (vendor, pays by)
VENDORS = {
    "Landscaping": ("GreenScape Landscaping LLC", "check"),
    "Water & Sewer": ("County Water Utility", "ach"),
    "Electric": ("Metro Power & Light", "ach"),
    "Insurance": ("Keystone Property Insurance", "ach"),
    "Management Fee": ("Sunrise Association Services", "ach"),
    "Repairs & Maintenance": ("Allpro Building Maintenance", "check"),
    "Pool Service": ("BlueWave Pool Care", "check"),
    "Administrative": ("Office & Postage Supply Co", "check"),
}
EXTRA_APPROVED = ["Rapid Rooter Plumbing", "Summit Roofing Inc", "Precision Paving Co", "Oakline Tree Service"]


@dataclass
class Community:
    id: str
    name: str
    units: int
    assessment: float  # per unit per month
    pool: bool
    budget: dict[str, float]
    reserve_contribution: float
    first_check: int
    seed: int

    @property
    def approved_vendors(self) -> list[str]:
        lines = [ln for ln in EXPENSE_LINES if self.pool or ln != "Pool Service"]
        return sorted({VENDORS[ln][0] for ln in lines} | set(EXTRA_APPROVED))


def _budget(units: int, pool: bool, scale: float) -> dict[str, float]:
    b = {
        "Landscaping": round(28 * units * scale, -1),
        "Water & Sewer": round(19 * units * scale, -1),
        "Electric": round(7 * units * scale, -1),
        "Insurance": round(31 * units * scale, -1),
        "Management Fee": round(16 * units, -1),
        "Repairs & Maintenance": round(14 * units * scale, -1),
        "Pool Service": 1450.0 if pool else 0.0,
        "Administrative": round(3 * units + 250, -1),
    }
    return {k: v for k, v in b.items() if v}


COMMUNITIES = [
    Community("willow-creek", "Willow Creek Community Association", 120, 285.0, True, _budget(120, True, 1.0), 4800.0, 4511, 11),
    Community("harbor-point", "Harbor Point Condominium Association", 64, 410.0, True, _budget(64, True, 1.6), 6200.0, 2207, 12),
    Community("cedar-hollow", "Cedar Hollow Homeowners Association", 210, 95.0, False, _budget(210, False, 0.42), 2500.0, 8120, 13),
    Community("stonegate", "Stonegate Townhome Association", 88, 240.0, True, _budget(88, True, 1.1), 3900.0, 3305, 14),
    Community("bayview-terrace", "Bayview Terrace Owners Association", 150, 180.0, True, _budget(150, True, 0.75), 4100.0, 6602, 15),
    Community("ridgecrest", "Ridgecrest Village Association", 46, 325.0, False, _budget(46, False, 1.3), 2800.0, 1150, 16),
]
BY_ID = {c.id: c for c in COMMUNITIES}

# What is planted in each community-month. Months not listed are clean (they still have
# outstanding checks, deposits in transit and small budget noise, which are not problems).
PLAN: dict[tuple[str, str], list[str]] = {
    ("willow-creek", "2026-09"): ["budget_variance:Landscaping"],
    ("willow-creek", "2026-10"): ["duplicate_payment"],
    ("harbor-point", "2026-08"): ["unrecorded_bank_item"],
    ("harbor-point", "2026-10"): ["misposted_fund:roof"],
    ("harbor-point", "2026-11"): ["delinquency_rise"],
    ("cedar-hollow", "2026-09"): ["unapproved_vendor"],
    ("cedar-hollow", "2026-10"): ["budget_variance:Repairs & Maintenance"],
    ("cedar-hollow", "2026-11"): ["transposition"],
    ("stonegate", "2026-08"): ["reserve_transfer_missing"],
    ("stonegate", "2026-11"): ["misposted_fund:paving"],
    ("bayview-terrace", "2026-08"): ["delinquency_rise"],
    ("bayview-terrace", "2026-09"): ["duplicate_payment"],
    ("bayview-terrace", "2026-10"): ["unrecorded_bank_item"],
    ("ridgecrest", "2026-09"): ["budget_variance:Water & Sewer"],
    ("ridgecrest", "2026-11"): ["unapproved_vendor"],
}

HOLD_TYPES = {
    "duplicate_payment",
    "misposted_fund",
    "unapproved_vendor",
    "transposition",
    "reserve_transfer_missing",
    "unrecorded_bank_item",
}
NOTE_TYPES = {"budget_variance", "delinquency_rise"}

# Thresholds the rules use, and the planted problems are built to cross.
VARIANCE_PCT = 15.0
VARIANCE_USD = 750.0
DELINQ_RISE_PCT = 25.0
DELINQ_RISE_USD = 1000.0


@dataclass
class Month:
    community: Community
    period: str
    gl: list[dict[str, Any]] = field(default_factory=list)  # operating cash activity, signed
    bank: list[dict[str, Any]] = field(default_factory=list)
    prior_outstanding: list[dict[str, Any]] = field(default_factory=list)
    opening_gl: float = 0.0
    opening_bank: float = 0.0
    aging: dict[str, float] = field(default_factory=dict)
    prior_aging: dict[str, float] = field(default_factory=dict)
    label: dict[str, Any] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return f"{self.community.id}/{self.period}"

    def to_dict(self) -> dict[str, Any]:
        c = self.community
        return {
            "case_id": self.case_id,
            "community": {
                "id": c.id,
                "name": c.name,
                "units": c.units,
                "assessment": c.assessment,
                "budget": c.budget,
                "reserve_contribution": c.reserve_contribution,
                "approved_vendors": c.approved_vendors,
            },
            "period": self.period,
            "opening_gl": round(self.opening_gl, 2),
            "opening_bank": round(self.opening_bank, 2),
            "gl": self.gl,
            "bank": self.bank,
            "prior_outstanding": self.prior_outstanding,
            "aging": self.aging,
            "prior_aging": self.prior_aging,
        }


def _days(period: str) -> tuple[date, date]:
    y, m = map(int, period.split("-"))
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _money(x: float) -> float:
    return round(x + 1e-9, 2)


def build_month(c: Community, period: str) -> Month:
    plants = PLAN.get((c.id, period), [])
    kinds = {p.split(":")[0] for p in plants}
    pi = PERIODS.index(period)
    rng = random.Random(c.seed * 100 + pi)
    start, end = _days(period)
    m = Month(c, period)
    m.opening_gl = _money(c.units * c.assessment * 1.6 + rng.uniform(5000, 15000))
    label: dict[str, Any] = {"exceptions": [], "variance_lines": {}, "decision": "READY", "unexplained_difference": 0.0}
    seq = [0]
    check_no = [c.first_check + pi * 20]

    def tid() -> str:
        seq[0] += 1
        return f"{c.id[:2].upper()}{period.replace('-', '')}-{seq[0]:03d}"

    def add(day: int, kind: str, payee: str, account: str, amount: float, memo: str = "", invoice: str = "", clears: int | None = 2):
        """Add a GL line and (if it clears this month) the bank line. amount < 0 is money out."""
        d = start + timedelta(days=day - 1)
        assert d <= end, f"{c.id} {period}: day {day} is past month end"
        ref = ""
        if kind == "check":
            ref = str(check_no[0])
            check_no[0] += 1
        elif kind == "deposit":
            ref = f"DEP{d.strftime('%m%d')}{len(m.gl) % 10}"
        t = {
            "id": tid(),
            "date": d.isoformat(),
            "kind": kind,
            "ref": ref,
            "payee": payee,
            "account": account,
            "amount": _money(amount),
            "memo": memo,
            "invoice": invoice,
        }
        m.gl.append(t)
        if clears is not None:
            cd = d + timedelta(days=clears)
            if cd <= end:
                m.bank.append(_bank_line(cd, t, amount))
        return t

    # Income: assessments come in through a few lockbox deposits.
    billed = c.units * c.assessment
    collected = billed * rng.uniform(0.93, 0.98)
    shares = [0.46, 0.31, 0.15, 0.08]
    for day, share in zip([3, 9, 16, 29], shares, strict=True):
        clears = 1 if day < 29 else 4  # the last deposit is in transit at month end
        add(day, "deposit", "Lockbox deposit", "Assessment Income", _money(collected * share), memo="Owner assessment payments", clears=clears)
    late = _money(rng.choice([4, 5, 6, 7]) * 25.0)
    add(12, "deposit", "Lockbox deposit", "Late Fees", late, memo="Late fees collected")

    # Expenses: one invoice per budget line, with small noise.
    variance_line = next((p.split(":", 1)[1] for p in plants if p.startswith("budget_variance:")), None)
    for i, line in enumerate(EXPENSE_LINES):
        if line not in c.budget:
            continue
        vendor, how = VENDORS[line]
        amt = c.budget[line] * rng.uniform(0.92, 1.07)
        inv = f"{rng.randint(10000, 99999)}"
        day = 5 + i * 3
        memo = {
            "Landscaping": f"Monthly grounds maintenance {start.strftime('%b')}",
            "Water & Sewer": "Common area water and sewer",
            "Electric": "Street lights, clubhouse, irrigation pumps",
            "Insurance": "Master policy monthly installment",
            "Management Fee": "Management fee per contract",
            "Repairs & Maintenance": "Work orders, common area repairs",
            "Pool Service": "Pool service and chemicals",
            "Administrative": "Postage, printing, owner mailings",
        }[line]
        if line == "Pool Service":
            # two visits billed separately, same amount: not a duplicate
            half = _money(amt / 2)
            add(8, "check", vendor, line, -half, memo=memo + ", visits 1-4", invoice=inv)
            add(22, "check", vendor, line, -half, memo=memo + ", visits 5-8", invoice=str(int(inv) + 1), clears=3)
            continue
        if line == "Repairs & Maintenance":
            split = [0.55, 0.45]
            for j, s in enumerate(split):
                add(day + j * 9, how, vendor, line, -_money(amt * s), memo=memo, invoice=str(int(inv) + j))
            continue
        clears = 2 if day < 24 else None  # late checks stay outstanding
        add(day, how, vendor if line != "Landscaping" else "Greenscape Landscaping", line, -_money(amt), memo=memo, invoice=inv, clears=clears if how == "check" else 1)

    # A check written on the 27th that has not cleared (normal outstanding check).
    add(27, "check", "Office & Postage Supply Co", "Administrative", -_money(rng.uniform(60, 140)), memo="Annual meeting mailing supplies", invoice=f"{rng.randint(10000, 99999)}", clears=None)

    # Reserve contribution: transfer from operating to reserve cash.
    if "reserve_transfer_missing" not in kinds:
        add(20, "transfer", "Transfer to reserve account", "Reserve Contribution", -c.reserve_contribution, memo="Monthly reserve funding per budget")
    else:
        label["exceptions"].append({"type": "reserve_transfer_missing", "ref": "Reserve Contribution"})

    # Bank-only items that the GL already records in clean months.
    fee = 18.0
    add(28, "journal", "First Community Bank", "Bank Charges", -fee, memo="Monthly account analysis fee", clears=0)
    interest = _money(m.opening_gl * 0.0009)
    add(28, "journal", "First Community Bank", "Interest Income", interest, memo="Interest earned", clears=0)

    # ---- planted problems ----
    if variance_line:
        driver = {
            "Landscaping": ("Oakline Tree Service", "Emergency tree removal and debris haul-off after the storm on 9/12", ["tree", "storm"]),
            "Repairs & Maintenance": ("Rapid Rooter Plumbing", "Emergency water main break repair at the clubhouse, excavation and pipe", ["water main", "clubhouse"]),
            "Water & Sewer": ("County Water Utility", "Supplemental bill: irrigation main leak, 9/2 to 9/18 (meter 4471)", ["leak", "irrigation"]),
        }[variance_line]
        vendor, memo, keys = driver
        over = c.budget[variance_line] * rng.uniform(0.38, 0.55) + VARIANCE_USD
        kind = "ach" if vendor == "County Water Utility" else "check"
        add(14, kind, vendor, variance_line, -_money(over), memo=memo, invoice=f"{rng.randint(10000, 99999)}")
        label["variance_lines"][variance_line] = keys

    if "duplicate_payment" in kinds:
        vendor, _ = VENDORS["Pool Service"] if c.pool else VENDORS["Repairs & Maintenance"]
        line = "Pool Service" if c.pool else "Repairs & Maintenance"
        orig = next(t for t in m.gl if t["payee"] == vendor)
        dup = add(23, "check", vendor, line, orig["amount"], memo=orig["memo"], invoice=orig["invoice"])
        label["exceptions"].append({"type": "duplicate_payment", "ref": dup["id"]})

    if "misposted_fund" in kinds:
        what = plants[[p.split(":")[0] for p in plants].index("misposted_fund")].split(":")[1]
        vendor, memo = {
            "roof": ("Summit Roofing Inc", "Roof replacement Bldg C, 30% deposit per reserve study item R-14, board approved 9/18"),
            "paving": ("Precision Paving Co", "Asphalt mill and overlay, phase 1 per reserve study component PV-2"),
        }[what]
        amt = _money(c.budget["Repairs & Maintenance"] * rng.uniform(4.5, 6.0))
        t = add(16, "check", vendor, "Repairs & Maintenance", -amt, memo=memo, invoice=f"{rng.randint(10000, 99999)}")
        label["exceptions"].append({"type": "misposted_fund", "ref": t["id"]})
        label["variance_lines"]["Repairs & Maintenance"] = ["reserve"]

    if "unapproved_vendor" in kinds:
        vendor = rng.choice(["Handy Helpers Services", "J&R General Contracting"])
        t = add(18, "check", vendor, "Repairs & Maintenance", -_money(rng.uniform(380, 690)), memo="Gate repair", invoice=f"{rng.randint(1000, 9999)}")
        label["exceptions"].append({"type": "unapproved_vendor", "ref": t["id"]})

    if "unrecorded_bank_item" in kinds:
        if c.id == "harbor-point":
            # An owner's check bounced: the bank took the deposit back and charged a fee.
            d = start + timedelta(days=21)
            amt = c.assessment
            m.bank.append({"date": d.isoformat(), "description": "RETURNED ITEM NSF CHK UNIT 14B", "amount": -amt, "check_number": ""})
            m.bank.append({"date": d.isoformat(), "description": "RETURNED ITEM FEE", "amount": -25.0, "check_number": ""})
            label["exceptions"].append({"type": "unrecorded_bank_item", "ref": "RETURNED ITEM NSF CHK UNIT 14B"})
            label["exceptions"].append({"type": "unrecorded_bank_item", "ref": "RETURNED ITEM FEE"})
        else:
            d = start + timedelta(days=24)
            m.bank.append({"date": d.isoformat(), "description": "POSITIVE PAY SERVICE FEE", "amount": -45.0, "check_number": ""})
            label["exceptions"].append({"type": "unrecorded_bank_item", "ref": "POSITIVE PAY SERVICE FEE"})

    if "transposition" in kinds:
        # The check cleared for the right amount; the GL has two digits swapped.
        t = next(t for t in m.gl if t["kind"] == "check" and t["account"] == "Repairs & Maintenance")
        right = abs(t["amount"])
        whole = f"{int(right):d}"
        if len(whole) >= 3 and whole[-3] != whole[-2]:
            wrong = float(whole[:-3] + whole[-2] + whole[-3] + whole[-1]) + right - int(right)
        else:
            wrong = right + 90.0
        t["amount"] = -_money(wrong)
        label["exceptions"].append({"type": "transposition", "ref": t["id"]})

    # Prior month's outstanding checks, which clear early this month.
    prior = []
    for k in range(2):
        pd_ = start - timedelta(days=4 - k)
        amt = _money(rng.uniform(120, 900))
        p = {"ref": str(c.first_check + pi * 20 - 2 + k), "date": pd_.isoformat(), "payee": "Allpro Building Maintenance", "amount": -amt}
        prior.append(p)
        m.bank.append({"date": (start + timedelta(days=2 + k)).isoformat(), "description": f"CHECK {p['ref']}", "amount": -amt, "check_number": p["ref"]})
    m.prior_outstanding = prior
    m.opening_bank = _money(m.opening_gl + sum(-p["amount"] for p in prior))

    # Aging: 90+ day balances move a little each month unless a rise is planted.
    base90 = c.units * c.assessment * rng.uniform(0.05, 0.09)
    prior90 = _money(base90)
    now90 = _money(prior90 * rng.uniform(0.93, 1.08))
    if "delinquency_rise" in kinds:
        now90 = _money(prior90 * rng.uniform(1.4, 1.6) + DELINQ_RISE_USD)
        label["exceptions"].append({"type": "delinquency_rise", "ref": "90+"})
    m.prior_aging = {"current": _money(billed * 0.04), "30": _money(billed * 0.018), "60": _money(billed * 0.012), "90+": prior90}
    m.aging = {
        "current": _money(billed * rng.uniform(0.035, 0.045)),
        "30": _money(billed * rng.uniform(0.015, 0.02)),
        "60": _money(billed * rng.uniform(0.01, 0.014)),
        "90+": now90,
    }

    # Which budget lines end the month over budget by both thresholds. Planted lines must
    # be over; any other line over budget must be explained by a planted problem.
    for line, budget in c.budget.items():
        actual = -sum(t["amount"] for t in m.gl if t["account"] == line)
        over = actual - budget
        if over > VARIANCE_USD and over / budget * 100 > VARIANCE_PCT:
            if line in label["variance_lines"]:
                continue
            if "duplicate_payment" in kinds and any(e["type"] == "duplicate_payment" for e in label["exceptions"]):
                label["variance_lines"][line] = ["duplicate", "twice"]
            elif "unapproved_vendor" in kinds:
                label["variance_lines"][line] = ["gate"]
            else:
                raise AssertionError(f"{c.id} {period}: {line} over budget with nothing planted")
        elif line in label["variance_lines"]:
            raise AssertionError(f"{c.id} {period}: planted variance on {line} did not cross the thresholds")

    m.gl.sort(key=lambda t: (t["date"], t["id"]))
    m.bank.sort(key=lambda b: (b["date"], b["description"]))
    label["rec"] = "needs_entries" if kinds & {"unrecorded_bank_item", "transposition"} else "ties"
    label["decision"] = "HOLD" if any(e["type"] in HOLD_TYPES for e in label["exceptions"]) else "READY"
    m.label = label
    return m


def _bank_line(d: date, t: dict[str, Any], amount: float) -> dict[str, Any]:
    if t["kind"] == "check":
        desc, num = f"CHECK {t['ref']}", t["ref"]
    elif t["kind"] == "deposit":
        desc, num = "LOCKBOX DEPOSIT", ""
    elif t["kind"] == "transfer":
        desc, num = "ONLINE TRANSFER TO RESERVE XXXX8841", ""
    elif t["kind"] == "journal":
        desc, num = ("ACCOUNT ANALYSIS FEE" if amount < 0 else "INTEREST PAYMENT"), ""
    else:
        desc, num = f"ACH DEBIT {t['payee'].upper()[:22]}", ""
    return {"date": d.isoformat(), "description": desc, "amount": _money(amount), "check_number": num}


def all_months() -> list[Month]:
    return [build_month(c, p) for c in COMMUNITIES for p in PERIODS]


def write(out: Path) -> None:
    """Write each month as the files a manager would have: the GL Detail export, the bank
    statement CSV, the aging summary and the community's setup, plus labels.json."""
    from .legacy_export import render, render_bank

    out.mkdir(parents=True, exist_ok=True)
    labels = {}
    for m in all_months():
        d = m.to_dict()
        folder = out / m.community.id / m.period
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "gl_detail.csv").write_text(render(d))
        (folder / "bank_statement.csv").write_text(render_bank(d))
        (folder / "aging.json").write_text(json.dumps({"prior": d["prior_aging"], "now": d["aging"]}, indent=1))
        setup = {"community": d["community"], "period": d["period"], "opening_bank": d["opening_bank"], "prior_outstanding": d["prior_outstanding"]}
        (folder / "setup.json").write_text(json.dumps(setup, indent=1))
        labels[m.case_id] = m.label
    (out / "labels.json").write_text(json.dumps(labels, indent=1, sort_keys=True) + "\n")
