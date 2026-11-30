"""QuickBooks Online connector (Accounting API v3).

``pull`` reads one month of operating-cash activity (Purchase, Deposit, Transfer) and maps
it into the close's transaction shape, so the same reconciliation, rules and Claude
review run on a QuickBooks company file as on a legacy report export.

``seed`` loads a synthetic community-month into a QuickBooks sandbox company so the pull
has something real to read. It is idempotent: each seeded transaction carries a tag in
its private note, and anything already tagged is skipped.

Auth is OAuth 2.0 with a refresh token (QBO_CLIENT_ID, QBO_CLIENT_SECRET,
QBO_REFRESH_TOKEN, QBO_REALM_ID). Requests retry 429 and 5xx with backoff. Raw API
responses can be recorded to recordings/qbo/ and replayed, so CI and the demo page run
without credentials. Tokens and the realm id are never written to disk.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SANDBOX = "https://sandbox-quickbooks.api.intuit.com"
MINOR_VERSION = "75"
PAGE = 100
RECORDINGS = Path(__file__).resolve().parent.parent / "recordings" / "qbo"
TAG = re.compile(r"\[hmec ([A-Z0-9-]+)\]")

OPERATING = "{prefix} Operating Cash"
RESERVE = "{prefix} Reserve Cash"
INCOME = {"Assessment Income", "Late Fees", "Interest Income"}

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


class QBOError(RuntimeError):
    pass


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


class Client:
    def __init__(
        self,
        realm_id: str,
        access_token: str = "",
        base: str = SANDBOX,
        transport: Transport = _urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        record_to: Path | None = None,
    ) -> None:
        self.realm_id = realm_id
        self.access_token = access_token
        self.base = base
        self.transport = transport
        self.sleep = sleep
        self.record_to = record_to
        self.calls = 0

    @classmethod
    def from_env(cls, record_to: Path | None = None) -> Client:
        missing = [k for k in ("QBO_CLIENT_ID", "QBO_CLIENT_SECRET", "QBO_REFRESH_TOKEN", "QBO_REALM_ID") if not os.environ.get(k)]
        if missing:
            raise QBOError(f"missing environment variables: {', '.join(missing)}")
        token, rotated = refresh(os.environ["QBO_CLIENT_ID"], os.environ["QBO_CLIENT_SECRET"], os.environ["QBO_REFRESH_TOKEN"])
        if rotated:
            print("note: Intuit issued a new refresh token; update the QBO_REFRESH_TOKEN secret before the next run")
        return cls(os.environ["QBO_REALM_ID"], token, record_to=record_to)

    def request(self, method: str, path: str, params: dict[str, str] | None = None, body: dict | None = None, label: str = "") -> dict[str, Any]:
        q = {"minorversion": MINOR_VERSION, **(params or {})}
        url = f"{self.base}/v3/company/{self.realm_id}/{path}?{urllib.parse.urlencode(q)}"
        headers = {"Authorization": f"Bearer {self.access_token}", "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        delay = 1.0
        for attempt in range(6):  # noqa: B007
            self.calls += 1
            status, rh, raw = self.transport(method, url, headers, data)
            if status == 429 or status >= 500:
                wait = float(rh.get("Retry-After") or delay)
                self.sleep(wait)
                delay = min(delay * 2, 30)
                continue
            payload = json.loads(raw or b"{}")
            if status >= 400 or "Fault" in payload:
                errs = (payload.get("Fault") or {}).get("Error") or [{}]
                raise QBOError(f"{method} {path}: HTTP {status}: {errs[0].get('Message', '')} {errs[0].get('Detail', '')}".strip())
            if self.record_to is not None and label:
                self.record_to.mkdir(parents=True, exist_ok=True)
                (self.record_to / f"{label}.json").write_text(json.dumps(_redact(payload, self.realm_id), indent=1))
            return payload
        raise QBOError(f"{method} {path}: still throttled after {attempt + 1} attempts")

    def query(self, entity: str, where: str = "", label: str = "") -> list[dict[str, Any]]:
        out, start, page = [], 1, 0
        while True:
            sql = f"select * from {entity}{' where ' + where if where else ''} STARTPOSITION {start} MAXRESULTS {PAGE}"
            page += 1
            resp = self.request("GET", "query", {"query": sql}, label=f"{label}-p{page}" if label else "")
            rows = resp.get("QueryResponse", {}).get(entity, [])
            out += rows
            if len(rows) < PAGE:
                return out
            start += PAGE

    def create(self, entity: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", entity.lower(), body=body)[entity]


def refresh(client_id: str, client_secret: str, refresh_token: str, transport: Transport = _urllib_transport) -> tuple[str, bool]:
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh_token}).encode()
    status, _, raw = transport("POST", TOKEN_URL, {"Authorization": f"Basic {basic}", "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}, body)
    payload = json.loads(raw or b"{}")
    if status != 200:
        raise QBOError(f"token refresh failed: HTTP {status} {payload.get('error', '')}")
    return payload["access_token"], payload.get("refresh_token", refresh_token) != refresh_token


def _redact(obj: Any, realm: str) -> Any:
    if isinstance(obj, dict):
        return {k: _redact(v, realm) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v, realm) for v in obj]
    if isinstance(obj, str) and realm and realm in obj:
        return obj.replace(realm, "REALM")
    return obj


class Replay:
    """A transport that serves recorded query responses (read-only)."""

    def __init__(self, folder: Path = RECORDINGS) -> None:
        self.folder = folder

    def client(self) -> Client:
        return Client("REALM", transport=self._serve, base="replay://")

    def _serve(self, method, url, headers, body):
        raise AssertionError("Replay serves pull() through recorded pages only")

    def pages(self, label: str) -> list[dict[str, Any]]:
        files = sorted(self.folder.glob(f"{label}-p*.json"), key=lambda p: int(p.stem.rsplit("-p", 1)[1]))
        if not files:
            raise LookupError(f"no recorded QuickBooks responses for {label}")
        return [json.loads(p.read_text()) for p in files]


def _one(c: Client, entity: str, field: str, value: str) -> dict[str, Any] | None:
    v = value.replace("'", "\\'")
    rows = c.query(entity, f"{field} = '{v}'")
    return rows[0] if rows else None


def _ensure_account(c: Client, name: str, acct_type: str, cache: dict, opening: float | None = None, opening_date: str = "") -> dict:
    if name in cache:
        return cache[name]
    acct = _one(c, "Account", "Name", name)
    if acct is None:
        body: dict[str, Any] = {"Name": name, "AccountType": acct_type}
        if opening is not None:
            body.update({"OpeningBalance": opening, "OpeningBalanceDate": opening_date})
        acct = c.create("Account", body)
    cache[name] = acct
    return acct


def _ensure_vendor(c: Client, name: str, cache: dict) -> dict:
    if name not in cache:
        cache[name] = _one(c, "Vendor", "DisplayName", name) or c.create("Vendor", {"DisplayName": name})
    return cache[name]


def seed(c: Client, month: dict[str, Any], prefix: str) -> dict[str, int]:
    """Create one community-month's operating-cash activity in the sandbox."""
    y, m = month["period"].split("-")
    accts: dict[str, dict] = {}
    vendors: dict[str, dict] = {}
    from datetime import date, timedelta

    day_before = (date(int(y), int(m), 1) - timedelta(days=1)).isoformat()
    op = _ensure_account(c, OPERATING.format(prefix=prefix), "Bank", accts, opening=month["opening_gl"], opening_date=day_before)
    rv = _ensure_account(c, RESERVE.format(prefix=prefix), "Bank", accts)
    done = set()
    for entity in ("Purchase", "Deposit", "Transfer"):
        for row in c.query(entity, f"TxnDate >= '{y}-{m}-01'"):
            found = TAG.search(row.get("PrivateNote", ""))
            if found:
                done.add(found.group(1))
    made = {"Purchase": 0, "Deposit": 0, "Transfer": 0, "skipped": 0}
    for t in month["gl"]:
        if t["id"] in done:
            made["skipped"] += 1
            continue
        note = f"{t['memo']} [hmec {t['id']}]".strip()
        line_desc = f"Inv {t['invoice']}" if t.get("invoice") else t["memo"][:100]
        if t["kind"] == "transfer":
            c.create("Transfer", {"FromAccountRef": {"value": op["Id"]}, "ToAccountRef": {"value": rv["Id"]}, "Amount": -t["amount"], "TxnDate": t["date"], "PrivateNote": note})
            made["Transfer"] += 1
        elif t["amount"] > 0:
            inc = _ensure_account(c, t["account"], "Income" if t["account"] != "Interest Income" else "Other Income", accts)
            c.create(
                "Deposit",
                {
                    "DepositToAccountRef": {"value": op["Id"]},
                    "TxnDate": t["date"],
                    "PrivateNote": note,
                    "Line": [{"Amount": t["amount"], "DetailType": "DepositLineDetail", "Description": line_desc, "DepositLineDetail": {"AccountRef": {"value": inc["Id"]}}}],
                },
            )
            made["Deposit"] += 1
        else:
            exp = _ensure_account(c, t["account"], "Expense", accts)
            vend = _ensure_vendor(c, t["payee"], vendors)
            body = {
                "PaymentType": "Check" if t["kind"] == "check" else "Cash",
                "AccountRef": {"value": op["Id"]},
                "EntityRef": {"value": vend["Id"], "type": "Vendor"},
                "TxnDate": t["date"],
                "PrivateNote": note,
                "Line": [{"Amount": -t["amount"], "DetailType": "AccountBasedExpenseLineDetail", "Description": line_desc, "AccountBasedExpenseLineDetail": {"AccountRef": {"value": exp["Id"]}}}],
            }
            if t["ref"]:
                body["DocNumber"] = t["ref"]
            c.create("Purchase", body)
            made["Purchase"] += 1
    return made


