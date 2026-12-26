"""Made-up purchases and yearly reports, exercised through the CLI."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader
from beancount.core import data

from beancount_household import cli

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "business"
REPORT = ["business", "report", "2030"]
BASE = """2030-01-01 open Assets:Checking
2030-01-01 open Liabilities:Card
2030-01-01 open Expenses:Music
  tax_line: "Supplies"
2030-01-01 open Income:Performing
2030-01-01 custom "business" "music" "Music"
  owner: "Sam"
"""
PURCHASE = """
2030-02-01 * "Acme Music" "Concert"
  Assets:Checking  -20 USD
  Expenses:Music    20 USD
    business: "music"
"""


def purchase_args(*, day="2030-05-20", amount="25", payee="Acme Parking", source="Liabilities:Cards:Example5",
                  category="Expenses:Parking", key="music", purpose="Parking for a rehearsal", today="2030-05-20"):
    args = ["business", "add", day, amount, payee, "--from", source, "--category", category, "--business", key, "--today", today]
    if purpose is not None:
        args += ["--purpose", purpose]
    return args


def files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def write_ledger(folder, text):
    ledger = folder / "main.beancount"
    ledger.write_text(text, encoding="utf-8")
    return ledger


def report(ledger, capsys, *options, status=0):
    before = files(ledger.parent)
    assert cli.main([*REPORT, "--ledger", str(ledger), *options]) == status
    assert files(ledger.parent) == before
    got = capsys.readouterr()
    if not status:
        assert not got.err
    return got


def test_worked_example(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main = write_ledger(tmp_path, (EXAMPLE / "main.beancount").read_text())
    original = main.read_bytes()
    assert cli.main(purchase_args()) == 0
    assert main.read_bytes() == original
    assert (tmp_path / "by-hand.beancount").read_text() == (EXAMPLE / "by-hand.beancount").read_text()
    capsys.readouterr()
    assert cli.main(REPORT) == 0
    got = capsys.readouterr()
    assert not got.err
    assert [" ".join(line.split()) for line in got.out.splitlines() if line.strip()] == [
        "Music (Sam), 2030",
        "Income $300",
        "Acme Choir $300",
        "Expenses $135",
        "Other: lessons $80",
        "Supplies $30",
        "No tax form line yet $25",
        "Profit $165",
        "To fix",
        "2030-04-02 Acme Music, $45: no receipt; labelled 90 days after the purchase",
        "2030-05-20 Acme Parking, $25: no receipt; no tax form line; not confirmed by the bank yet",
        "This lists what you labelled. It doesn't decide what can be deducted.",
    ]


def test_payment_account_does_not_affect_report(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + PURCHASE)
    first = report(ledger, capsys).out
    write_ledger(tmp_path, BASE + PURCHASE.replace("Assets:Checking", "Liabilities:Card"))
    assert report(ledger, capsys).out == first
    assert "no purpose" in first and "no receipt" in first and "no added date" in first


def test_label_precedence_business_filter_and_year(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + """
2031-02-01 custom "business" "voice-lessons" "Voice lessons"
  owner: "Sam"
2030-12-31 * "Acme Split" "Several purchases"
  business: "music"
  purpose: "Rehearsal"
  receipt: "email"
  added: "2031-03-01"
  Assets:Checking   -70 USD
  Expenses:Music     10 USD
  Expenses:Music     20 USD
    business: "voice-lessons"
    added: 2031-03-02
  Expenses:Music     40 USD
    business: "none"
2030-12-31 * "Acme Concert" "Performance"
  business: "music"
  client: "Acme Choir"
  Assets:Checking   101 USD
  Income:Performing -31 USD
    client: "Acme Trio"
  Income:Performing -70 USD
2031-01-01 * "Acme New Year" "Lessons"
  business: "voice-lessons"
  Assets:Checking   111 USD
  Income:Performing -111 USD
