"""The judgment step: Claude reviews the reconciled month before the packet goes out.

Rules already found what rules can find. Claude does the two things they cannot:
reads the memo on each large payment to decide whether it belongs to the reserve fund
(a replacement the reserve study pays for) rather than operating, and writes the board
packet's variance notes from the transactions behind each over-budget line.

Guardrails, applied in code after the reply:
- Claude cannot clear or downgrade a rule finding; it only adds reserve-fund findings.
- A reserve-fund finding must name a real payment out of operating cash, or it is dropped.
- Every over-budget line needs a note; a missing note blocks the packet.
- Every figure written in digits in a note or the summary must appear in the input data.

Replies are recorded to recordings/ (one file per case and run) so CI and the demo
page replay them without an API key.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

MODEL = "claude-opus-5-5"
PRICE_PER_1M = (4.0, 20.0)  # input, output USD
RECORDINGS = Path(__file__).resolve().parent.parent / "recordings" / "claude"
BIG_PAYMENT = 1000.0

SYSTEM = """You are the forward deployed engineer on a month-end close for a community association
(HOA). The books are already reconciled and rule-checked. You review two things the rules cannot,
and a community manager approves everything you write before the board sees it.

1. Reserve fund vs operating. An association keeps a reserve fund for replacing major common
   components on its reserve study (roofs, paving, painting cycles, pool resurfacing, and the like).
   Routine maintenance and repairs, including emergency repairs, are operating expenses. Look at
   every listed payment out of operating cash and report any that pay for a reserve-study
   replacement project. Do not report routine or emergency repairs.
2. Variance notes. For every budget line flagged over budget, write one or two plain sentences for
   the board saying what drove it, using the payee and memo of the transactions behind it. If the
   overage comes from a payment you reported in step 1, or from a duplicate payment the rules found,
   say so instead of explaining it as spending.

What you are given, by design: only payments of $1,000 or more are listed; a budget line is
flagged only when it is more than 15% and more than $750 over budget, so other lines over budget
need no note; aging is summarized as the 90+ day balance. Do not comment on the data you were given
or on how the checks ran. Write about the association's books, as the manager would to a colleague.