def _memo(note: str) -> tuple[str, str]:
    found = TAG.search(note or "")
    tag = found.group(1) if found else ""
    return TAG.sub("", note or "").strip(), tag


def _invoice(desc: str) -> str:
    mm = re.match(r"Inv (\S+)", desc or "")
    return mm.group(1) if mm else ""


def map_rows(purchases: list[dict], deposits: list[dict], transfers: list[dict], op_id: str) -> list[dict[str, Any]]:
    """Map QuickBooks entities on the operating bank account into close transactions."""
    gl = []
    for p in purchases:
        if (p.get("AccountRef") or {}).get("value") != op_id:
            continue
        lines = [ln for ln in p.get("Line", []) if ln.get("DetailType") == "AccountBasedExpenseLineDetail"]
        if len(lines) != 1:
            raise QBOError(f"Purchase {p.get('Id')}: expected one expense line, found {len(lines)}")
        account = lines[0]["AccountBasedExpenseLineDetail"]["AccountRef"].get("name", "")
        memo, tag = _memo(p.get("PrivateNote", ""))
        kind = "check" if p.get("PaymentType") == "Check" else ("journal" if account == "Bank Charges" else "ach")
        gl.append(
            {
                "id": tag or f"QBO-Purchase-{p['Id']}",
                "date": p["TxnDate"],
                "kind": kind,
                "ref": p.get("DocNumber", "") if kind == "check" else "",
                "payee": (p.get("EntityRef") or {}).get("name", ""),
                "account": account,
                "amount": -round(float(p["TotalAmt"]), 2),
                "memo": memo,
                "invoice": _invoice(lines[0].get("Description", "")),
            }
        )
    for d in deposits:
        if (d.get("DepositToAccountRef") or {}).get("value") != op_id:
            continue
        lines = [ln for ln in d.get("Line", []) if ln.get("DetailType") == "DepositLineDetail"]
        if len(lines) != 1:
            raise QBOError(f"Deposit {d.get('Id')}: expected one deposit line, found {len(lines)}")
        account = lines[0]["DepositLineDetail"]["AccountRef"].get("name", "")
        memo, tag = _memo(d.get("PrivateNote", ""))
        interest = account == "Interest Income"
        gl.append(
            {
                "id": tag or f"QBO-Deposit-{d['Id']}",
                "date": d["TxnDate"],
                "kind": "journal" if interest else "deposit",
                "ref": "",
                "payee": "First Community Bank" if interest else "Lockbox deposit",
                "account": account,
                "amount": round(float(d["TotalAmt"]), 2),
                "memo": memo,
                "invoice": "",
            }
        )
    for t in transfers:
        frm, to = (t.get("FromAccountRef") or {}).get("value"), (t.get("ToAccountRef") or {}).get("value")
        if op_id not in (frm, to):
            continue
        memo, tag = _memo(t.get("PrivateNote", ""))
        sign = -1 if frm == op_id else 1
        gl.append(
            {
                "id": tag or f"QBO-Transfer-{t['Id']}",
                "date": t["TxnDate"],
                "kind": "transfer",
                "ref": "",
                "payee": "Transfer to reserve account" if sign < 0 else "Transfer from reserve account",
                "account": "Reserve Contribution",
                "amount": sign * round(float(t["Amount"]), 2),
                "memo": memo,
                "invoice": "",
            }
        )
    gl.sort(key=lambda t: (t["date"], t["id"]))
    return gl


