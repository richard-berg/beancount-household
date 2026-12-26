"""Made-up purchases entered by hand."""

from datetime import date
from decimal import Decimal

import pytest
from beancount import loader
from beancount.core import data

from beancount_household import cli, ledger_edit

SETTINGS = '[businesses.music]\nname = "Music"\nowner = "Sam"\n'
MAIN = """\
include "history/*.beancount"
2030-01-01 open Assets:Checking
2030-01-01 open Liabilities:Cards:Example5
2030-01-01 open Expenses:Parking
2030-06-01 open Expenses:Later
2030-01-01 open Expenses:Euros EUR
2030-01-01 open Expenses:Closed
2030-01-01 open Expenses:Closing
2030-05-20 close Expenses:Closing
2030-05-19 close Expenses:Closed
"""
BOOK = """\
; Acme notes

2030-05-01 * "Acme" "Earlier"  ; keep this
  Assets:Checking   -4 USD
  Expenses:Parking   4 USD

2030-06-01 * "Acme" "Later"
  Assets:Checking   -5 USD
  Expenses:Parking   5 USD
"""
ENTRY = """\
2030-05-20 ! "Acme Parking" "Parking for a rehearsal"
  Liabilities:Cards:Example5  -25.00 USD
  Expenses:Parking  25.00 USD
    business: "music"
    purpose: "Parking for a rehearsal"
    added: 2030-05-21
"""
GIVEN = {
    "date": "2030-05-20", "amount": "25", "payee": "Acme Parking", "--from": "Liabilities:Cards:Example5",
    "--category": "Expenses:Parking", "--business": "music", "--purpose": "Parking for a rehearsal",
}


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "household.toml").write_text(SETTINGS)
    (tmp_path / "main.beancount").write_text(MAIN)
    (tmp_path / "history").mkdir()
    path = tmp_path / "history" / "2030.beancount"
    path.write_text(BOOK, newline="")
    return path


def add(**changes):
    args = ["business", "add", "--today", "2030-05-21"]
    for key, value in (GIVEN | {k if k in GIVEN else f"--{k}": v for k, v in changes.items()}).items():
        if value is not None:
            args += [f"{key}={value}"] if key.startswith("--") else [value]
    return cli.main(args)


