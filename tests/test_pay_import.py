"""All data here is made up."""

import copy
import tomllib
from collections import Counter
from datetime import date
from decimal import Decimal as D

import pytest
from beancount.core import data
from test_paystubs import CONFIG, payslip

from beancount_household import checks, cli, ledger_edit, pay_import

ACCOUNTS = "".join(f"2030-01-01 open {a}\n" for a in (
    "Assets:Bank:Main", "Assets:Bank:Side", "Assets:K401", "Assets:Owed", "Income:Wages", "Income:Match", "Income:Uncategorized:Pay", "Income:Other",
    "Expenses:Tax"))
WAITING = 'waiting = "Income:Uncategorized:Pay"\n'
MAIN = '2030-01-14 * "ACME DIRECT DEP" "ACME DIRECT DEP"\n  Assets:Bank:Main  600.00 USD\n    bank_id: "m1"\n  Income:Uncategorized:Pay  -600.00 USD\n'
SIDE = '2030-01-16 * "ACME" "ID 7"\n  ace_id: "9"\n  ! Assets:Bank:Side  100.00 USD\n  Income:Uncategorized:Pay  -100.00 USD\n'
OTHER = '2030-01-15 * "Shop" ""  ; keep me\n  Assets:Bank:Main  -5 USD\n  Expenses:Tax  5 USD\n'
SPLIT = '''2030-01-15 * "Acme by hand" ""
  ace_id: "4"
  Assets:Bank:Main  600.00 USD
  Assets:Bank:Side  100.00 USD
  Income:Wages  -1000.00 USD
  Assets:K401  100.00 USD
  Expenses:Tax  200.00 USD
    memo: "all taxes"
'''


class Pay:
    def __init__(self, root):
        self.root, self.main, self.config = root, root / "main.beancount", copy.deepcopy(CONFIG) | tomllib.loads(WAITING)
        (root / "history").mkdir()
        self.main.write_text('include "accounts.beancount"\ninclude "history/*.beancount"\n')
        (root / "accounts.beancount").write_text(ACCOUNTS)
        (root / "household.toml").write_text('[labels.line]\non = ["posting"]\ntype = "text"\n')
        self.stub = payslip(root / "stub.xlsx")

    def ledger(self, *entries):
        (self.root / "history" / "2030.beancount").write_text("\n".join(entries), newline="\n")

    def text(self):
        return (self.root / "history" / "2030.beancount").read_text(encoding="utf-8")

    def run(self, write=True, files=None):
        return pay_import.run(files or [self.stub], self.config, self.main, write)

    def entries(self):
        loaded, errors, _ = ledger_edit.load(str(self.main))
        assert not errors
        return [e for e in loaded if isinstance(e, data.Transaction)]

    def refused(self, message):
        before = self.text()
        problems = self.run()
        assert len(problems) == 1 and message in problems[0], problems
        assert self.text() == before


@pytest.fixture
def pay(tmp_path):
    return Pay(tmp_path)


def test_a_stub_replaces_its_deposits(pay):
    pay.ledger(MAIN, OTHER, SIDE)
    assert pay.run() == []
    entry, other = pay.entries()
    assert OTHER.rstrip() in pay.text() and other.payee == "Shop"
    assert (entry.date, entry.flag, entry.payee, entry.narration) == (date(2030, 1, 14), "!", "Acme", "Paycheck 2030-01-15")
    assert entry.meta["paystub"] == "stub.xlsx p1"
    main, side, *rest = entry.postings
    assert (main.account, main.units.number, main.meta["bank_id"], main.meta["bank_text"]) == ("Assets:Bank:Main", D(600), "m1", "ACME DIRECT DEP")
    assert "bank_date" not in main.meta and main.flag is None
    assert (side.account, side.meta["ace_id"], side.meta["bank_date"], side.meta["bank_text"]) == ("Assets:Bank:Side", "9", date(2030, 1, 16), "ACME ID 7")
    assert [(p.account, p.units.number, p.meta.get("line")) for p in rest] == [
        ("Income:Wages", D(-1000), None), ("Expenses:Tax", D(200), "Federal"), ("Assets:K401", D(100), "401k"),
        ("Assets:K401", D(30), "401k Match"), ("Income:Match", D(-30), "401k Match")]
    assert not [p for p in checks.run(str(pay.main))[0] if "label" in p]


