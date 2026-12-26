"""Copy an AceMoney XML export without its online banking logins, so it can be kept.

Only the fields that the converter reads are copied, plus share prices and commissions, which can't be had again once
AceMoney is gone. Everything else is left out, whatever it is called, so a credential in a field nobody has heard of is
left out too. Account numbers, payees and comments stay: the copy is
still private.
"""

import collections
import gzip
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import acemoney

ID: tuple = (("ID",), {})
STATE: tuple = (("State",), {})
# element: (attributes to copy, elements to copy). "*" stands for the entries of a collection, whatever they are called
KEEP: dict = {
    "AccountCollection": ((), {"*": (("Name", "IsClosed", "Number", "InitialBalance", "Comment"), {"AccountID": ID, "AccountGroupID": ID})}),
    "AccountGroupCollection": ((), {"*": (("Name",), {"AccountGroupID": ID})}),
    "CategoryCollection": ((), {"*": (("Name",), {"CategoryID": ID})}),
    "PayeeCollection": ((), {"*": (("Name",), {"PayeeID": ID})}),
    "InvestmentCollection": ((), {"*": (("Name", "Symbol"), {
        "InvestmentID": ID,
        "PriceList": ((), {"InvestmentPrice": (("Date", "Price"), {})}),
    })}),
    "ImportRuleCollection": ((), {"*": (("SearchString", "Payee", "Category"), {})}),
    "TransactionCollection": ((), {"*": (("Date", "Amount", "TransferAmount", "Comment", "Number"), {
        "TransactionID": ID,
        "TransactionType": (("Type",), {}),
        "AccountID": ID,
        "TransactionState": STATE,
        "PayeeID": ID,
        "CategoryID": ID,
        "SplitList": ((), {"SplitItem": (("Amount", "TransferAmount", "Comment"), {"CategoryID": ID, "AccountID": ID, "TransactionState": STATE})}),
        "InvestmentTransaction": (("Count", "Dividend", "Price", "Commission"), {"InvestmentTransactionType": (("Type",), {}), "InvestmentID": ID}),
    })}),
}
SECRET_FIELD = re.compile(r"(?i)pass|pwd|pin$|secret|answer")
SECRET_TEXT = re.compile(r"(?i)\b(password|passwd|passcode|pwd|pin|log-?in|user ?name|user ?id|security (question|answer))\b\s*(is\b|[:=])")
SHORTEST = 4  # shorter passwords would match ordinary numbers


class SanitizeError(ValueError):
    pass


def sanitize(path):
    """Return (the copy as XML bytes, a count of each kind of field left out). Never puts a value in an error."""
    original = acemoney.parse(path)
    dropped: collections.Counter[str] = collections.Counter()
    secrets: set[str] = set()
    copy = _copy(original, ((), KEEP), dropped, secrets)
    if problems := list(_leaks(copy, secrets)):
        raise SanitizeError("\n".join(problems))
    xml = ET.tostring(copy, encoding="windows-1252", xml_declaration=True)
    if _rows(acemoney.parse(xml)) != _rows(original):
        raise SanitizeError("the copy doesn't convert to the same data as the export; nothing was written")
    return xml, dropped


def write(path, out, force=False):
    """Sanitize an export into `out`, compressed if its name ends in .gz. Return what was left out."""
    out = Path(out)
    if out.exists() and out.samefile(path):
        raise SanitizeError("the copy can't replace the export; choose another name")
    if out.exists() and not force:
        raise SanitizeError(f"{out} already exists; use --force to overwrite it")
    xml, dropped = sanitize(path)
    out.write_bytes(gzip.compress(xml, mtime=0) if out.suffix == ".gz" else xml)  # no time stamp: same data, same file
    return dropped


def _copy(element, rule, dropped, secrets):
    attributes, children = rule
    new = ET.Element(element.tag)
    for name, value in element.attrib.items():
        if name in attributes:
            new.set(name, value)
        else:
            _drop(element, name, value, dropped, secrets)
    if (element.text or "").strip():
        dropped[f"{element.tag} text"] += 1
    for child in element:
        if (child.tail or "").strip():
            dropped[f"{element.tag} text"] += 1
        if below := children.get(child.tag, children.get("*")):
            new.append(_copy(child, below, dropped, secrets))
            continue
        dropped[f"{child.tag} element"] += 1
        for e in child.iter():
            for name, value in e.attrib.items():
                _drop(e, name, value, dropped, secrets)
    return new


def _drop(element, name, value, dropped, secrets):
    dropped[f"{element.tag} {name}"] += 1
    if (SECRET_FIELD.search(name) or SECRET_FIELD.search(element.tag)) and len(value.strip()) >= SHORTEST:
        secrets.add(value.strip())


def _leaks(copy, secrets):
    """Name each kept field that repeats a password or looks like it holds a login, without showing it."""
    known = re.compile("|".join(rf"(?<!\w){re.escape(s)}(?!\w)" for s in sorted(secrets))) if secrets else None
    for collection in copy:
        for entry in collection:
            ids = [f"{i.tag} {i.get('ID')}" for i in entry if i.tag in ("TransactionID", "PayeeID", "CategoryID", "InvestmentID")][:1]
            if collection.tag == "AccountCollection":
                ids = [f"AccountID {i.get('ID')}" for i in entry.findall("AccountID")]
            where = " ".join([collection.tag, *ids, entry.get("Date", "")]).strip()
            for e in entry.iter():
                for name, value in e.attrib.items():
                    if known and known.search(value):
                        yield f"{where}: {name} repeats a password from the export; change it in AceMoney and export again"
                    elif SECRET_TEXT.search(value):
                        yield f"{where}: {name} looks like it holds a login; change it in AceMoney and export again"


def _rows(root):
    db = acemoney.to_sqlite(root)
    try:
        return list(db.iterdump())
    finally:
        db.close()
