"""Build docs/index.html from results/*.json (run the evals first).

python scripts/build_demo.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hmec import packet  # noqa: E402
from hmec.close import close  # noqa: E402
from hmec.evals import BOOKS  # noqa: E402
from hmec.sources import load_export  # noqa: E402

REPO = "hoa-month-end-close"
RES = ROOT / "results"
LABELS = json.loads((BOOKS / "labels.json").read_text())
SETUPS = [
    ("balance_only", "Balance check only", "Books close when GL cash equals the bank balance"),
    ("rules", "Reconciliation + rules", "Bank rec, duplicate, vendor, reserve and variance rules; template notes"),
    ("claude", "Rules + Claude review", "Adds Claude: reserve-fund review and variance notes, under guardrails"),
]
NICE = {
    "duplicate_payment": "Duplicate payment",
    "misposted_fund": "Reserve project paid from operating",
    "unapproved_vendor": "Unapproved vendor",
    "transposition": "Check booked at the wrong amount",
    "reserve_transfer_missing": "Reserve transfer missing",
    "unrecorded_bank_item": "Bank item not in the books",
    "delinquency_rise": "Rise in 90+ day balances",
    "budget_variance": "Over budget",
    "balance_mismatch": "Cash does not match the bank",
    "not_on_bank_statement": "Booked item not on the bank statement",
}


def money(x: float) -> str:
    return f"${abs(x):,.2f}" if x >= 0 else f"-${abs(x):,.2f}"


def load(setup):
    p = RES / f"{setup}.json"
    if not p.exists():
        return None
    data = json.loads(p.read_text())
    bad = [c["case"] for c in data["cases"] if c.get("error")]
    if bad:
        raise SystemExit(f"{p.name} has {len(bad)} cases that raised errors; fix and re-run before building the page")
    return data


def case_status(res, cid):
    rows = [r for r in res["cases"] if r["case"] == cid]
    if any(r["critical"] for r in rows):
        return "crit", rows
    if all(r["passed"] for r in rows):
        return "pass", rows
    return "fail", rows


def planted(cid):
    lab = LABELS[cid]
    items = [NICE[e["type"]] for e in lab["exceptions"]]
    items += [f"{ln} over budget" for ln in lab["variance_lines"] if not any(e["type"] in ("misposted_fund", "duplicate_payment") for e in lab["exceptions"])]
    return items or ["Nothing planted (timing items only)"]


def community_name(cid):
    return json.loads((BOOKS / cid / "setup.json").read_text())["community"]["name"]


def verdict_rows(results):
    out = []
    for key, name, desc in SETUPS:
        res = results.get(key)
        if not res:
            continue
        cells, passed_all, crit_cases = [], 0, 0
        for i, cid in enumerate(sorted(LABELS), 1):
            st, _ = case_status(res, cid)
            passed_all += st == "pass"
            crit_cases += st == "crit"
            word = {"pass": "passed", "fail": "failed", "crit": "failed with a critical error"}[st]
            cells.append(f'<a class="cell {st}" href="#case-{i}" data-case="{i}" aria-label="{escape(name)}, {escape(cid)} {word}"></a>')
        runs = res["runs"]
        run_txt = "on all 3 runs" if len(runs) == 3 else "(one run, no model)"
        go = res["decision"] == "go"
        out.append(
            f"""<div class="vrow"><div class="vwho"><b>{escape(name)}</b><span>{escape(desc)}</span></div>