def test_replacing_a_deposit_keeps_an_escaped_bank_id_with_a_semicolon(pay):
    pay.ledger(MAIN.replace('"m1"', r'"a\"x;b"'), SIDE)
    assert pay.run() == []
    (entry,) = pay.entries()
    assert entry.postings[0].meta["bank_id"] == 'a"x;b'


def test_replacing_a_deposit_refuses_a_comment_after_multiline_text(pay):
    header = '2030-01-14 * "Acme" "Direct\n' + r'  deposit" ; raw a\"x;b marked "ok"'
    pay.ledger(header + "\n" + MAIN.split("\n", 1)[1], SIDE)
    history = pay.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(ledger_edit.EditError, match="comment"):
        pay.run()
    assert history.read_bytes() == before


def test_replacing_a_deposit_allows_a_semicolon_inside_multiline_text(pay):
    pay.ledger(MAIN.replace('"ACME DIRECT DEP" "ACME DIRECT DEP"', '"Acme" "Direct\n  deposit; Acme"'), SIDE)
    assert pay.run() == []
    (entry,) = pay.entries()
    assert entry.postings[0].meta["bank_text"] == "Acme Direct deposit; Acme"


def test_replacing_a_deposit_keeps_a_transaction_bank_id_after_multiline_text(pay):
    pay.ledger('''2030-01-14 * "Acme" "Direct
  deposit; Acme"
  bank_id: "m1"
  Assets:Bank:Main  600.00 USD
  Income:Uncategorized:Pay  -600.00 USD
''', SIDE)
    assert pay.run() == []
    (entry,) = pay.entries()
    assert entry.postings[0].meta["bank_id"] == "m1"


@pytest.mark.parametrize("marker", ["#pay", "^pay"])
def test_replacing_a_deposit_refuses_to_lose_a_transaction_bank_id(pay, marker):
    pay.ledger(f'''2030-01-14 * "Acme" "Direct
  deposit; Acme"
  {marker}
  bank_id: "m1"
  Assets:Bank:Main  600.00 USD
  Income:Uncategorized:Pay  -600.00 USD
''', SIDE)
    history = pay.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(ledger_edit.EditError, match="bank_id"):
        pay.run()
    assert history.read_bytes() == before


def test_entering_a_stub_twice_changes_nothing(pay):
    pay.ledger(MAIN, SIDE)
    pay.run()
    before = pay.text()
    assert pay.run() == [] and pay.text() == before


def test_an_entered_stub_that_was_changed_is_reported(pay):
    pay.ledger(MAIN, SIDE)
    pay.run()
    pay.ledger(pay.text().replace("Expenses:Tax", "Income:Other"))
    pay.refused("differs from the stub")


def test_nothing_is_written_without_asking(pay, capsys):
    pay.ledger(MAIN, SIDE)
    before = pay.text()
    pay.run(write=False)
    assert pay.text() == before and "+    line: \"Federal\"" in capsys.readouterr().out


def test_a_deposit_that_is_not_there(pay):
    pay.ledger(MAIN)
    pay.refused("no uncategorized deposit of 100.00 to Assets:Bank:Side")


def test_a_deposit_too_far_from_the_check_date(pay):
    pay.ledger(MAIN, SIDE.replace("2030-01-16", "2030-01-22"))
    pay.refused("within 6 days")


