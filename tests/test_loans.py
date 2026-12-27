"""All data here is made up."""

import re
from decimal import Decimal as D

import pytest
from test_bank_import import ACCOUNTS, CHECKING, Home, qfx

from beancount_household import checks, cli, household, loans

TERMS = """\
2030-01-15 open Liabilities:Loans:Home
  loan_rate: 6
  loan_payment: 1000.00 USD
  loan_waiting: "Expenses:Uncategorized:Mortgage"
  loan_interest: "Expenses:Interest"
  loan_escrow: "Assets:Escrow"
2030-01-01 open Expenses:Uncategorized:Mortgage
2030-01-01 open Expenses:Interest
2030-01-01 open Assets:Escrow
"""
START = '2030-01-15 * "Loan" ""\n  Liabilities:Loans:Home  -100000.00 USD\n  Equity:Opening\n'
PLACE = '[[place]]\ntext = "ACME MORTGAGE"\naccount = "Expenses:Uncategorized:Mortgage"\n'
LENDER = '[[account]]\naccount = "Liabilities:Loans:Home"\nbalance = {}\nbalance_date = {}\n[[account]]\naccount = "Assets:Escrow"\nbalance = {}\nbalance_date = {}\n'


@pytest.fixture
def home(tmp_path):
    h = Home(tmp_path)
    terms(h, TERMS)
    (tmp_path / "household.toml").write_text('statements = ["Assets:Bank", "Assets:Escrow", "Liabilities"]\n')
    h.ledger(START)
    return h


def terms(home, text):
    (home.root / "accounts.beancount").write_text(ACCOUNTS + text)


def load_payments(home, payments, extra=PLACE):
    """Load payments of (date, amount) from the bank's file."""
    total = -sum(D(a) for _, a in payments)
    home.file("checking.qfx", qfx([(d, f"-{a}", f"c{d}{n}", "ACME MORTGAGE ACH") for n, (d, a) in enumerate(payments)], total, as_of="20300630", end="20300630"))
    home.config(CHECKING, extra=extra)
    home.run("rows")


def pay(home, *payments, extra=PLACE):
    load_payments(home, payments, extra)
    return home.run("loans")


def split(home):
    """(date, interest, principal, escrow) for each split payment."""
    out = []
    for t in home.entries():
        by = {p.account: p.units.number for p in t.postings}
        if by.get("Liabilities:Loans:Home", 0) > 0:
            out.append((f"{t.date:%m-%d}", *(str(by.get(a, "")) for a in ("Expenses:Interest", "Liabilities:Loans:Home", "Assets:Escrow"))))
    return out


def test_splits_each_payment_from_what_is_owed_then(home, capsys):
    assert pay(home, ("20300301", "1050.00"), ("20300401", "1050.00"), ("20300503", "1080.00")) == []
    assert split(home) == [("03-01", "500.00", "500.00", "50.00"), ("04-01", "497.50", "502.50", "50.00"), ("05-03", "494.99", "505.01", "80.00")]
    out = capsys.readouterr().out
    assert "2030-03-01: escrow for Liabilities:Loans:Home is 50.00; this is the first" in out
    assert "2030-05-03: escrow for Liabilities:Loans:Home is 80.00; was 50.00" in out and "2030-04-01: escrow" not in out
    text = home.text()
    assert "Uncategorized" not in text and "\n\n2030-04-01 !" in text  # entries stay apart
    home.run("rows")
    home.run("loans")
    assert home.text() == text


def test_a_split_is_proven_only_by_the_lenders_balances(home):
    pay(home, ("20300301", "1050.00"), ("20300401", "1050.00"))
    home.run("reconcile")
    assert [t.flag for t in home.entries()] == ["*", "!", "!"]
    pay(home, ("20300301", "1050.00"), ("20300401", "1050.00"), extra=LENDER.format("-99500.00", "2030-03-02", "50.00", "2030-03-02") + PLACE)
    home.run("reconcile")
    assert [t.flag for t in home.entries()] == ["*", "*", "!"]  # April is after both balances
    assert not checks.ledger_problems(home.entries_all(), household.load(home.root / "main.beancount"))[1]["reconciled_without_proof"]


def test_a_lenders_balance_that_is_a_cent_off_stops(home):
    pay(home, ("20300301", "1050.00"), extra=LENDER.format("-99500.01", "2030-03-02", "50.00", "2030-03-02") + PLACE)
    with pytest.raises(ValueError, match=r"Loans:Home: the bank says -99500\.01"):
        home.run("reconcile")


def test_a_reconciled_payment_loses_its_mark_when_split(home):
    home.ledger(START + '\n2030-03-01 * "ACME MORTGAGE ACH" ""\n  Assets:Bank:Checking  -1000.00 USD\n    bank_id: "c1"\n  Expenses:Uncategorized:Mortgage  1000.00 USD\n')
    home.config(CHECKING)
    assert home.run("loans") == []
    assert split(home) == [("03-01", "500.00", "500.00", "")]  # nothing went to escrow
    assert home.entries()[-1].flag == "!"