<div class="strip" role="group" aria-label="{escape(name)}: every community-month">{"".join(cells)}</div>
<div class="vscore"><b>{passed_all}</b><span>of 24 {run_txt}<br>{crit_cases} with a critical error</span></div>
<span class="gate {"go" if go else "nogo"}">{"GO" if go else "NO-GO"}</span></div>"""
        )
    return "\n".join(out)


def bridge_svg(rec):
    """Bank balance to adjusted bank balance, drawn to scale against the book balance."""
    steps = [
        ("Bank balance", rec["bank_end"], "base"),
        ("Deposits in transit", rec["dit_total"], "step"),
        ("Outstanding checks", rec["outstanding_total"], "step"),
        ("Adjusted bank", rec["adjusted_bank"], "base"),
        ("Book balance", rec["gl_end"], "base"),
    ]
    if abs(rec["entries_needed_total"]) >= 0.01:
        steps.insert(4, ("Entries the books need", rec["entries_needed_total"], "need"))
    lo = min(rec["bank_end"], rec["adjusted_bank"], rec["gl_end"]) * 0.97
    hi = max(rec["bank_end"] + max(rec["dit_total"], 0), rec["adjusted_bank"], rec["gl_end"]) * 1.01
    W, H, top, bot, left = 720, 300, 24, 250, 8
    bw = (W - left * 2) / len(steps)
    y = lambda v: bot - (v - lo) / (hi - lo) * (bot - top)  # noqa: E731
    parts, run = [], 0.0
    for i, (label, val, kind) in enumerate(steps):
        x = left + i * bw + 10
        w = bw - 20
        if kind == "base":
            y0, y1 = y(val), bot
            run = val
            fill = "var(--ink)" if label != "Book balance" else "var(--green)"
            txt = money(val)
        else:
            a, b = run, run + val
            y0, y1 = min(y(a), y(b)), max(y(a), y(b))
            run = b
            fill = "var(--green-wash)" if kind == "step" else "#fbfaf6"
            txt = ("+" if val >= 0 else "") + money(val)
        h = max(y1 - y0, 2)
        stroke = ' stroke="var(--ink)" stroke-dasharray="4 3"' if kind == "need" else (' stroke="var(--green)"' if kind == "step" else "")
        parts.append(f'<rect x="{x:.1f}" y="{y0:.1f}" width="{w:.1f}" height="{h:.1f}" rx="4" fill="{fill}"{stroke}/>')
        parts.append(f'<text x="{x + w / 2:.1f}" y="{y0 - 7:.1f}" text-anchor="middle" class="bv">{txt}</text>')
        parts.append(f'<text x="{x + w / 2:.1f}" y="{bot + 18}" text-anchor="middle" class="bl">{escape(label)}</text>')
    axis = f'<line x1="{left}" y1="{bot}" x2="{W - left}" y2="{bot}" stroke="var(--rule)"/>'
    note = f'<text x="{W - left}" y="{H - 4}" text-anchor="end" class="bl">Bars start at {money(lo)}, not zero, so the reconciling items are visible</text>'
    return f'<svg class="bridge" viewBox="0 0 {W} {H}" role="img" aria-label="Reconciliation bridge from bank balance to book balance">{axis}{"".join(parts)}{note}</svg>'


def main() -> None:
    results = {k: load(k) for k, _, _ in SETUPS}
    claude = results["claude"]
    if not claude:
        sys.exit("results/claude.json is missing: record the Claude runs first (record workflow)")
    rules = results["rules"]
    gate_rule = "23 of 24 community-months pass every check, zero critical errors, on every run"

    # Featured month: the reserve project paid from operating, which only the Claude step catches.
    fid = "harbor-point/2026-10"
    fmonth = load_export(BOOKS / fid)
    frules = close(fmonth, "rules")
    fcl = next(r for r in claude["cases"] if r["case"] == fid and r["run"] == 1)
    frule_row = next(r for r in rules["cases"] if r["case"] == fid)
    featured_holds = "".join(f"<li><b>{escape(NICE.get(f['type'], f['type']))}.</b> {escape(f['detail'])}</li>" for f in fcl["findings"] if f["type"] not in ("budget_variance", "delinquency_rise"))
    fnotes = "".join(f"<li><b>{escape(k)}.</b> {escape(v)}</li>" for k, v in fcl["variance_notes"].items())
    frnotes = "".join(f"<li><b>{escape(k)}.</b> {escape(v)}</li>" for k, v in frule_row["variance_notes"].items())

    # Every case table
    rows = []
    for i, cid in enumerate(sorted(LABELS), 1):
        st, crs = case_status(claude, cid)
        rst, _ = case_status(rules, cid)
        lab = LABELS[cid]
        r1 = crs[0]
        finds = [f for f in r1["findings"] if f["type"] != "budget_variance"]
        found_txt = "; ".join(NICE.get(f["type"], f["type"]) for f in finds) or "No holds or notes"
        notes = "".join(f'<div class="ch"><b>{escape(k)}:</b> {escape(v)}</div>' for k, v in r1["variance_notes"].items())
        per_run = " ".join("pass" if r["passed"] else ("critical" if r["critical"] else "fail") for r in crs)
        fails = sorted({c for r in crs for c in r["failed"]})
        why = f'<div class="why">{escape(", ".join(fails))}</div>' if fails else ""
        verdict_cls = "ok" if st == "pass" else ("bad crit" if st == "crit" else "bad")
        rows.append(
            f"""<tr id="case-{i}" data-tier="{lab["decision"]}" data-ok="{st == "pass"}">