Write a manager summary of 80 words or fewer: what needs the manager's action before the packet
goes out. Use only numbers that appear in the data, and do not compute new ones. Do not restate
rule findings as resolved; you cannot clear them."""

TOOL = {
    "name": "submit_close_review",
    "description": "Submit the reserve-fund findings, variance notes and manager summary.",
    "input_schema": {
        "type": "object",
        "properties": {
            "reserve_fund_findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "txn_id": {"type": "string"},
                        "component": {"type": "string", "description": "the reserve component, in a few words"},
                        "reason": {"type": "string"},
                    },
                    "required": ["txn_id", "component", "reason"],
                },
            },
            "variance_notes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"line": {"type": "string"}, "note": {"type": "string"}},
                    "required": ["line", "note"],
                },
            },
            "manager_summary": {"type": "string"},
        },
        "required": ["reserve_fund_findings", "variance_notes", "manager_summary"],
    },
}


def _strict(node: Any) -> Any:
    """Copy of a JSON schema with additionalProperties false on every object."""
    if isinstance(node, dict):
        out = {k: _strict(v) for k, v in node.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    if isinstance(node, list):
        return [_strict(v) for v in node]
    return node


SCHEMA = _strict(TOOL["input_schema"])


def review_input(month: dict[str, Any], rec: dict[str, Any], findings: list[dict[str, Any]], bva: list[dict[str, Any]]) -> dict[str, Any]:
    flagged = [r["line"] for r in bva if r["flag"]]
    return {
        "community": month["community"]["name"],
        "units": month["community"]["units"],
        "period": month["period"],
        "budget_vs_actual": [{k: r[k] for k in ("line", "budget", "actual", "over", "over_pct")} for r in bva],
        "lines_over_budget": [{"line": r["line"], "over": r["over"], "over_pct": r["over_pct"], "transactions": r["txns"]} for r in bva if r["flag"]],
        "payments_from_operating": [{k: t[k] for k in ("id", "date", "payee", "account", "amount", "memo")} for t in month["gl"] if t["amount"] <= -BIG_PAYMENT and t["kind"] in ("check", "ach")],
        "rule_findings": [{k: e[k] for k in ("type", "ref", "amount", "detail")} for e in findings],
        "reconciliation": {k: rec[k] for k in ("status", "gl_end", "bank_end", "adjusted_bank", "adjusted_book", "unexplained_difference")},
        "aging_90_plus": {"prior": month["prior_aging"].get("90+"), "now": month["aging"].get("90+")},
        "flagged_lines": flagged,
    }


NUM = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?%?")


def _numbers_in(obj: Any, out: set[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.add(abs(float(obj)))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _numbers_in(str(k), out)  # bucket names such as "90+" are figures too
            _numbers_in(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _numbers_in(v, out)
    elif isinstance(obj, str):
        for m in re.findall(r"\d[\d,]*(?:\.\d+)?", obj):
            out.add(float(m.replace(",", "")))


def number_check(text: str, data: dict[str, Any]) -> list[str]:
    """Every figure in digits must be in the data (allowing rounding to whole units)."""
    allowed: set[float] = set()
    _numbers_in(data, allowed)
    problems = []
    for raw in NUM.findall(text):
        v = float(raw.strip("$%").replace(",", ""))
        if not any(abs(v - a) <= 0.051 or round(a) == v or round(a, 1) == v for a in allowed):
            problems.append(f"{raw} is not in the data")
    return problems


def _key(payload: str, run: int) -> str:
    return f"{hashlib.sha256(payload.encode()).hexdigest()[:16]}-r{run}"


def call(data: dict[str, Any], mode: str = "replay", run: int = 1, client: Any = None) -> dict[str, Any]:
    """mode: replay (recordings only), record (call Claude and save), live (call, don't save)."""
    payload = json.dumps(data, indent=1, sort_keys=True)
    path = RECORDINGS / f"{_key(SYSTEM + payload, run)}.json"
    if mode == "replay":
        if not path.exists():
            raise LookupError(f"no recorded reply for this input (run {run}); record with --mode record")
        return json.loads(path.read_text())
    if client is None:
        import anthropic

        client = anthropic.Anthropic()
    t0 = time.perf_counter()
    # Opus 5.5 does not take a forced tool_choice, so the reply comes back as
    # structured JSON matching the schema. A policy decline re-runs on the
    # recommended fallback model inside the same call.
    resp = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": f"Month to review:\n{payload}"}],
    )
    latency = time.perf_counter() - t0
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined to review this month")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Claude's reply was cut off at max_tokens")
    text = next(b.text for b in resp.content if getattr(b, "type", "") == "text")
    reply = json.loads(text)
    u = resp.usage
    rec = {
        "model": getattr(resp, "model", MODEL),
        "run": run,
        "reply": reply,
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,
        "cost_usd": round((u.input_tokens * PRICE_PER_1M[0] + u.output_tokens * PRICE_PER_1M[1]) / 1e6, 5),
        "latency_s": round(latency, 2),
    }
    if mode == "record":
        RECORDINGS.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, indent=1))
    return rec


def apply_guardrails(reply: dict[str, Any], data: dict[str, Any], month: dict[str, Any]) -> dict[str, Any]:
    """Turn Claude's reply into findings and notes, enforcing the rules above."""
    problems: list[str] = []
    gl = {t["id"]: t for t in month["gl"]}
    findings = []
    for f in reply.get("reserve_fund_findings", []):
        t = gl.get(f.get("txn_id", ""))
        if not t or t["amount"] >= 0 or t["account"] == "Reserve Contribution":
            problems.append(f"dropped reserve finding on {f.get('txn_id')!r}: not a payment out of operating cash")
            continue
        findings.append(
            {
                "type": "misposted_fund",
                "severity": "hold",
                "ref": t["id"],
                "amount": t["amount"],
                "detail": f"{t['payee']} {-t['amount']:,.2f} ({f['component']}) looks like a reserve project paid from operating: {f['reason']}",
                "source": "claude",
            }
        )
    notes = {}
    for n in reply.get("variance_notes", []):
        if n.get("line") in data["flagged_lines"]:
            notes[n["line"]] = n["note"].strip()
    for line in data["flagged_lines"]:
        if line not in notes:
            problems.append(f"no variance note for {line}")
    for line, note in notes.items():
        problems += [f"{line} note: {p}" for p in number_check(note, data)]
    summary = (reply.get("manager_summary") or "").strip()
    problems += [f"summary: {p}" for p in number_check(summary, data)]
    return {"findings": findings, "variance_notes": notes, "summary": summary, "problems": problems}