""")
    all_businesses = " ".join(report(ledger, capsys).out.split())
    assert "Music (Sam), 2030 Income $101 Acme Choir $70 Acme Trio $31 Expenses $10 Supplies $10 Profit $91" in all_businesses
    assert "Voice lessons (Sam), 2030 Income $0 Expenses $20 Supplies $20 Profit $-20" in all_businesses
    assert all_businesses.count("Acme Split") == 1 and "$20: labelled 61 days" in all_businesses
    assert "no receipt" not in all_businesses and "no purpose" not in all_businesses
    assert "Acme New Year" not in all_businesses
    music = report(ledger, capsys, "--business", "music").out
    assert "Music (Sam)" in music and "Voice lessons" not in music and "To fix" not in music
    assert cli.main(["business", "--ledger", str(ledger), "report", "2031", "--business", "voice-lessons"]) == 0
    new_year = capsys.readouterr().out
    assert "Acme New Year, $111: no client" in new_year and "Profit $111" in " ".join(new_year.split())
    assert "Acme Split" not in new_year and "Music (Sam)" not in new_year


def test_tax_line_uses_closest_whole_account(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + """
2030-01-01 open Expenses:Music:Travel
  tax_line: "Trips"
2030-01-01 open Expenses:Music:Travel:Rail
2030-01-01 open Expenses:Music:Scores
2030-01-01 open Expenses:Musical
2030-01-02 * "Acme" "Tour"
  business: "music"
  Assets:Checking            -45.30 USD
  Expenses:Music:Travel:Rail  25.10 USD
  Expenses:Music:Scores       15.20 USD
  Expenses:Musical             5.00 USD