<td class="n">{i}</td><td class="tx"><b>{escape(community_name(cid).replace(" Association", ""))}</b><div class="ch">{cid.split("/")[1]}</div></td>
<td>{escape("; ".join(planted(cid)))}<div class="ch">Answer: {lab["decision"]}</div></td>
<td class="tx">{escape(found_txt)} <span class="tag">{r1["decision"]}</span>{notes}</td>
<td class="v {verdict_cls}">{"Pass" if st == "pass" else "Fail"}<div class="why">runs: {per_run}</div>{why}</td>
<td class="v {"ok" if rst == "pass" else "bad"}">{"Pass" if rst == "pass" else "Fail"}</td></tr>"""
        )
    n_hold = sum(1 for v in LABELS.values() if v["decision"] == "HOLD")

    qbo_path = RES / "qbo_willow-creek_2026-10.json"
    qbo_html = ""
    if qbo_path.exists():
        q = json.loads(qbo_path.read_text())
        e = close(load_export(BOOKS / "willow-creek/2026-10"), "rules")
        same = q["rec"] == e["rec"] and [(f["type"], f["ref"]) for f in q["findings"]] == [(f["type"], f["ref"]) for f in e["findings"]]
        qbo_html = f"""<h2 id="sources">Two sources, one close</h2>
