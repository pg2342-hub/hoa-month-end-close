"""An in-memory stand-in for the QuickBooks Online API, for tests only.

It implements just what the connector uses: query with simple where clauses and
STARTPOSITION/MAXRESULTS paging, and create for Account, Vendor, Purchase, Deposit and
Transfer, filling in the reference names the real API returns. It can also return a 429
or a Fault on demand. It is not a model of QuickBooks beyond that.
"""

from __future__ import annotations

import json
import re
import urllib.parse


class FakeQBO:
    def __init__(self, throttle_first: int = 0):
        self.store: dict[str, list[dict]] = {k: [] for k in ("Account", "Vendor", "Purchase", "Deposit", "Transfer")}
        self.next_id = 100
        self.throttle_left = throttle_first
        self.requests = []

    def _id(self) -> str:
        self.next_id += 1
        return str(self.next_id)

    def _name(self, entity: str, id_: str) -> str:
        row = next(r for r in self.store[entity] if r["Id"] == id_)
        return row.get("Name") or row.get("DisplayName")

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url))
        if self.throttle_left:
            self.throttle_left -= 1
            return 429, {"Retry-After": "0"}, b"{}"
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.rsplit("/", 1)[1]
        params = dict(urllib.parse.parse_qsl(parsed.query))
        if method == "GET" and path == "query":
            return 200, {}, json.dumps({"QueryResponse": self._query(params["query"])}).encode()
        entity = {"account": "Account", "vendor": "Vendor", "purchase": "Purchase", "deposit": "Deposit", "transfer": "Transfer"}[path]
        obj = json.loads(body)
        if entity == "Account" and any(a["Name"] == obj["Name"] for a in self.store["Account"]):
            return 400, {}, json.dumps({"Fault": {"Error": [{"Message": "Duplicate Name Exists Error"}]}}).encode()
        obj["Id"] = self._id()
        if entity == "Account":
            obj["CurrentBalance"] = obj.get("OpeningBalance", 0.0)
        if entity == "Purchase":
            obj["TotalAmt"] = sum(ln["Amount"] for ln in obj["Line"])
            obj["AccountRef"]["name"] = self._name("Account", obj["AccountRef"]["value"])
            obj["EntityRef"]["name"] = self._name("Vendor", obj["EntityRef"]["value"])
            for ln in obj["Line"]:
                ref = ln["AccountBasedExpenseLineDetail"]["AccountRef"]
                ref["name"] = self._name("Account", ref["value"])
            self._bump(obj["AccountRef"]["value"], -obj["TotalAmt"])
        if entity == "Deposit":
            obj["TotalAmt"] = sum(ln["Amount"] for ln in obj["Line"])
            for ln in obj["Line"]:
                ref = ln["DepositLineDetail"]["AccountRef"]
                ref["name"] = self._name("Account", ref["value"])
            self._bump(obj["DepositToAccountRef"]["value"], obj["TotalAmt"])
        if entity == "Transfer":
            self._bump(obj["FromAccountRef"]["value"], -obj["Amount"])
            self._bump(obj["ToAccountRef"]["value"], obj["Amount"])
        self.store[entity].append(obj)
        return 200, {}, json.dumps({entity: obj}).encode()

    def _bump(self, acct_id, amt):
        a = next(r for r in self.store["Account"] if r["Id"] == acct_id)
        a["CurrentBalance"] = round(a["CurrentBalance"] + amt, 2)

    def _query(self, sql: str) -> dict:
        m = re.match(r"select \* from (\w+)(?: where (.*?))? STARTPOSITION (\d+) MAXRESULTS (\d+)$", sql)
        entity, where, start, size = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
        rows = self.store[entity]
        if where:
            for cond in re.split(r" AND ", where):
                f, op, v = re.match(r"(\w+) (>=|<=|=) '(.*)'$", cond).groups()
                v = v.replace("\\'", "'")
                rows = [r for r in rows if {"=": r.get(f) == v, ">=": str(r.get(f, "")) >= v, "<=": str(r.get(f, "")) <= v}[op]]
        page = rows[start - 1 : start - 1 + size]
        return {entity: page, "startPosition": start, "maxResults": len(page)} if page else {}