""")
    text = " ".join(report(ledger, capsys).out.split())
    assert "Expenses $45.30 Supplies $15.20 Trips $25.10 No tax form line yet $5.00" in text
    assert text.count("no tax form line") == 1


@pytest.mark.parametrize(("purchase", "problem"), [
    (PURCHASE.replace('"music"', '"other"'), "other"),
    (PURCHASE.replace("  Expenses:", '    business: "music"\n  Expenses:'), "Assets:Checking"),
    (PURCHASE + '    added: "2030-02-30"\n', "added"),
    (PURCHASE + '    added: "20300201"\n', "added"),
    (PURCHASE + '    added: 12\n', "added"),
    (PURCHASE.replace("USD", "CAD"), "CAD"),
])
def test_posting_problems_keep_valid_totals(tmp_path, capsys, purchase, problem):
    valid = PURCHASE.replace("Acme Music", "Acme Shop").replace("20 USD", "15 USD")
    ledger = write_ledger(tmp_path, BASE + valid + purchase)
    got = report(ledger, capsys, status=1)
    assert "2030-02-01 Acme Music" in got.err and problem in got.err
    expected = "Expenses $35" if problem in ("Assets:Checking", "added") else "Expenses $15"
    assert expected in " ".join(got.out.split())
    assert "Acme Shop" in got.out and got.out.endswith("doesn't decide what can be deducted.\n")


@pytest.mark.parametrize(("declaration", "problem"), [
    ('"music" "Another"\n  owner: "Sam"', "music"),
    ('"other" "Other"', "owner"),
    ('"other" "Other"\n  owner: "  "', "owner"),
    ('"none" "Other"\n  owner: "Sam"', "none"),
    ('"Invalid" "Other"\n  owner: "Sam"', "Invalid"),
    ('"bad--key" "Other"\n  owner: "Sam"', "bad--key"),
    ('"other"\n  owner: "Sam"', "name"),
])
def test_declaration_problems(tmp_path, capsys, declaration, problem):
    ledger = write_ledger(tmp_path, BASE + PURCHASE + f'2030-03-01 custom "business" {declaration}\n')
    got = report(ledger, capsys, status=1)
    assert "2030-03-01" in got.err and problem in got.err
    assert "Expenses $20" in " ".join(got.out.split())


def test_report_refuses_beancount_errors(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + PURCHASE.replace("-20 USD", "-21 USD"))
    got = report(ledger, capsys, status=1)
    assert not got.out and "balance" in got.err


def test_report_leaves_cache_alone(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + PURCHASE)
    (tmp_path / ".main.beancount.picklecache").write_bytes(b"untouched")
    assert "Music (Sam)" in report(ledger, capsys).out


@pytest.fixture
def ledger(tmp_path):
    return write_ledger(tmp_path, (EXAMPLE / "main.beancount").read_text())


def add(ledger, capsys, args, status=0):
    before = files(ledger.parent)
    assert cli.main([*args, "--ledger", str(ledger)]) == status
    got = capsys.readouterr()
    if status:
        assert got.err
        assert files(ledger.parent) == before
    else:
        assert not got.err
    return got


def test_append_preserves_bytes_and_quotes(ledger, capsys):
    hand = ledger.parent / "by-hand.beancount"
    original = b'; Old comment\r\n2030-01-15 * "Acme" "Gift"\r\n  Assets:Checking  -5 USD\r\n  Expenses:Gifts  5 USD\r\n; End'
    hand.write_bytes(original)
    payee = 'Acme "Park" \\north \\'
    purpose = '  "Acme" \\travel — concert  '
    receipt = 'email "parking" \\tickets'
    args = purchase_args(amount="0.13", payee=payee, source="Assets:Checking", purpose=purpose, today="2030-06-01")
    add(ledger, capsys, [*args, "--receipt", receipt])
    assert hand.read_bytes().startswith(original)
    entries, errors, _ = loader.load_file(ledger)
    assert not errors
    txns = [e for e in entries if isinstance(e, data.Transaction)]
    assert len(txns) == 6
    txn = txns[-1]
    assert (txn.date, txn.flag, txn.payee, txn.narration) == (date(2030, 5, 20), "!", payee, purpose)
    paid, expense = txn.postings
    assert paid.account == "Assets:Checking" and paid.units.number == Decimal("-0.13")
    assert expense.account == "Expenses:Parking" and expense.units.number == Decimal("0.13")
    labels = {"business": "music", "purpose": purpose, "receipt": receipt, "added": date(2030, 6, 1)}
    assert labels.items() <= expense.meta.items()
    assert not labels.keys() & (paid.meta.keys() | txn.meta.keys())


def test_prompted_purchase(ledger, monkeypatch, capsys):
    answers = iter(["2030-05-20", "25", "Acme Parking", "Liabilities:Cards:Example5", "Expenses:Parking", "music", "Parking for a rehearsal", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    add(ledger, capsys, ["business", "add", "--today", "2030-05-20"])
    assert next(answers, None) is None
    assert (ledger.parent / "by-hand.beancount").read_text() == (EXAMPLE / "by-hand.beancount").read_text()


@pytest.mark.parametrize(("field", "value", "problem"), [
    ("day", "2030-05-21", "future"),
    ("day", "2030-02-30", "date"),
    ("amount", "0", "amount"),
    ("amount", "-0.01", "amount"),
    ("amount", "NaN", "amount"),
    ("amount", "Infinity", "amount"),
    ("amount", "1_000", "amount"),
    ("payee", " ", "payee"),
    ("payee", "Acme\nMusic", "line"),
    ("source", "Expenses:Music", "Assets:"),
    ("source", "Assets:Missing", "open"),
    ("category", "Income:Performing", "Expenses:"),
    ("category", "Expenses:Missing", "open"),
    ("key", "other", "other"),
    ("key", "none", "none"),
    ("purpose", "  ", "purpose"),
    ("purpose", "Concert\r", "line"),
])
def test_bad_purchase_preserves_files(ledger, capsys, field, value, problem):
    (ledger.parent / "by-hand.beancount").write_bytes(b"; keep me\n")
    args = purchase_args(**{field: value})
    assert problem in add(ledger, capsys, args, status=1).err


def test_partial_and_multiline_receipt(ledger, capsys):
    assert "purpose" in add(ledger, capsys, purchase_args(purpose=None), status=1).err
    assert "line" in add(ledger, capsys, [*purchase_args(), "--receipt", "mail\nbox"], status=1).err


@pytest.mark.parametrize(("extra", "problem"), [
    ("2030-05-01 close Expenses:Parking", "open"),
    ("2030-05-19 close Liabilities:Cards:Example5", "open"),
    ('include "other.beancount"', "other.beancount"),
    ('include "nested/by-hand.beancount"', "nested/by-hand.beancount"),
    ('2030-05-01 * "Acme" "Error"\n  Assets:Checking  1 USD', "balance"),
    ('2030-05-01 custom "business" "music" "Again"\n  owner: "Sam"', "music"),
])
def test_invalid_ledger_preserves_files(ledger, capsys, extra, problem):
    ledger.write_text(ledger.read_text() + "\n" + extra + "\n")
    assert problem in add(ledger, capsys, purchase_args(), status=1).err


def test_account_not_open_yet(ledger, capsys):
    ledger.write_text(ledger.read_text().replace("2030-01-01 open Expenses:Parking", "2030-05-21 open Expenses:Parking"))
    assert "open" in add(ledger, capsys, purchase_args(), status=1).err


@pytest.mark.parametrize("present", [False, True])
def test_absent_include_gives_instructions(ledger, capsys, present):
    ledger.write_text(ledger.read_text().replace("include ", "; include "))
    if present:
        (ledger.parent / "by-hand.beancount").write_bytes(b"; not included\n")
    assert 'include "by-hand.beancount"' in add(ledger, capsys, purchase_args(), status=1).err


@pytest.mark.parametrize("present", [False, True])
def test_new_balance_failure_restores_original_or_removes_new_file(ledger, capsys, present):
    ledger.write_text(ledger.read_text() + "\n2030-06-01 balance Expenses:Parking  0 USD\n")
    if present:
        (ledger.parent / "by-hand.beancount").write_bytes(b"; keep this exactly\r\n; end")
    assert "balance" in add(ledger, capsys, purchase_args(), status=1).err.lower()


def test_undeclared_transaction_label_even_without_a_category(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + PURCHASE + """
2030-04-01 * "Acme" "Transfer"
  business: "unknown"
  Assets:Checking  -30 USD
  Liabilities:Card  30 USD