@pytest.mark.parametrize("extra, account, label", [
    ({}, "Assets:Bank:Side", ("from", "pay stub; no bank record")),
    ({"account": "Assets:Owed"}, "Assets:Owed", ("memo", "Deposit to Assets:Bank:Side was returned")),
])
def test_a_deposit_the_bank_never_showed(pay, extra, account, label):
    pay.ledger(MAIN)
    pay.config["deposit"] = [{"check_date": date(2030, 1, 15), "bank": "2222"} | extra]
    assert pay.run() == []
    (entry,) = pay.entries()
    assert (entry.postings[1].account, entry.postings[1].meta[label[0]]) == (account, label[1])
    before = pay.text()
    assert pay.run() == [] and pay.text() == before


def test_a_deposit_listed_as_missing_that_is_there(pay):
    pay.ledger(MAIN, SIDE)
    pay.config["deposit"] = [{"check_date": date(2030, 1, 15), "bank": "2222"}]
    pay.refused("says is missing")


def test_a_stub_split_by_hand_gains_what_it_lacks(pay):
    pay.ledger(SPLIT)
    assert pay.run() == []
    (entry,) = pay.entries()
    assert entry.flag == "*" and entry.meta["paystub"] == "stub.xlsx p1" and entry.meta["ace_id"] == "4"
    assert entry.postings[4].meta["memo"] == "all taxes"  # stays with its own line
    assert [(p.account, p.units.number) for p in entry.postings[5:]] == [("Assets:K401", D(30)), ("Income:Match", D(-30))]
    before = pay.text()
    assert pay.run() == [] and pay.text() == before


def test_a_stub_split_by_hand_differently(pay):
    pay.ledger(SPLIT.replace("Expenses:Tax", "Income:Other"))
    pay.refused("doesn't match the stub")


def test_labels_are_never_lost(pay):
    pay.ledger(MAIN, SIDE.replace('ace_id: "9"', 'ace_id: "9"\n  owner: "Sam"'))
    pay.refused("labels that would be lost")


def test_the_date_does_not_cross_a_bank_balance(pay):
    pay.ledger(MAIN, "2030-01-15 balance Assets:Bank:Side  0 USD\n", SIDE)
    assert pay.run() == []
    (entry,) = pay.entries()
    assert entry.date == date(2030, 1, 16) and entry.postings[0].meta["bank_date"] == date(2030, 1, 14)


def test_two_files_with_one_name(pay):
    pay.ledger(MAIN, SIDE)
    assert any("two files with this name" in p for p in pay.run(files=[pay.stub, pay.stub]))
    assert len(pay.entries()) == 2


def test_config_mistakes(pay):
    pay.ledger(MAIN, SIDE)
    pay.config["deposit"] = [{"bank": "2222"}]
    with pytest.raises(pay_import.StubError, match="check_date"):
        pay.run()
    del pay.config["waiting"]
    with pytest.raises(pay_import.StubError, match="waiting"):
        pay.run()


def test_command(pay, capsys):
    pay.ledger(MAIN, SIDE)
    config = pay.root / "paystubs.toml"
    config.write_text(WAITING + '[banks]\n1111 = "Assets:Bank:Main"\n2222 = "Assets:Bank:Side"\n[[employer]]\nmatch = "Acme"\npayee = "Acme"\n'
                      'gross = "Income:Wages"\nemployer_match = "Income:Match"\nnoncash_earnings = ["Imputed Income"]\nignored_benefits = ["Employer Dental"]\n'
                      '[employer.lines]\n"Federal" = "Expenses:Tax"\n"401k" = "Assets:K401"\n"401k Match" = "Assets:K401"\n')
    with pytest.raises(SystemExit):
        cli.main(["paystub", "--config", str(config), "--write", str(pay.stub)])
    assert cli.main(["paystub", "--config", str(config), "--ledger", str(pay.main), "--write", str(pay.stub)]) == 0
    assert "1 pay stubs: 1 entered" in capsys.readouterr().out and len(pay.entries()) == 1
    assert Counter(p.account for p in pay.entries()[0].postings)["Assets:K401"] == 2