def pull(c: Client | None, period: str, prefix: str, replay: Replay | None = None) -> dict[str, Any]:
    """One month of operating-cash activity plus the account's balances, from QuickBooks."""
    import calendar

    y, m = map(int, period.split("-"))
    start, end = f"{y}-{m:02d}-01", f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    where = f"TxnDate >= '{start}' AND TxnDate <= '{end}'"
    name = OPERATING.format(prefix=prefix)
    if replay is not None:

        def rows(entity, label):
            out = []
            for page in replay.pages(label):
                out += page.get("QueryResponse", {}).get(entity, [])
            return out

        acct = rows("Account", "account")
        purchases, deposits, transfers = rows("Purchase", "purchase"), rows("Deposit", "deposit"), rows("Transfer", "transfer")
    else:
        assert c is not None
        acct = c.query("Account", f"Name = '{name}'", label="account")
        purchases = c.query("Purchase", where, label="purchase")
        deposits = c.query("Deposit", where, label="deposit")
        transfers = c.query("Transfer", where, label="transfer")
    if not acct:
        raise QBOError(f"no bank account named {name!r} in this company")
    op = acct[0]
    gl = map_rows(purchases, deposits, transfers, op["Id"])
    current = round(float(op.get("CurrentBalance", 0.0)), 2)
    # The sandbox holds only the seeded month, so the opening balance is the current
    # balance less this month's activity. On a live company file, read it from a
    # balance-sheet report as of the day before the period instead.
    opening = round(current - sum(t["amount"] for t in gl), 2)
    return {"gl": gl, "opening_gl": opening, "current_balance": current, "account": name}


def load_qbo(folder: Path, client: Client | None = None, replay: Replay | None = None, prefix: str = "") -> dict[str, Any]:
    """The same month as sources.load_export, but with the ledger read from QuickBooks."""
    from .sources import load_export

    month = load_export(folder)  # setup, bank statement and aging still come from files
    prefix = prefix or month["community"]["name"].split()[0]
    q = pull(client, month["period"], prefix, replay=replay)
    month.update({"gl": q["gl"], "opening_gl": q["opening_gl"], "source": "quickbooks_online"})
    return month