""")
    got = report(ledger, capsys, status=1)
    assert "2030-04-01 Acme" in got.err and "unknown" in got.err
    assert "Expenses $20" in " ".join(got.out.split())


def test_none_only_opts_out_on_a_posting(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + """
2030-03-01 * "Acme" "Concert"
  business: "none"
  Assets:Checking  -10 USD
  Expenses:Music    10 USD
""")
    got = report(ledger, capsys, status=1)
    assert "2030-03-01 Acme" in got.err and "none" in got.err
    assert "Expenses $0" in " ".join(got.out.split())


def test_refund_without_line_needs_only_the_line(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + """
2030-01-01 open Expenses:Parking
2030-03-01 * "Acme Parking" "Refund"
  business: "music"
  Assets:Checking     5 USD
  Expenses:Parking   -5 USD
""")
    text = report(ledger, capsys).out
    assert "No tax form line yet $-5 Profit $5" in " ".join(text.split())
    assert "Acme Parking, $-5: no tax form line\n" in text


def test_unknown_filter_refused(tmp_path, capsys):
    ledger = write_ledger(tmp_path, BASE + PURCHASE)
    got = report(ledger, capsys, "--business", "other", status=1)
    assert not got.out and "other" in got.err


def test_adding_twice_before_declaration_with_relative_include(ledger, capsys):
    text = ledger.read_text().replace('include "by-hand', 'include "./by-hand')
    ledger.write_text(text.replace("2030-01-01 custom", "2031-01-01 custom"))
    add(ledger, capsys, purchase_args())
    hand = ledger.parent / "by-hand.beancount"
    first = hand.read_bytes()
    add(ledger, capsys, [*purchase_args(), "--receipt", "Acme ticket"])
    assert hand.read_bytes().startswith(first)
    assert hand.read_text().count('2030-05-20 ! "Acme Parking"') == 2
    assert "Expenses $160" in " ".join(report(ledger, capsys).out.split())


def test_existing_hand_file_with_errors_is_untouched(ledger, capsys):
    (ledger.parent / "by-hand.beancount").write_bytes(b'2030-02-01 * "Acme" "Error"\n  Assets:Checking  1 USD\n')
    assert "balance" in add(ledger, capsys, purchase_args(), status=1).err


def test_cancel_prompt(ledger, capsys, monkeypatch):
    def stop(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", stop)
    assert "nothing was saved" in add(ledger, capsys, ["business", "add"], status=1).err