<p class="point">The same month was loaded into a <b>QuickBooks Online sandbox company</b> through the Accounting API, pulled back out (Purchase, Deposit and Transfer queries, paged), and closed again. {"It produced the identical reconciliation and findings as the legacy export." if same else "The two sources did not agree; see results/."}</p>
<div class="scroll"><table class="t"><thead><tr><th>Source</th><th>How it is read</th><th>Book balance</th><th>Findings</th></tr></thead><tbody>
<tr><td>Legacy GL Detail export</td><td class="tx">Printed-report CSV: page headers, wrapped memos, subtotals; lines joined by journal number, totals checked</td><td class="n">{money(e["rec"]["gl_end"])}</td><td>{escape("; ".join(NICE[f["type"]] for f in e["findings"]))}</td></tr>
<tr><td>QuickBooks Online (sandbox)</td><td class="tx">OAuth 2.0 refresh, query API with paging, 429 retry; recorded responses replay in CI</td><td class="n">{money(q["rec"]["gl_end"])}</td><td>{escape("; ".join(NICE[f["type"]] for f in q["findings"]))}</td></tr>
</tbody></table></div>"""

    css = (ROOT / "scripts/layout.css").read_text()
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HOA month-end close agent</title>
<meta name="description" content="A background agent that closes an HOA community's books each month and drafts the board packet. Rules + Claude passed {sum(case_status(claude, c)[0] == "pass" for c in LABELS)} of 24 labeled community-months on all 3 runs.">
<style>
{css}
.strip{{grid-template-columns:repeat(24,minmax(0,1fr))}}
.bridge{{width:100%;height:auto;margin:8px 0 0}}
.bridge .bv{{font:500 12px var(--mono);fill:var(--ink)}}
.bridge .bl{{font:400 11px var(--sans);fill:var(--ink-2)}}
.pk{{border:1px solid var(--rule);border-radius:16px;background:#fbfaf6;padding:20px 22px;margin-top:16px}}
.pk h3{{margin:0 0 8px;font:400 20px/1.2 var(--serif)}}
.pk ul{{margin:0 0 12px;padding-left:18px;font-size:15px}}
.pk p{{margin:0 0 10px;font-size:15px}}
.two{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
@media (max-width:1000px){{.two{{grid-template-columns:1fr}}}}
@media (max-width:640px){{.bridgewrap{{overflow-x:auto}}.bridge{{min-width:600px}}}}
</style></head><body><main>
<div class="head">
<h1>HOA month-end close agent</h1>
<p class="lead">A background agent for a community association manager. Each month it reads the books (a legacy accounting system's report export, or QuickBooks Online through its API), reconciles operating cash to the bank, checks for money problems, and drafts the board packet with variance notes. The manager approves every packet before the board sees it.</p>
</div>
<section class="verdict" aria-labelledby="verdict-h">
<div class="vhead"><h2 id="verdict-h">Same 24 community-months, same gate</h2><p>Gate: <b>{gate_rule}</b></p></div>
{verdict_rows(results)}
<div class="legend"><span><i class="pass"></i>Passed</span><span><i class="fail"></i>Failed</span><span><i class="crit"></i>Critical error (missed a money problem or got the reconciliation wrong)</span><span>Each square is one community-month. Select one to read it.</span></div>
</section>
<div class="layout"><div class="content">
<h2 id="why">What it does</h2>
<p class="point">Six made-up communities, four months each. {n_hold} of the 24 months have a planted problem that must stop the packet: a vendor invoice paid twice, a roof or paving project paid from operating cash instead of the reserve fund, a bounced owner check the books never recorded, a check booked with two digits swapped, a missed reserve transfer, a payment to a vendor not on the approved list. The rest have only normal timing items (checks not yet cleared, a deposit in transit) and must not be held.</p>
<p class="note">Rules do the arithmetic and cannot be overruled. Claude does two things rules cannot: it reads each large payment's memo to spot a reserve-study project paid from operating, and it writes each over-budget line's note from the transactions behind it. Every figure Claude writes must appear in the data, or the packet is held. Mean cost {money(claude["mean_cost_usd"])} and {claude["mean_latency_s"]} s per month reviewed.</p>
{qbo_html}
<h2 id="month">One month, end to end</h2>
<p class="point"><b>{escape(community_name(fid))}, {fid.split("/")[1]}.</b> The books reconcile to the bank, so a balance check passes it. The rules flag Repairs &amp; Maintenance as over budget and stop there. Claude reads the memo on the largest payment and holds the packet.</p>
<div class="bridgewrap">{bridge_svg(frules["rec"])}</div>
<div class="two">
<div class="pk"><h3>Rules only</h3><p>Decision: <b>{frule_row["decision"]}</b></p><ul>{frnotes}</ul></div>
<div class="pk"><h3>Rules + Claude</h3><p>Decision: <b>{fcl["decision"]}</b></p><ul>{featured_holds}{fnotes}</ul><p>{escape(fcl["summary"])}</p></div>
</div>
<h2 id="cases-h">Every month</h2>
<div class="seg" role="radiogroup" aria-label="Filter months"><button type="button" role="radio" aria-checked="true" data-t="all">All&nbsp; <span>24</span></button><button type="button" role="radio" aria-checked="false" data-t="HOLD">Should hold&nbsp; <span>{n_hold}</span></button><button type="button" role="radio" aria-checked="false" data-t="READY">Should go out&nbsp; <span>{24 - n_hold}</span></button></div>
<div class="scroll"><table class="t" id="cases"><thead><tr><th>#</th><th>Community</th><th>Planted</th><th>Rules + Claude found (run 1)</th><th>Rules + Claude</th><th>Rules only</th></tr></thead><tbody>
{"".join(rows)}
</tbody></table></div>
<h2 id="checks">Checks</h2>
<div class="scroll"><table class="t"><thead><tr><th>Check</th><th>Critical</th></tr></thead><tbody>{"".join(f"<tr><td>{escape(c['text'])}</td><td>{'Yes' if c['critical'] else 'No'}</td></tr>" for c in claude["checks"])}</tbody></table></div>
</div>
<aside class="side" aria-label="About this build">
<nav aria-label="On this page"><a href="#why">What it does</a>{'<a href="#sources">Two sources, one close</a>' if qbo_html else ""}<a href="#month">One month, end to end</a><a href="#cases-h">Every month</a><a href="#checks">Checks</a></nav>
<div><h3>Data</h3><p>Communities, vendors, owners and amounts are synthetic, generated with the planted problems and an answer key (data/books/labels.json). The report layout is modeled on a printed GL Detail report, not any vendor's format. QuickBooks figures come from a sandbox company seeded with the same synthetic month. Claude replies are recorded from {claude["cases"][0].get("model") or "claude-opus-5-5"} runs and replayed here.</p></div>
<div><h3>Run it yourself</h3><p>Python 3.11+.</p><pre>pip install -e ".[dev]"
hmec close data/books/harbor-point/2026-10
hmec eval --setup claude --runs 3</pre></div>
<div><a class="pill" href="https://github.com/pg2342-hub/{REPO}">Code on GitHub</a></div>
</aside></div></main>
<script>
const seg=[...document.querySelectorAll('.seg button')];
seg.forEach(b=>b.addEventListener('click',()=>{{
 seg.forEach(x=>x.setAttribute('aria-checked',String(x===b)));
 const t=b.dataset.t;document.querySelectorAll('#cases tbody tr').forEach(r=>r.hidden=!(t==='all'||r.dataset.tier===t));
}}));
document.querySelectorAll('.cell').forEach(c=>c.addEventListener('click',()=>{{
 document.querySelectorAll('#cases tr.lit').forEach(r=>r.classList.remove('lit'));
 seg[0].click();
 const row=document.getElementById('case-'+c.dataset.case); row&&row.classList.add('lit');
}}));
</script></body></html>
"""
    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "index.html").write_text(page)
    (docs / ".nojekyll").write_text("")
    (docs / "packet-harbor-point-2026-10.md").write_text(packet.render(fmonth, {**close(fmonth, "rules"), **{k: fcl[k] for k in ("findings", "variance_notes", "summary", "problems", "decision")}}))
    subprocess.run([sys.executable, str(ROOT / "scripts/demo_chrome.py"), str(docs / "index.html"), "--repo", REPO], check=True)
    print("wrote docs/index.html")


if __name__ == "__main__":
    main()