def test_the_monthly_rate_is_rounded_to_nine_decimals(home):
    terms(home, TERMS.replace("loan_rate: 6", "loan_rate: 7"))
    home.ledger(START.replace("100000.00", "100000.29"))
    pay(home, ("20300301", "1000.00"))
    assert split(home)[0][1] == "583.33"  # the unrounded rate gives 583.335017, which would be 583.34


@pytest.mark.parametrize("payments, reason, done", [
    ([("20300301", "1050.00"), ("20300310", "1050.00")], "9 days after the one before, on 2030-03-01", 1),
    ([("20300301", "1050.00"), ("20300501", "1050.00"), ("20300601", "1050.00")], "61 days after .*1 later ones wait", 1),
    ([("20300301", "1050.00"), ("20300401", "1250.00")], "250.00 would be escrow, but it was 50.00 before", 1),
    ([("20300301", "900.00")], "100.00 less than the regular payment", 0),
])
def test_asks_about_an_unusual_payment(home, payments, reason, done):
    asked = pay(home, *payments)
    assert len(asked) == 1 and re.search(reason, asked[0]) and len(split(home)) == done
    assert home.text().count("Expenses:Uncategorized:Mortgage") == len(payments) - done


def test_carries_on_after_one_is_split_by_hand(home):
    pay(home, ("20300301", "1050.00"), ("20300401", "1250.00"), ("20300501", "1050.00"))
    by_hand = "  Expenses:Interest  497.50 USD\n  Liabilities:Loans:Home  702.50 USD\n  Assets:Escrow  50.00 USD\n"
    home.ledger(home.text().replace("  Expenses:Uncategorized:Mortgage  1250.00 USD\n", by_hand))
    assert home.run("loans") == []
    assert split(home)[-1] == ("05-01", "493.99", "506.01", "50.00")


@pytest.mark.parametrize("owed, change, reason", [
    ("100000.00", ('  loan_escrow: "Assets:Escrow"\n', ""), "50.00 more than the regular payment, and the loan has no loan_escrow"),
    ("300000.00", ("", ""), "doesn't cover 1500.00 of interest"),
    ("400.00", ("", ""), "only 400.00 is owed, so it's the last one"),
    ("0.00", ("", ""), "nothing owed"),
])
def test_asks_when_the_terms_do_not_fit(home, owed, change, reason):
    terms(home, TERMS.replace(*change) if change[0] else TERMS)
    home.ledger(START.replace("100000.00", owed))
    [asked] = pay(home, ("20300301", "1050.00"))
    assert reason in asked and split(home) == []


@pytest.mark.parametrize("paid, reason", [
    ("1000.00", "only 995.02 is owed, so it's the last one"),
    ("1050.00", "only 995.02 is owed, so it's the last one"),
    ("999.99", "0.01 less than the regular payment"),
])
def test_leaves_a_final_or_short_payment_and_later_payments_alone(home, paid, reason):
    home.ledger(START.replace("100000.00", "995.02"))
    load_payments(home, [("20300301", paid), ("20300401", "1000.00"), ("20300501", "1000.00")])
    before = home.text()

    [asked] = home.run("loans")
    assert "2030-03-01" in asked and reason in asked
    assert "2 later ones wait" in asked
    assert home.text() == before
    assert split(home) == []


def test_splits_a_payment_that_leaves_one_cent_owed(home):
    home.ledger(START.replace("100000.00", "995.03"))
    assert pay(home, ("20300301", "1000.00")) == []
    assert split(home) == [("03-01", "4.98", "995.02", "")]
    balance = sum(p.units.number for t in home.entries() for p in t.postings if p.account == "Liabilities:Loans:Home")
    assert balance == D("-0.01")


@pytest.mark.parametrize("old, new, reason", [
    ("  loan_rate: 6\n", "", "needs loan_rate"),
    ("loan_rate: 6", "loan_rate: 600", "yearly percentage"),
    ("1000.00 USD", "1000.00 EUR", "amount in USD"),
    ('"Assets:Escrow"', '"Assets:Nowhere"', "doesn't open Assets:Nowhere"),
    ("open Liabilities:Loans:Home", "open Assets:Loan", "go on a Liabilities account"),
])
def test_loan_terms_that_cannot_be_used_are_reported(home, capsys, old, new, reason):
    terms(home, TERMS.replace(old, new, 1))
    home.ledger("")
    home.config(CHECKING)
    assert cli.main(["bank", "loans", str(home.root / "import.toml")]) == 1
    assert reason in capsys.readouterr().err
    assert cli.main(["check", str(home.root / "main.beancount")]) == 1
    assert reason in capsys.readouterr().err


def test_two_loans_cannot_share_a_waiting_account(home):
    terms(home, TERMS + TERMS.split("2030-01-01")[0].replace("Loans:Home", "Loans:Car"))
    with pytest.raises(loans.LoanProblem, match="used by two loans"):
        loans.read_loans(home.entries_all())