def snapshot(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def last(when=date(2030, 5, 20)):
    entries, errors, _ = loader.load_file("main.beancount")
    assert not errors
    return next(e for e in entries if isinstance(e, data.Transaction) and e.date == when)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_goes_in_date_order_and_leaves_other_lines_alone(book, capsys, ending):
    book.write_text(BOOK, newline=ending)
    assert add() == 0
    before, after = BOOK.split("2030-06-01")
    assert book.read_bytes().decode() == f"{before}{ENTRY}\n2030-06-01{after}".replace("\n", ending)
    out = capsys.readouterr()
    assert ENTRY in out.out + "\n" and str(book) in out.out and "note:" not in out.out and not out.err


def test_the_day_an_account_closes_still_counts(book):
    assert add(**{"--category": "Expenses:Closing"}) == 0
    assert last().postings[1].account == "Expenses:Closing"


def test_new_year_gets_its_own_file(book):
    before = snapshot(book.parent.parent)
    assert add(date="2031-01-01", today="2031-01-02") == 0
    assert last(date(2031, 1, 1)).payee == "Acme Parking"
    new = book.with_name("2031.beancount")
    assert {k: v for k, v in snapshot(book.parent.parent).items() if k in before} == before and new.is_file()


def test_text_loads_again_as_typed(book):
    payee, purpose, receipt = 'Acme "Music" \\ Co; Ltd', "Scores: \\new \"set\" – café", 'C:\\Acme\\"May"'
    assert add(payee=payee, **{"--purpose": purpose}, receipt=receipt, amount=".50") == 0
    entry = last()
    assert (entry.payee, entry.narration, entry.flag) == (payee, purpose, "!")
    paid, spent = entry.postings
    assert (paid.units.number, spent.units.number) == (Decimal("-0.50"), Decimal("0.50"))
    assert (spent.meta["purpose"], spent.meta["receipt"], spent.meta["added"]) == (purpose, receipt, date(2030, 5, 21))
    assert "business" not in entry.meta and "business" not in paid.meta


def test_asks_for_each_part(book, monkeypatch, capsys):
    answers = iter([*GIVEN.values(), ""])
    monkeypatch.setattr("builtins.input", lambda question: next(answers))
    assert cli.main(["business", "add", "--today", "2030-05-21"]) == 0
    assert ENTRY in book.read_text()


def test_stopping_the_questions_changes_nothing(book, monkeypatch, capsys):
    before = snapshot(book.parent.parent)

    def stop(question):
        raise EOFError

    monkeypatch.setattr("builtins.input", stop)
    assert cli.main(["business", "add"]) == 1
    assert "nothing was added" in capsys.readouterr().err and snapshot(book.parent.parent) == before


@pytest.mark.parametrize(("changes", "message"), [
    ({"--purpose": None}, "Purpose is missing"),
    ({"--purpose": "  "}, "Purpose is missing"),
    ({"payee": "Acme\nParking"}, "one line"),
    ({"--business": "art"}, "no business called 'art'"),
    ({"--business": "none"}, "no business called 'none'"),
    ({"--from": "Assets:Savings"}, "Assets:Savings isn't open on 2030-05-20"),
    ({"--from": "Expenses:Parking"}, "Assets: or Liabilities:"),
    ({"--category": "Assets:Checking"}, "under Expenses:"),
    ({"--category": "Expenses:Later"}, "isn't open on 2030-05-20"),
    ({"--category": "Expenses:Closed"}, "isn't open on 2030-05-20"),
    ({"--category": "Expenses:Euros"}, "nothing was changed"),
    ({"date": "2030-05-22"}, "in the future"),
    ({"date": "2030-02-30"}, "invalid date"),
    ({"amount": "0.00"}, "above zero"),
    ({"amount": "1,000"}, "above zero"),
    ({"amount": "NaN"}, "above zero"),
])
def test_refusal_leaves_every_file_untouched(book, capsys, changes, message):
    before = snapshot(book.parent.parent)
    assert add(**changes) == 1
    out = capsys.readouterr()
    assert message in out.err and not out.out
    assert snapshot(book.parent.parent) == before


def test_ledger_with_errors_is_refused(book, capsys):
    book.write_text(BOOK + "\n2030-07-01 balance Assets:Checking  1 USD\n")
    before = snapshot(book.parent.parent)
    assert add() == 1
    assert "fix the ledger first" in capsys.readouterr().err and snapshot(book.parent.parent) == before


def test_put_back_when_the_purchase_breaks_a_balance(book, capsys):
    book.write_text(BOOK + "\n2030-07-01 balance Liabilities:Cards:Example5  0 USD\n")
    before = snapshot(book.parent.parent)
    assert add() == 1
    assert "nothing was changed" in capsys.readouterr().err and snapshot(book.parent.parent) == before


def test_change_while_saving_is_kept(book, monkeypatch, capsys):
    render = ledger_edit.Ledger.render

    def edit_first(self):
        book.write_text(BOOK + "\n; Acme note\n", newline="")
        return render(self)

    monkeypatch.setattr(ledger_edit.Ledger, "render", edit_first)
    assert add() == 1
    assert "changed since it was read" in capsys.readouterr().err and book.read_text() == BOOK + "\n; Acme note\n"


def test_note_when_a_similar_payment_is_already_there(book, capsys):
    assert add(date="2030-05-06", amount="4", **{"--from": "Assets:Checking"}) == 0
    out = capsys.readouterr().out
    assert out.count("note:") == 1 and f"{book}:3 already takes 4.00 from this account on 2030-05-01" in out
