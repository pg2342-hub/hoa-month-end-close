# hoa-month-end-close

[![ci](https://github.com/pg2342-hub/hoa-month-end-close/actions/workflows/ci.yml/badge.svg)](https://github.com/pg2342-hub/hoa-month-end-close/actions/workflows/ci.yml)

Demo page: https://pranavgudise.dev/hoa-month-end-close/

A background agent that closes a community association's (HOA's) books each month. It reads the ledger from a legacy accounting system's report export or from QuickBooks Online, reconciles operating cash to the bank, checks for money problems, and drafts the board packet with variance notes. A community manager approves every packet before the board sees it.

## What it does

1. **Read the books.** Two connectors produce the same transactions:
   - `legacy_export.py` reads a printed "General Ledger Detail" report saved as CSV, which is the only way out of many association-accounting systems that have no API. It handles repeated page headers, memos wrapped onto continuation rows, subtotal rows and two-digit years. It rebuilds each transaction by joining the cash line to its offset line by journal number, and fails loudly if any account's lines do not add up to the printed total.
   - `qbo.py` reads QuickBooks Online through the Accounting API v3: OAuth 2.0 refresh, `query` with STARTPOSITION/MAXRESULTS paging, retries on 429 and 5xx, and Fault errors raised with Intuit's message. Purchases, deposits and transfers on the operating bank account map into the same shape. `seed` loads a synthetic month into a sandbox company (idempotent, tagged in each private note). Raw responses are recorded to `recordings/qbo/` with the company id removed, and replay in CI.
2. **Reconcile** (`reconcile.py`). Matches checks by number, and deposits and electronic payments by amount within a few days. Carries last month's outstanding checks. Reports deposits in transit, outstanding checks, bank items missing from the books, checks booked at the wrong amount, and any unexplained difference.
3. **Rules** (`rules.py`). Duplicate payments (same vendor and invoice), vendors not on the approved list, a missed reserve transfer, budget lines over by more than 15% and $750, and a rise of more than 25% and $1,000 in owner balances over 90 days. Rules are guardrails: nothing later can clear one.
4. **Claude review** (`agent.py`). Claude does the two things rules cannot. It reads the memo on each payment over $1,000 to find reserve-study projects (a roof, a repaving) paid from operating cash instead of the reserve fund, and it writes the board's variance note for each over-budget line from the transactions behind it. Code then drops any finding that does not name a real operating payment, requires a note for every flagged line, and holds the packet if a note or the summary contains a figure that is not in the data.
5. **Decide and draft** (`close.py`, `packet.py`). HOLD if any money problem is open, otherwise READY. The packet draft has the reconciliation, budget against actual, variance notes, owner aging and the manager's to-do list.

## Eval

24 labeled community-months (six made-up communities, August to November 2026). The answer key in `data/books/labels.json` comes from what `synth.py` planted, not from the pipeline. Each month is one [golive-gate](https://pypi.org/project/golive-gate/) case with seven checks; two are critical (reconciliation correct, every planted money problem found). The gate: 23 of 24 pass every check, zero critical errors, on every run. Claude runs three times. Two months plant a reserve project paid from operating cash; large emergency repairs in other months are decoys that must not be flagged.

| Setup | Command |
|---|---|
| Balance check only (GL cash equals bank) | `hmec eval --setup balance_only` |
| Reconciliation and rules, template notes | `hmec eval --setup rules` |
| Rules and Claude review | `hmec eval --setup claude --runs 3` |

The demo page shows the recorded results.

## Run it

```bash
pip install -e ".[dev]"
hmec close data/books/harbor-point/2026-10 --setup rules   # packet draft
hmec eval --setup rules
pytest -q

# Claude (replays recordings/claude by default; record needs a key)
pip install -e ".[claude]"; export ANTHROPIC_API_KEY=...
hmec eval --setup claude --runs 3 --mode record

# QuickBooks Online sandbox
export QBO_CLIENT_ID=... QBO_CLIENT_SECRET=... QBO_REFRESH_TOKEN=... QBO_REALM_ID=...
hmec qbo-seed data/books/willow-creek/2026-10
hmec qbo-pull data/books/willow-creek/2026-10 --record
hmec close data/books/willow-creek/2026-10 --source qbo-replay
```

The manual `record` workflow runs both live steps with repository secrets, then rebuilds the demo page.

## Data

Everything is synthetic: communities, vendors, owners, amounts and memos. The GL Detail layout is modeled on how printed association-accounting reports look, not on any vendor's format. The QuickBooks path uses an Intuit sandbox company seeded with the same synthetic month. On that path the bank statement and owner aging still come from files, as they would in practice.

## Limits

- One operating account per community; the reserve account is not reconciled here.
- On the QuickBooks path the opening balance is the account's current balance less the month's activity, which holds for the seeded sandbox. A live company file should read it from a balance-sheet report as of the day before the period.
- Variance thresholds and the approved-vendor list are per-community settings a manager would confirm during onboarding.
