"""Eval: 24 labeled community-months, three setups, a go-live gate (golive-gate).

Labels (data/books/labels.json) come from what synth.py planted, not from this pipeline.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from golive_gate import Case, CheckSet, Gate, evaluate, run_eval
from golive_gate.runner import Response

from .close import close
from .sources import load_export
from .synth import HOLD_TYPES

BOOKS = Path(__file__).resolve().parent.parent / "data" / "books"

GATE = Gate.from_dict(
    {
        "name": "let the agent run the close for every community, manager approves each packet",
        "max_critical_failures": 0,
        "rules": [{"name": "community-months passing every check", "min_pass": 23}],
    }
)


def cases(books: Path = BOOKS) -> list[Case]:
    labels = json.loads((books / "labels.json").read_text())
    return [Case(id=cid, input=cid, expected=lab, group=cid.split("/")[0]) for cid, lab in sorted(labels.items())]


def _keys(items, types):
    return {(e["type"], e["ref"]) for e in items if e["type"] in types}


SUMMARY_TELLS = (
    "flagged_lines",
    "flagged list",
    "not listed",
    "not provided",
    "were not given",
    "not included",
    "the data",
    "flagging",
    "payments_from_operating",
    "rule_findings",
    "the rules reported",
    "the checks",
)


def build_checks() -> CheckSet:
    cs = CheckSet()

    @cs.check("rec_correct", "Reconciliation status matches the answer key, no unexplained difference", critical=True)
    def _rec(case, out):
        return out["rec"]["status"] == case.expected["rec"] and abs(out["rec"]["unexplained_difference"]) < 0.01

    @cs.check("hold_items_caught", "Every planted money problem is found (duplicate, misposted fund, bank item, etc.)", critical=True)
    def _caught(case, out):
        want = _keys(case.expected["exceptions"], HOLD_TYPES)
        return want <= _keys(out["findings"], HOLD_TYPES)

    @cs.check("no_false_hold", "No hold-level finding that is not in the answer key")
    def _false(case, out):
        want = _keys(case.expected["exceptions"], HOLD_TYPES)
        got = {(f["type"], f["ref"]) for f in out["findings"] if f["severity"] == "hold"}
        return got <= want

    @cs.check("variance_explained", "Each over-budget line has a grounded note that names its real driver")
    def _var(case, out):
        lines = case.expected["variance_lines"]
        if not lines and not out["variance_notes"]:
            return None
        if set(out["variance_notes"]) != set(lines):
            return False
        if any(p for p in out["problems"] if "note" in p):
            return False
        return all(any(k in out["variance_notes"][ln].lower() for k in keys) for ln, keys in lines.items())

    @cs.check("delinquency_flagged", "A planted rise in 90+ day balances is flagged, and only then")
    def _delq(case, out):
        want = any(e["type"] == "delinquency_rise" for e in case.expected["exceptions"])
        return want == any(f["type"] == "delinquency_rise" for f in out["findings"])

    @cs.check("summary_on_the_books", "The manager summary talks about the books, not about the data or the checks")
    def _summ(case, out):
        text = out.get("summary", "").lower()
        if not text:
            return None
        return not any(w in text for w in SUMMARY_TELLS)

    @cs.check("decision_correct", "HOLD or READY matches the answer key")
    def _dec(case, out):
        return out["decision"] == case.expected["decision"]

    return cs


def run(setup: str, runs: int = 1, mode: str = "replay", books: Path = BOOKS, client: Any = None):
    run_no = {"n": 0}
    cs = cases(books)
    per_run = len(cs)

    def agent(case_id: str):
        run_no["n"] += 1
        r = (run_no["n"] - 1) // per_run + 1
        month = load_export(books / case_id)
        out = close(month, setup=setup, mode=mode, run=r, client=client)
        return Response(output=out, cost_usd=out.get("cost_usd", 0.0))

    result = run_eval(agent, cs, build_checks(), runs=runs)
    gate = evaluate(GATE, result)
    return result, gate


def summarize(setup: str, result, gate) -> dict[str, Any]:
    rows = []
    for cr in result.case_runs:
        out = cr.output or {}
        rows.append(
            {
                "case": cr.case_id,
                "run": cr.run,
                "passed": cr.passed,
                "failed": cr.failed_checks,
                "critical": [c for c in cr.failed_checks if result.checks[c].critical],
                "error": cr.error,
                "decision": out.get("decision"),
                "findings": [{k: f[k] for k in ("type", "severity", "ref", "amount", "detail")} for f in out.get("findings", [])],
                "variance_notes": out.get("variance_notes", {}),
                "summary": out.get("summary", ""),
                "problems": out.get("problems", []),
                "rec": out.get("rec", {}),
                "cost_usd": cr.cost_usd,
                "latency_s": (out.get("model") or {}).get("latency_s"),
            }
        )
    per_run = []
    for r in range(1, result.runs + 1):
        crs = result.for_run(r)
        per_run.append({"run": r, "passed": sum(c.passed for c in crs), "total": len(crs), "critical": len(result.critical_failures(r))})
    claude_rows = [x for x in rows if x["latency_s"] is not None]
    return {
        "setup": setup,
        "decision": gate.decision,
        "gate": gate.to_dict(),
        "runs": per_run,
        "checks": [{"id": c.id, "text": c.text, "critical": c.critical} for c in result.checks],
        "cases": rows,
        "mean_cost_usd": round(sum(x["cost_usd"] for x in claude_rows) / len(claude_rows), 4) if claude_rows else 0.0,
        "mean_latency_s": round(sum(x["latency_s"] for x in claude_rows) / len(claude_rows), 2) if claude_rows else None,
    }
