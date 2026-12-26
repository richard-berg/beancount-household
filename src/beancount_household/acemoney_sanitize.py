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
SECRET_TEXT = re.compile(r"(?i)\b(password|passwd|passcode|pwd|pin|log-?in|user ?name|user ?id|security (question|answer))\b\s*(is\b|[:=])")


class SanitizeError(ValueError):
    pass


def sanitize(path):
    """Return (the copy as XML bytes, a count of each kind of field left out). Never show a flagged value in an error."""
    original = acemoney.parse(path)
    dropped: collections.Counter[str] = collections.Counter()
    copy = _copy(original, ((), KEEP), dropped)
    if problems := list(_leaks(copy)):
        raise SanitizeError("\n".join(problems))
    xml = ET.tostring(copy, encoding="windows-1252", xml_declaration=True)
    try:
        same = _rows(acemoney.parse(xml)) == _rows(original)
    except acemoney.TransactionDateError as exc:
        raise SanitizeError(str(exc)) from None
    if not same:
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


def _copy(element, rule, dropped):
    attributes, children = rule
    new = ET.Element(element.tag)
    for name, value in element.attrib.items():
        if name in attributes:
            new.set(name, value)
        else:
            dropped[f"{element.tag} {name}"] += 1
    if (element.text or "").strip():
        dropped[f"{element.tag} text"] += 1
    for child in element:
        if (child.tail or "").strip():
            dropped[f"{element.tag} text"] += 1
        if below := children.get(child.tag, children.get("*")):
            new.append(_copy(child, below, dropped))
            continue
        dropped[f"{child.tag} element"] += 1
        for e in child.iter():
            dropped.update(f"{e.tag} {name}" for name in e.attrib)
    return new


def _location(collection, entry):
    """Include only numeric IDs and ISO dates, since these fields can themselves hold logins."""
    if collection.tag == "AccountCollection":
        ids = entry.findall("AccountID")
    else:
        ids = [i for i in entry if i.tag in ("TransactionID", "PayeeID", "CategoryID", "InvestmentID")][:1]

    parts = [collection.tag]
    for i in ids:
        value = i.get("ID", "")
        if re.fullmatch(r"[+-]?[0-9]+", value):
            parts.append(f"{i.tag} {value}")
    date = entry.get("Date", "")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
        parts.append(date)
    return " ".join(parts)


def _leaks(copy):
    """Name each kept field that looks like it holds a login, without showing it.

    AceMoney encodes its passwords, so a plain one in a comment can't be found by comparing them.
    """
    for collection in copy:
        for entry in collection:
            where = _location(collection, entry)
            for e in entry.iter():
                for name, value in e.attrib.items():
                    if SECRET_TEXT.search(value):
                        yield f"{where}: {name} looks like it holds a login; change it in AceMoney and export again"


def _rows(root):
    db = acemoney.to_sqlite(root)
    try:
        return list(db.iterdump())
    finally:
        db.close()
