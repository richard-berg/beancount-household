"""Give every posting an `owner`, so reports can split mine / hers / joint.

Precedence: `owner:` on the posting, on the account's open directive, on the
transaction, then the owner of the account that paid. If accounts with different
owners paid, the posting is "joint". With nothing to go on it is "unknown".
"""

from beancount.core import data

__plugins__ = ("stamp_owner",)


def stamp_owner(entries, options_map):
    owners = {e.account: e.meta["owner"] for e in entries if isinstance(e, data.Open) and "owner" in e.meta}
    out = []
    for e in entries:
        if isinstance(e, data.Transaction):
            paid = {owners[p.account] for p in e.postings
                    if p.account in owners and p.account.startswith(("Assets:", "Liabilities:"))}
            default = e.meta.get("owner") or (paid.pop() if len(paid) == 1 else "joint" if paid else "unknown")
            postings = []
            for p in e.postings:
                meta = dict(p.meta or {})
                meta.setdefault("owner", owners.get(p.account) or default)
                postings.append(p._replace(meta=meta))
            e = e._replace(postings=postings)
        out.append(e)
    return out, []
