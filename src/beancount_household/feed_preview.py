"""Read-only overlap review. Never turn a possible match into a second payment."""

import argparse
import hashlib
import json
import tomllib
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from beancount.core import data

from .bank_files import Row
from .bank_import import MATCH_DAYS
from .ledger_edit import Ledger


def digest(key: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("missing source ID")
    return hashlib.sha256(key.encode()).hexdigest()


def collect(files: list[Path], mapping: dict[str, str]) -> tuple[dict[tuple[str, str], Row], int]:
    posted: dict[tuple[str, str], Row] = {}
    pending = set()
    for path in files:
        body = json.loads(path.read_bytes(), parse_float=Decimal)
        if any(body.get(k) for k in ("errors", "errlist", "error-messages")):
            raise ValueError("provider errors require review")
        seen = set()
        for account in body["accounts"]:
            key = digest(account["id"])
            if key in seen:
                raise ValueError("duplicate account")
            seen.add(key)
            if key not in mapping:
                continue
            if account["currency"] != "USD" or account.get("holdings"):
                raise ValueError("only USD cash accounts without positions can be previewed")
            ids = set()
            for t in account["transactions"]:
                ref = (key, digest(t["id"]))
                if ref in ids:
                    raise ValueError("duplicate transaction ID within account")
                ids.add(ref)
                if type(t.get("pending", False)) is not bool:
                    raise ValueError("invalid pending flag")
                if t.get("pending"):
                    pending.add(ref)
                    continue
                if (
                    type(t["posted"]) is not int
                    or t["posted"] <= 0
                    or not isinstance(t["amount"], str)
                    or not isinstance(t["description"], str)
                ):
                    raise ValueError("invalid posted row")
                amount = Decimal(t["amount"])
                if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
                    raise ValueError("invalid USD amount")
                day = datetime.fromtimestamp(t["posted"], UTC).date()
                row = Row(day, amount, t.get("payee") or "", t["description"], "simplefin:" + key + ":" + t["id"])
                if posted.setdefault(ref, row) != row:
                    raise ValueError("posted transaction changed across captures")
        if mapping.keys() - seen:
            raise ValueError("mapped account missing in snapshot")
    return posted, len(pending - posted.keys())


def preview(config: Path, ledger: Ledger, files: list[Path]) -> Counter[str]:
    sources = tomllib.loads(config.read_text(encoding="utf8"))["source"]
    accounts = {e.account for e in ledger.entries if isinstance(e, data.Open)} - {
        e.account for e in ledger.entries if isinstance(e, data.Close)
    }
    mapping: dict[str, str] = {}
    seen = set()
    for source in sources:
        key = source["key"]
        if key in seen:
            raise ValueError("duplicate mapping")
        seen.add(key)
        if source["role"] in ("review", "positions", "unmatched"):
            continue
        if source["role"] != "preview" or source["account"] not in accounts or source["account"] in mapping.values():
            raise ValueError("invalid or ambiguous preview route")
        mapping[key] = source["account"]
    if not mapping or not files:
        raise ValueError("no input for preview")
    rows, pending = collect(files, mapping)
    counts: Counter[str] = Counter(pending=pending)
    history = [
        (p.account, p.units.number, (p.meta or {}).get("bank_date", t.date), (p.meta or {}).get("bank_id"))
        for t in ledger.transactions
        for p in t.postings
        if p.account in mapping.values() and p.units.currency == "USD"
    ]
    for (key, _), row in rows.items():
        nearby = [
            (day, ref)
            for name, amount, day, ref in history
            if name == mapping[key] and amount == row.amount and abs((day - row.date).days) <= MATCH_DAYS
        ]
        if any(ref == row.bank_id for _, ref in nearby):
            counts["known"] += 1
        elif any(ref == row.bank_id for _, _, _, ref in history):
            counts["conflict"] += 1
        elif nearby:
            counts["possible_overlap"] += 1
        else:
            counts["unmatched"] += 1
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("snapshots", type=Path, nargs="+")
    args = parser.parse_args()
    counts = preview(args.config, Ledger(args.ledger), args.snapshots)
    print("Preview only", dict(counts))
    if counts["conflict"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
