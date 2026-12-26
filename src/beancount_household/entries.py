"""Turn checked pay stubs into Beancount transactions.

Account names live in a TOML file kept with the ledger, not in this repo. A stub line
with no mapping raises an error, so a new deduction is never dropped silently.
"""

import tomllib
from decimal import Decimal as D
from pathlib import Path

from .paystubs import StubError

SPENT = ("Employee Taxes", "Pre Tax Deductions", "Post Tax Deductions")
BENEFITS = "Employer Paid Benefits"


def load_config(path):
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


def employer_for(stub, config):
    hits = [e for e in config["employer"] if e["match"].lower() in stub.text.lower()]
    if len(hits) != 1:
        raise StubError(f"{stub.source}: {len(hits)} employers in the config match this stub")
    return hits[0]


def legs(stub, config):
    """Return (account, amount, stub line) for each posting."""
    stub.check()
    emp = employer_for(stub, config)
    noncash = tuple(emp.get("noncash_earnings", ()))
    cash = sum((v for k, v in stub.current.get("Earnings", {}).items() if not (noncash and k.startswith(noncash))), D(0))
    if cash != stub.gross:
        raise StubError(f"{stub.source}: cash earnings {cash} != gross {stub.gross}; new kind of earning?")
    if stub.net and not stub.deposits:
        raise StubError(f"{stub.source}: net pay {stub.net} but no bank account listed; enter this one by hand")
    out = []
    for last4, amount in stub.deposits:
        if last4 not in config["banks"]:
            raise StubError(f"{stub.source}: no ledger account configured for ...{last4}")
        out.append((config["banks"][last4], amount, None))
    # earnings that aren't pay, such as an employer sending a returned deposit again
    other = {k: v for k, v in stub.current.get("Earnings", {}).items() if v and k in emp.get("earnings", {})}
    out.append((emp["gross"], -(stub.gross - sum(other.values(), D(0))), None))
    out.extend((emp["earnings"][k], -v, k) for k, v in other.items())
    for sec in (*SPENT, BENEFITS):
        for line, v in stub.current.get(sec, {}).items():
            if not v or (sec == BENEFITS and line in emp.get("ignored_benefits", ())):
                continue
            account = emp["lines"].get(line)
            if account is None:
                raise StubError(f"{stub.source}: no account configured for {sec} / {line} = {v}")
            out.append((account, v, line))
            if sec == BENEFITS:
                out.append((emp["employer_match"], -v, line))
    if sum(a for _, a, _ in out):
        raise StubError(f"{stub.source}: entry does not balance")
    return out


def entry(stub, config, when=None):
    """Format one paycheck. `when` overrides the check date with the bank's posting date."""
    payee = employer_for(stub, config)["payee"]
    out = [f'{when or stub.check_date} * "{payee}" "Paycheck {stub.check_date}"',
           f'  paystub: "{Path(stub.source).name} p{stub.page}"']
    for account, amount, line in legs(stub, config):
        out.append(f"  {account}  {amount} USD")
        if line:
            out.append(f'    line: "{line}"')
    return "\n".join(out) + "\n"
