"""Command line: hmec synth | close | eval | qbo-seed | qbo-pull."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import packet, qbo
from .close import SETUPS, close
from .evals import BOOKS, run, summarize
from .sources import load_export
from .synth import write

RESULTS = Path(__file__).resolve().parent.parent / "results"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="hmec")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synth", help="write the synthetic books and labels")
    s.add_argument("--out", type=Path, default=BOOKS)
    c = sub.add_parser("close", help="close one community-month and print the packet draft")
    c.add_argument("folder", type=Path)
    c.add_argument("--setup", choices=SETUPS, default="claude")
    c.add_argument("--source", choices=["export", "qbo", "qbo-replay"], default="export")
    c.add_argument("--mode", choices=["replay", "record", "live"], default="replay")
    c.add_argument("--json", action="store_true")
    e = sub.add_parser("eval", help="run the 24-case eval for one setup")
    e.add_argument("--setup", choices=SETUPS, default="claude")
    e.add_argument("--runs", type=int, default=1)
    e.add_argument("--mode", choices=["replay", "record", "live"], default="replay")
    q = sub.add_parser("qbo-seed", help="load a community-month into a QuickBooks sandbox company")
    q.add_argument("folder", type=Path)
    q2 = sub.add_parser("qbo-pull", help="pull that month back from QuickBooks and record the responses")
    q2.add_argument("folder", type=Path)
    q2.add_argument("--record", action="store_true")
    a = p.parse_args(argv)

    if a.cmd == "synth":
        write(a.out)
        print(f"wrote {a.out}")
        return 0
    if a.cmd == "close":
        if a.source == "export":
            month = load_export(a.folder)
        elif a.source == "qbo":
            month = qbo.load_qbo(a.folder, client=qbo.Client.from_env())
        else:
            month = qbo.load_qbo(a.folder, replay=qbo.Replay())
        out = close(month, a.setup, mode=a.mode)
        print(json.dumps(out, indent=1) if a.json else packet.render(month, out))
        return 0
    if a.cmd == "eval":
        result, gate = run(a.setup, runs=a.runs, mode=a.mode)
        summary = summarize(a.setup, result, gate)
        RESULTS.mkdir(exist_ok=True)
        (RESULTS / f"{a.setup}.json").write_text(json.dumps(summary, indent=1))
        for r in summary["runs"]:
            print(f"{a.setup} run {r['run']}: {r['passed']} of {r['total']} passed, {r['critical']} critical failures")
        print(f"gate: {gate.decision.upper()}")
        errors = [c for c in summary["cases"] if c.get("error")]
        if errors:
            print(f"{len(errors)} cases raised errors, first: {errors[0]['error']}", file=sys.stderr)
            return 2
        return 0
    if a.cmd == "qbo-seed":
        month = load_export(a.folder)
        made = qbo.seed(qbo.Client.from_env(), month, prefix=month["community"]["name"].split()[0])
        print(json.dumps(made))
        return 0
    if a.cmd == "qbo-pull":
        client = qbo.Client.from_env(record_to=qbo.RECORDINGS if a.record else None)
        month = qbo.load_qbo(a.folder, client=client)
        print(f"pulled {len(month['gl'])} transactions in {client.calls} API calls; opening balance {month['opening_gl']:,.2f}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
