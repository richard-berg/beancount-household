"""All data here is made up."""

import pickle
import shutil
from datetime import date
from decimal import Decimal as D

import pytest
from beancount import loader
from beancount.core import data

from beancount_household import bank_files, bank_import, checks, cli, household, ledger_edit, status

ACCOUNTS = """\
2030-01-01 open Assets:Bank:Checking
  number: "0000001111"
2030-01-01 open Assets:Bank:Checking:FUND
2030-01-01 open Assets:Bank:Savings
2030-01-01 open Liabilities:Cards:One
  number: "0000002222"
2030-01-01 open Liabilities:Cards:Two
2030-01-01 open Income:Uncategorized
2030-01-01 open Income:Uncategorized:Paycheck
2030-01-01 open Income:Dividends
2030-01-01 open Expenses:Uncategorized
2030-01-01 open Expenses:Food
2030-01-01 open Equity:Opening
"""
HEAD = "OFXHEADER:100\nENCODING:USASCII\nCHARSET:1252\n\n"


def qfx(rows, balance="0.00", number="1111", as_of="20300331", start="20300101", end="20300331"):
    """Rows are (date, amount, ID, name) with an optional memo, in the unclosed style of OFX 1."""
    body = "".join(f"<STMTTRN>\n<TRNTYPE>DEBIT\n<DTPOSTED>{r[0]}120000[0:GMT]\n<TRNAMT>{r[1]}\n<FITID>{r[2]}\n<NAME>{r[3]}\n"
                   + (f"<MEMO>{r[4]}\n" if len(r) > 4 else "") + "</STMTTRN>\n" for r in rows)
    return (f"{HEAD}<OFX><STMTRS><CURDEF>USD<BANKACCTFROM><ACCTID>XXXX{number}\n</BANKACCTFROM><BANKTRANLIST><DTSTART>{start}\n<DTEND>{end}\n"
            f"{body}</BANKTRANLIST><LEDGERBAL><BALAMT>{balance}\n<DTASOF>{as_of}\n</LEDGERBAL></STMTRS></OFX>")


def fidelity(rows, opening="0"):
    """Rows are oldest first: (date, text, amount) with an optional fund and share count."""
    cash, out = D(opening), []
    for day, text, amount, *fund in rows:
        cash += D(amount)
        symbol, shares = fund or ("", "0")
        out.append(f'{day},{text} (Cash),{symbol},No Description,Cash,"",{shares},"","","",{amount},{cash},""')
    return "\ufeff\n\n" + ",".join(bank_files.COLUMNS) + "\n" + "\n".join(reversed(out)) + '\n\n"Made-up small print"\n'


class Home:
    def __init__(self, root):
        self.root = root
        (root / "history").mkdir()
        (root / "files").mkdir()
        (root / "main.beancount").write_text('include "accounts.beancount"\ninclude "history/*.beancount"\n')
        (root / "accounts.beancount").write_text(ACCOUNTS)
        (root / "household.toml").write_text('statements = ["Assets:Bank", "Liabilities"]\n')
        self.ledger("")

    def ledger(self, text, year=2030):
        (self.root / "history" / f"{year}.beancount").write_text(text, newline="")

    def file(self, name, text):
        (self.root / "files" / name).write_text(text, encoding="utf-8")

    def config(self, *accounts, extra=""):
        text = 'ledger = "main.beancount"\nfolder = "files"\n'
        for account, files, *more in accounts:
            text += f'[[account]]\naccount = "{account}"\nfiles = ["{files}"]\n' + "".join(f"{m}\n" for m in more)
        (self.root / "import.toml").write_text(text + extra)

    def run(self, step, write=True):
        return bank_import.run(step, self.root / "import.toml", write)

    def text(self, year=2030):
        return (self.root / "history" / f"{year}.beancount").read_text()

    def entries_all(self):
        entries, errors, _ = loader.load_file(str(self.root / "main.beancount"))
        assert not errors
        return entries

    def entries(self):
        return [e for e in self.entries_all() if isinstance(e, data.Transaction)]


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path)


# -- reading files --


def read(tmp_path, text):
    path = tmp_path / "bank.qfx"
    path.write_text(text, encoding="utf-8")
    return bank_files.read(path)


def test_reads_both_versions_of_ofx(tmp_path):
    old = read(tmp_path, qfx([("20300102", "-5.00", "a", "ACME &amp; CO", "Shop 7")], "-0.0"))
    assert old.rows == [bank_files.Row(date(2030, 1, 2), D("-5.00"), "ACME & CO", "Shop 7", "a")]
    assert (old.balance, str(old.balance), old.balance_date) == (0, "0.0", date(2030, 3, 31))
    new = read(tmp_path, '<?xml version="1.0"?><OFX><CCSTMTRS><CURDEF>USD</CURDEF><CCACCTFROM><ACCTID>Z|2222</ACCTID></CCACCTFROM>'
               "<BANKTRANLIST><DTSTART>20300101</DTSTART><DTEND>20300301</DTEND><STMTTRN><TRNTYPE>DEBIT</TRNTYPE>"
               "<DTPOSTED>20300102000000.000[-7:MST]</DTPOSTED><TRNAMT>-5.00</TRNAMT><FITID>a</FITID><NAME>ACME</NAME></STMTTRN>"
               "</BANKTRANLIST><LEDGERBAL><BALAMT>-5.00</BALAMT><DTASOF>20300302</DTASOF></LEDGERBAL></CCSTMTRS></OFX>")
    assert (new.rows[0].date, new.rows[0].payee, new.balance) == (date(2030, 1, 2), "ACME", D("-5.00"))


def test_a_balance_that_contradicts_its_own_file_is_not_used(tmp_path):
    """One bank swaps the start and end dates, and gives the oldest balance as if it were today's."""
    got = read(tmp_path, qfx([("20300131", "5.00", "a", "DIVIDEND"), ("20300228", "5.00", "b", "DIVIDEND")], "105.00", start="20300228", end="20300131"))
    assert got.balance is None and "isn't used" in got.notes[0] and len(got.rows) == 2


@pytest.mark.parametrize("text, reason", [
    (qfx([("20300102", "-5.00", "a", "A"), ("20300103", "-6.00", "a", "B")]), "more than one row"),
    (qfx([("20300102", "-5.00", "", "A")]), "no bank ID"),
    (qfx([("20300102", "five", "a", "A")]), "isn't a number"),
    (qfx([("20301302", "-5.00", "a", "A")]), "isn't a date"),
    (qfx([("20300102", "-5.00", "a", "A\n<CURRENCY>EUR")]), "CURRENCY"),
    (qfx([]).replace("<CURDEF>USD", "<CURDEF>EUR"), "not USD"),
    ("<OFX><INVSTMTRS></INVSTMTRS></OFX>", "investment"),
    ("Date,Amount\n1/2/2030,5\n", "not a layout"),
])
def test_refuses_what_it_cannot_read(tmp_path, text, reason):
    with pytest.raises(bank_files.BankFileError, match=reason):
        read(tmp_path, text)


def test_running_balance_proves_no_row_is_missing(tmp_path):
    rows = [("01/02/2030", "DEPOSIT", "100"), ("01/02/2030", "SHOP", "-5"), ("01/02/2030", "SHOP", "-5"), ("01/03/2030", "SHOP", "-7.5")]
    got = read(tmp_path, fidelity(rows))
    assert (got.balance, got.opening, got.rows[0].payee) == (D("82.5"), 0, "SHOP")
    assert len({r.bank_id for r in got.rows}) == 4
    lines = fidelity(rows).split("\n")
    assert "-5" in lines.pop(5)
    with pytest.raises(bank_files.BankFileError, match="running balance breaks"):
        read(tmp_path, "\n".join(lines))


@pytest.mark.parametrize("bad_date", ["bad-date", "2/28/2030", "02/30/2030"])
def test_refuses_a_bad_date_on_the_oldest_fidelity_row(home, capsys, bad_date):
    before = '2030-01-02 * "Acme" ""\n  Assets:Bank:Checking  -7 USD\n  Expenses:Food\n'
    home.ledger(before)
    home.config(CHECKING)
    home.file("checking.csv", fidelity([(bad_date, "DEPOSIT", "100"), ("03/01/2030", "SHOP", "-5")]))

    with pytest.raises(bank_files.BankFileError) as error:
        bank_files.read(home.root / "files" / "checking.csv")
    message = str(error.value)
    assert "checking.csv" in message and "row 5" in message and bad_date in message

    assert cli.main(["bank", "rows", str(home.root / "import.toml"), "--write"]) == 1
    assert capsys.readouterr().err == f"PROBLEM {message}\n"
    assert home.text() == before


# -- step 1: rows --

CHECKING = ("Assets:Bank:Checking", "checking*")
CARD = ("Liabilities:Cards:One", "one*", 'names = "ONEBANK"')


def test_rows_match_once_and_twins_stay_separate(home):
    before = """\
; a comment to keep
2030-01-02 * "Acme" ""   ; and this one
  Assets:Bank:Checking  -5 USD  ; typed by hand
  Expenses:Food
"""
    home.ledger(before)
    home.file("checking1.qfx", qfx([("20300104", "-5.00", "a", "ACME"), ("20300104", "-5.00", "b", "ACME"), ("20300220", "-9.00", "c", "OTHER")], "-19.00"))
    home.file("checking2.qfx", qfx([("20300220", "-9.00", "c", "OTHER")], "-19.00"))  # overlaps the first
    home.config(CHECKING)
    assert home.run("rows", write=False) == [] and home.text() == before
    assert home.run("rows") == []
    after = home.text()
    kept = [line for line in after.splitlines() if line in before.splitlines()]
    assert kept[:4] == before.splitlines()
    assert '    bank_id: "a"\n    bank_date: 2030-01-04\n' in after
    assert [(str(e.date), e.flag, str(e.postings[0].units.number)) for e in home.entries()] == [
        ("2030-01-02", "*", "-5"), ("2030-01-04", "!", "-5.00"), ("2030-02-20", "!", "-9.00")]
    home.run("rows")
    assert home.text() == after


@pytest.mark.parametrize("encoded, decoded, other", [
    ("a&quot;b", 'a"b', "a'b"),
    (r"a\b", r"a\b", "a/b"),
])
def test_rows_keep_exact_bank_ids_on_matched_and_new_postings(home, encoded, decoded, other):
    home.ledger('2030-01-02 * "Acme" ""\n  Assets:Bank:Checking  -5 USD\n  Expenses:Food\n')
    home.file("checking.qfx", qfx([
        ("20300102", "-5.00", encoded, "ACME"),
        ("20300103", "-6.00", other, "ACME"),
        ("20300104", "-7.00", f"new-{encoded}", "ACME"),
        ("20300105", "-8.00", f"new-{other}", "ACME"),
    ], "-26.00"))
    home.config(CHECKING)

    assert home.run("rows") == []
    entries = home.entries()
    assert [e.postings[0].meta["bank_id"] for e in entries] == [decoded, other, f"new-{decoded}", f"new-{other}"]
    assert checks.ledger_problems(entries)[0] == []

    history = home.root / "history" / "2030.beancount"
    after = history.read_bytes()
    assert home.run("rows") == []
    assert history.read_bytes() == after


def test_two_cards_can_share_a_bank_id(home):
    home.file("one.qfx", qfx([("20300102", "-5.21", "20300102001", "GIFT CARD")], "-5.21", "2222"))
    home.file("two.qfx", qfx([("20300102", "-5.44", "20300102001", "GIFT CARD")], "-5.44", "3333"))
    home.config(CARD, ("Liabilities:Cards:Two", "two*"))
    home.run("rows")
    assert len(home.entries()) == 2
    assert checks.ledger_problems(home.entries())[0] == []


def test_the_same_bank_id_twice_in_one_account_is_an_error(home):
    entry = '2030-01-02 ! "A" ""\n  Assets:Bank:Checking  -5 USD\n    bank_id: "a"\n  Expenses:Food\n\n'
    home.ledger(entry * 2)
    assert "already imported" in checks.ledger_problems(home.entries())[0][0]


def test_ledger_entries_the_bank_does_not_have_are_reported(home):
    home.ledger('2030-02-01 ! "Typed twice" ""\n  Assets:Bank:Checking  -5 USD\n  Expenses:Food\n')
    home.file("checking.qfx", qfx([("20300102", "-1.00", "a", "A"), ("20300301", "-1.00", "b", "B")]))
    home.config(CHECKING)
    assert "in the ledger, but not in the bank's file" in home.run("rows")[0]


def test_refuses_the_wrong_file_a_missing_year_or_a_reused_id(home):
    home.file("checking.qfx", qfx([], number="9999"))
    home.config(CHECKING)
    with pytest.raises(bank_import.ImportProblem, match="ends in 1111"):
        home.run("rows")
    home.file("checking.qfx", qfx([("20300102", "-1.00", "a", "A")]))
    home.file("checking2.qfx", qfx([("20300102", "-2.00", "a", "A")]))
    with pytest.raises(bank_import.ImportProblem, match="another file has"):
        home.run("rows")
    (home.root / "files" / "checking2.qfx").unlink()
    home.file("checking.qfx", fidelity([("01/02/2030", "DEPOSIT", "100")]))
    home.file("checking3.csv", fidelity([("01/02/2031", "SHOP", "-5")], opening="90"))
    with pytest.raises(bank_import.ImportProblem, match="missing between"):
        home.run("rows")


def test_fund_moves_and_reinvested_dividends(home):
    home.ledger("""\
2030-01-31 * "Fund" "Reinvested"
  Assets:Bank:Checking:FUND  2.00 FUND @@ 2.00 USD
  Income:Dividends  -2.00 USD
""")
    home.file("checking.csv", fidelity([
        ("01/31/2030", "DIVIDEND RECEIVED", "2"), ("01/31/2030", "REINVESTMENT", "-2", "FUND", "2"),
        ("02/10/2030", "DEPOSIT ACME CORP PAYROLL", "100"), ("02/11/2030", "YOU BOUGHT", "-60", "FUND", "60"),
        ("02/28/2030", "DIVIDEND RECEIVED", "3"), ("02/28/2030", "REINVESTMENT", "-3", "FUND", "3")]))
    home.config(CHECKING, extra='[[place]]\ntext = "payroll"\naccount = "Income:Uncategorized:Paycheck"\n'
                                '[[place]]\ntext = "^dividend"\naccount = "Income:Dividends"\n')
    assert home.run("rows") == []
    entries = home.entries()
    assert len(entries) == 5
    assert sum(p.units.number for e in entries for p in e.postings if p.account.endswith(":FUND")) == 65
    assert sum(p.units.number for e in entries for p in e.postings if p.account == "Assets:Bank:Checking") == 40
    after = home.text()
    home.run("rows")
    assert home.text() == after


# -- step 2: transfers --


def two_halves(home, sent="ONEBANK AUTOPAY", got="PAYMENT THANK YOU", sent_on="20300212", got_on="20300210", extra=""):
    home.file("checking.qfx", qfx([(sent_on, "-50.00", "c1", sent)], "-50.00"))
    home.file("one.qfx", qfx([(got_on, "50.00", "k1", got)], "50.00", "2222"))
    home.config(CHECKING, CARD, extra=extra)
    home.run("rows")


def test_a_card_payment_becomes_one_transfer(home):
    two_halves(home)
    assert home.run("transfers") == []
    (entry,) = home.entries()
    assert (entry.date, entry.payee, entry.flag) == (date(2030, 2, 10), "ONEBANK AUTOPAY", "!")
    assert {p.account: (p.meta["bank_id"], p.meta.get("bank_date"), p.meta.get("bank_text")) for p in entry.postings} == {
        "Assets:Bank:Checking": ("c1", date(2030, 2, 12), None), "Liabilities:Cards:One": ("k1", None, "PAYMENT THANK YOU")}
    after = home.text()
    home.run("rows")
    home.run("transfers")
    assert home.text() == after


@pytest.fixture
def owner_home(home):
    main = home.root / "main.beancount"
    main.write_text('plugin "beancount_household.plugins.owner"\n' + main.read_text())
    accounts = home.root / "accounts.beancount"
    accounts.write_text(ACCOUNTS.replace('  number: "0000001111"', '  owner: "joint"\n  number: "0000001111"'))
    two_halves(home)
    return home


def test_joining_copies_only_authored_owners(owner_home):
    home = owner_home
    home.ledger(home.text().replace('    bank_id: "k1"', '    bank_id: "k1"\n    owner: "mine"'))
    assert home.run("transfers") == []
    (entry,) = home.entries()
    assert [(p.meta["bank_id"], p.meta["owner"]) for p in entry.postings] == [("c1", "joint"), ("k1", "mine")]
    assert [line for line in home.text().splitlines() if "owner:" in line] == ['    owner: "mine"']


@pytest.mark.parametrize("gap", ["", "    ; keep this label\n"])
def test_owner_plugin_does_not_hide_an_authored_owner_on_a_discarded_posting(owner_home, gap):
    home = owner_home
    posting = "Expenses:Uncategorized  50.00 USD"
    home.ledger(home.text().replace(posting, posting + f'\n{gap}    owner: "joint"'))
    history = home.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(ledger_edit.EditError if gap else bank_import.ImportProblem, match="owner"):
        home.run("transfers")
    assert history.read_bytes() == before


def test_transfer_keeps_escaped_bank_ids_with_semicolons(home):
    home.file("checking.qfx", qfx([("20300212", "-50.00", "a&quot;x;b", "ONEBANK AUTOPAY")], "-50.00"))
    home.file("one.qfx", qfx([("20300210", "50.00", r"c\&quot;y;d", "PAYMENT")], "50.00", "2222"))
    home.config(CHECKING, CARD)

    assert home.run("rows") == []
    assert home.run("transfers") == []
    (entry,) = home.entries()
    assert [p.meta["bank_id"] for p in entry.postings] == ['a"x;b', r'c\"y;d']

    history = home.root / "history" / "2030.beancount"
    after = history.read_bytes()
    assert home.run("rows") == []
    assert home.run("transfers") == []
    assert history.read_bytes() == after


@pytest.mark.parametrize("change", [
    {"sent": "OTHERBANK AUTOPAY"},  # names a different bank
    {"sent": "ACME CORP PAYMENT"},  # never a transfer
    {"sent": "ONEBANK GIFT SHOP"},  # doesn't read like a payment
    {"sent_on": "20300218"},  # eight days apart
])
def test_the_same_amount_is_not_enough(home, change):
    two_halves(home, **change, extra='[transfers]\nnever = "acme corp"\n')
    assert home.run("transfers") == [] and len(home.entries()) == 2


def test_two_possible_partners_are_asked_about(home):
    home.file("checking.qfx", qfx([("20300210", "-50.00", "c1", "ONEBANK AUTOPAY"), ("20300211", "-50.00", "c2", "ONEBANK AUTOPAY")], "-100"))
    home.file("one.qfx", qfx([("20300210", "50.00", "k1", "PAYMENT")], "50.00", "2222"))
    home.config(CHECKING, CARD)
    home.run("rows")
    (question,) = home.run("transfers")
    assert "c1" in question and "c2" in question and "k1" in question and len(home.entries()) == 3
    home.config(CHECKING, CARD, extra='[transfers]\npairs = [["c2", "k1"]]\n')
    assert home.run("transfers") == [] and len(home.entries()) == 2
    assert home.run("transfers") == []


def test_joining_keeps_labels_and_both_acemoney_lines(home):
    home.ledger("""\
2030-02-10 ! "ONEBANK AUTOPAY" ""
  ace_id: "7"
  number: "12"
  ! Assets:Bank:Checking  -50 USD
    owner: "Sam"
  Expenses:Uncategorized  50 USD

2030-02-11 ! "PAYMENT" "THANKS"
  ace_id: "8"
  ! Liabilities:Cards:One  50 USD
  Income:Uncategorized  -50 USD
""")
    home.config(("Assets:Bank:Checking", "none"), CARD)
    assert home.run("transfers") == []
    assert home.text() == """\
2030-02-10 ! "ONEBANK AUTOPAY" ""
  number: "12"
  Assets:Bank:Checking  -50.00 USD
    owner: "Sam"
    ace_id: "7"
  Liabilities:Cards:One  50.00 USD
    ace_id: "8"
    bank_date: 2030-02-11
    bank_text: "PAYMENT THANKS"
"""


@pytest.mark.parametrize("posting", ["Expenses:Uncategorized  50.00 USD", "Income:Uncategorized  -50.00 USD"])
@pytest.mark.parametrize("key", ["bank_id", "ace_id", "memo"])
def test_joining_refuses_to_discard_a_posting_with_labels(home, posting, key):
    two_halves(home)
    home.ledger(home.text().replace(posting, posting + "\n" + rf'    {key}: "a\"x;b"'))
    history = home.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(bank_import.ImportProblem, match=key):
        home.run("transfers")
    assert history.read_bytes() == before


@pytest.mark.parametrize("labels, missing", [
    ('#pay\n  ace_id: "1"', "ace_id"),
    ('ace_id: "1"\n  ^pay\n  purpose: "Acme"', "purpose"),
    ('ace_id: "1"\n  #pay', "tag"),
])
def test_approved_transfer_refuses_to_drop_metadata_after_multiline_text(home, labels, missing):
    home.ledger(f'''2030-02-10 ! "TRANSFER" "Acme
  transfer; Acme"
  {labels}
  ! Assets:Bank:Checking  -50 USD
  Income:Uncategorized

2030-02-10 ! "TRANSFER" ""
  ace_id: "3"
  ! Assets:Bank:Savings  50 USD
  Income:Uncategorized
''')
    home.config(("Assets:Bank:Checking", "none"), ("Assets:Bank:Savings", "none"),
                extra='[transfers]\npairs = [["ace:1", "ace:3"]]\n')
    history = home.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(ledger_edit.EditError, match=missing):
        home.run("transfers")
    assert history.read_bytes() == before


def test_joining_refuses_to_overwrite_a_posting_ace_id(home):
    two_halves(home)
    home.ledger(home.text().replace('  Assets:Bank:Checking', '  ace_id: "1"\n  Assets:Bank:Checking')
                .replace('    bank_id: "c1"', '    bank_id: "c1"\n    ace_id: "2"'))
    history = home.root / "history" / "2030.beancount"
    before = history.read_bytes()
    with pytest.raises(bank_import.ImportProblem, match="ace_id"):
        home.run("transfers")
    assert history.read_bytes() == before


def test_joining_keeps_existing_posting_labels(home):
    two_halves(home)
    text = home.text().replace('"PAYMENT THANK YOU" ""', '"PAYMENT" "Acme\n  transfer; Acme"\n  ace_id: "3"')
    home.ledger(text.replace('    bank_id: "k1"', '''    bank_id: "k1"
    bank_date: 2030-02-10
    bank_text: "Acme payment"'''))
    assert home.run("transfers") == []
    (joined,) = home.entries()
    meta = joined.postings[1].meta
    assert (meta["ace_id"], meta["bank_id"]) == ("3", "k1")
    assert (meta["bank_date"], meta["bank_text"]) == (date(2030, 2, 10), "Acme payment")
    after = home.text()
    assert home.run("transfers") == [] and home.text() == after


def test_acemoney_entries_can_be_paired_by_hand(home):
    half = '2030-02-10 ! "TRANSFER" ""\n  ace_id: "{}"\n  ! Assets:Bank:{}  {} USD\n  Income:Uncategorized\n\n'
    home.ledger(half.format(1, "Checking", -50) + half.format(2, "Savings", 50) + half.format(3, "Savings", 50))
    accounts = [("Assets:Bank:Checking", "none"), ("Assets:Bank:Savings", "none")]
    home.config(*accounts)
    assert all("ace:1 " in q for q in home.run("transfers")) and len(home.entries()) == 3
    home.config(*accounts, extra='[transfers]\npairs = [["ace:1", "ace:3"]]\n')
    assert home.run("transfers") == [] and len(home.entries()) == 2
    home.run("transfers")


def test_a_transfer_across_new_year_moves_to_the_earlier_file(home):
    home.ledger("", 2031)
    two_halves(home, sent_on="20310102", got_on="20301231")
    assert "ONEBANK" in home.text(2031)
    home.run("transfers")
    assert home.text(2031) == "" and len(home.entries()) == 1


def test_a_transfer_never_moves_money_across_a_bank_balance(home):
    two_halves(home, sent_on="20300212", got_on="20300210")
    home.ledger(home.text() + "\n2030-02-11 balance Assets:Bank:Checking  0 USD\n")
    home.run("transfers")
    assert home.entries()[0].date == date(2030, 2, 12)


def test_a_transfer_is_not_dated_before_an_account_opened(home):
    (home.root / "accounts.beancount").write_text(ACCOUNTS.replace("2030-01-01 open Liabilities:Cards:One", "2030-02-12 open Liabilities:Cards:One"))
    two_halves(home, sent_on="20300210", got_on="20300212")
    home.run("transfers")
    (entry,) = home.entries()
    assert entry.date == date(2030, 2, 12) and entry.postings[0].meta["bank_date"] == date(2030, 2, 10)


# -- step 3: reconcile --


def test_reconcile_marks_only_what_is_proven(home):
    home.ledger("""\
2030-01-05 ! "Old and never matched" ""
  ace_id: "1"
  ! Assets:Bank:Checking  -10 USD
  ! Assets:Bank:Savings  10 USD

2030-01-06 ! "Shop" ""
  ace_id: "2"
  ! Assets:Bank:Checking  -5 USD
  ! Expenses:Food  5 USD

2030-01-07 * "One side reconciled in AceMoney" ""
  ace_id: "3"
  Assets:Bank:Checking  -1 USD
  ! Assets:Bank:Savings  1 USD
""")
    home.file("checking.qfx", qfx([("20300212", "-50.00", "c1", "ONEBANK AUTOPAY"), ("20300213", "-4.00", "c2", "MYSTERY TRANSFER")], "-70.00"))
    home.file("one.qfx", qfx([("20300210", "50.00", "k1", "PAYMENT"), ("20300331", "-3.00", "k2", "SHOP")], "47.00", "2222"))
    home.config(CHECKING, CARD)
    home.run("rows")
    home.run("transfers")
    assert home.run("reconcile") == []
    flags = {e.payee: e.flag for e in home.entries()}
    assert flags == {
        "Old and never matched": "!",  # nothing shows Savings has it
        "Shop": "*",  # a guessed category doesn't matter to the numbers
        "One side reconciled in AceMoney": "!",
        "ONEBANK AUTOPAY": "*",
        "MYSTERY TRANSFER": "!",  # where did it go?
        "SHOP": "*",
    }
    text = home.text()
    assert "2030-03-31 balance Assets:Bank:Checking  -70.00 ~ 0.00 USD" in text
    assert "2030-04-01 balance Liabilities:Cards:One  47.00 ~ 0.00 USD" in text  # after the row posted that day
    assert "  ! Expenses:Food  5 USD" in text and "  Assets:Bank:Checking  -5 USD" in text
    home.run("reconcile")
    assert home.text() == text
    assert not checks.ledger_problems(home.entries_all(), household.load(home.root / "main.beancount"))[1]["reconciled_without_proof"]


@pytest.mark.parametrize("posted, expected_day", [
    ("20300329", date(2030, 3, 30)),
    ("20300330", date(2030, 3, 31)),
])
def test_later_rows_cannot_extend_a_trusted_balance(home, posted, expected_day):
    home.file("checking-march.qfx", qfx([(posted, "50.00", "a", "ACME")], "50.00", as_of="20300330", end="20300330"))
    # April's balance predates the refund, so only the rows can be used. Together they leave the total unchanged.
    april = [("20300401", "-5.00", "b", "SHOP"), ("20300402", "5.00", "c", "REFUND")]
    home.file("checking-april.qfx", qfx(april, "45.00", as_of="20300401", start="20300401", end="20300430"))
    home.config(CHECKING)
    assert home.run("rows") == []
    assert home.run("reconcile") == []
    assert [(e.payee, e.flag) for e in home.entries()] == [("ACME", "*"), ("SHOP", "!"), ("REFUND", "!")]
    (balance,) = [e for e in home.entries_all() if isinstance(e, data.Balance)]
    assert (balance.date, balance.amount.number) == (expected_day, D("50.00"))


def test_an_estimate_is_never_reconciled(home, capsys):
    entry = """\
2030-02-{day} {flag} "Bus" ""{label}
  Assets:Bank:Checking  -5 USD
  Expenses:Food  5 USD
"""
    home.ledger(entry.format(day="01", flag="!", label='\n  estimated: "spread evenly"') + "\n" + entry.format(day="02", flag="!", label=""))
    home.file("checking.qfx", qfx([], "-10.00"))
    home.config(CHECKING)
    home.run("reconcile")
    assert [e.flag for e in home.entries()] == ["!", "*"]  # the account adds up, but only one of these is a record
    assert "an estimate, not a record" in capsys.readouterr().out


@pytest.mark.parametrize("ace_id", ["", '  ace_id: "9"\n'])
def test_check_finds_an_estimate_marked_reconciled(home, capsys, ace_id):
    home.ledger(f'2030-02-01 * "Bus" ""\n  estimated: "spread evenly"\n{ace_id}  Expenses:Food  5 USD\n  Equity:Opening\n')
    cli.main(["check", str(home.root / "main.beancount")])
    assert capsys.readouterr().err.count("reconciled_without_proof: 1, up from 0") == 1


def test_reconcile_stops_when_a_bank_disagrees_by_a_cent(home):
    home.file("checking.qfx", qfx([("20300212", "-50.00", "c1", "SHOP")], "-50.01"))
    home.config(CHECKING)
    home.run("rows")
    with pytest.raises(bank_import.ImportProblem, match=r"-50\.01.*-50\.00"):
        home.run("reconcile")


def test_check_finds_a_reconciled_entry_that_lost_its_proof(home, capsys):
    home.ledger('2030-02-01 * "Shop" ""\n  Assets:Bank:Checking  -5 USD\n  Expenses:Food\n')
    cli.main(["check", str(home.root / "main.beancount")])
    assert "reconciled_without_proof: 1, up from 0" in capsys.readouterr().err
    (home.root / "household.toml").unlink()
    cli.main(["check", str(home.root / "main.beancount")])
    assert "reconciled_without_proof" not in capsys.readouterr().err


# -- completeness --


SETTINGS = """\
[parts.paycheck]
when = ["Income:Wages"]
accounts = ["Income:Wages:Gross", "Expenses:Taxes"]
label = "paystub"
[parts.service]
payee = "^(paypal|venmo)$"
"""


@pytest.mark.parametrize("payee, labels, postings, want", [
    ("Acme", "", "Assets:Bank 7 USD|Income:Uncategorized", ["uncategorized"]),
    ("Acme", "", "Assets:Bank 7 USD|Income:Uncategorized:Paycheck", ["waiting"]),
    ("Acme", "", "Assets:Bank 7 USD|! Income:Gifts -7 USD", ["guessed"]),
    ("Acme", "", "Assets:Bank 7 USD|Income:Wages:Net", ["missing parts"]),
    ("Acme", "", "Assets:Bank 7 USD|Expenses:Taxes 3 USD|Income:Wages:Gross", ["missing parts"]),  # no pay stub
    ("Acme", 'paystub: "p1"', "Assets:Bank 7 USD|Expenses:Taxes 3 USD|Income:Wages:Gross", []),
    ("Acme", 'ace_id: "1"', "Assets:Bank 7 USD|Expenses:Taxes 3 USD|Income:Wages:Gross", []),  # split by hand in AceMoney
    ("Acme", 'accepted: "too old to find"', "Assets:Bank 7 USD|Income:Wages:Net", []),
    ("PayPal", "", "Assets:Bank -7 USD|Expenses:Food", ["missing parts"]),
    ("SQ *SHOP", "", "Assets:Bank -7 USD|Expenses:Food", ["unclear payee"]),
    ("", "", "Assets:Bank -7 USD|Expenses:Uncategorized", ["uncategorized", "unclear payee"]),
    ("AUTOPAY 9999", "", "Assets:Bank -7 USD|Liabilities:Card", []),  # a transfer has no category
])
def test_incomplete(tmp_path, payee, labels, postings, want):
    (tmp_path / "household.toml").write_text(SETTINGS)
    lines = [f'2030-01-02 * "{payee}" ""', *([f"  {labels}"] if labels else []), *(f"  {p}" for p in postings.split("|"))]
    names = {p.lstrip("! ").split()[0] for p in postings.split("|")}
    entries, errors, _ = loader.load_string("\n".join([*(f"2030-01-01 open {n}" for n in names), *lines]))
    assert not errors
    assert status.incomplete(entries[-1], household.load(tmp_path / "main.beancount")) == want


def test_incomplete_command_and_limits(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    ledger.write_text('2030-01-01 open Assets:Bank\n  owner: "Sam"\n2030-01-01 open Income:Uncategorized:Paycheck\n'
                      '2030-01-02 ! "Acme" "Pay"\n  Assets:Bank  7 USD\n  Income:Uncategorized:Paycheck\n')
    assert cli.main(["incomplete", str(ledger)]) == 0
    assert "1 incomplete; waiting 1" in capsys.readouterr().out
    assert cli.main(["incomplete", str(ledger), "--since", "2030-02-01"]) == 0
    assert "0 incomplete" in capsys.readouterr().out
    assert cli.main(["check", str(ledger)]) == 0  # shown, but only fails once you set a limit
    assert "waiting_for_details 1" in capsys.readouterr().out
    limits = tmp_path / "checks.toml"
    limits.write_text("waiting_for_details = 0")
    assert cli.main(["check", str(ledger), "--limits", str(limits)]) == 1


@pytest.mark.parametrize("text, reason", [
    ("[parts.a]\naccounts = ['Income:A']", "needs 'when' or 'payee'"), ("[parts.a]\nwhen = ['Income:A']\nneeds = 1", "unknown field"),
    ("[parts.a]\npayee = '('", "valid pattern"), ("[parts.a]\nwhen = ['A']\nlabel = 'nope'", "unknown label"), ("statements = 'Assets'", "list of text"),
])
def test_bad_settings_are_explained(tmp_path, text, reason):
    (tmp_path / "household.toml").write_text(text)
    with pytest.raises(household.SettingsError, match=reason):
        household.load(tmp_path / "main.beancount")


# -- editing --


def test_a_bad_edit_puts_every_file_back(home):
    home.ledger('2030-01-02 * "A" ""\r\n  Assets:Bank:Checking  -5 USD\r\n  Expenses:Food\r\n')
    before = (home.root / "history" / "2030.beancount").read_bytes()
    home.ledger("", 2032)
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    ledger.insert(date(2030, 1, 3), "2030-01-03 balance Assets:Bank:Checking  1 USD")
    ledger.insert(date(2031, 1, 3), '2031-01-03 * "New year" ""\n  Assets:Bank:Checking  0 USD\n  Expenses:Food')
    ledger.insert(date(2032, 1, 3), "2032-01-03 balance Assets:Bank:Savings  0 USD")
    with pytest.raises(ledger_edit.EditError, match="nothing was changed"):
        ledger.write()
    assert (home.root / "history" / "2030.beancount").read_bytes() == before
    assert not (home.root / "history" / "2031.beancount").exists()
    empty = home.root / "history" / "2032.beancount"
    assert empty.is_file() and empty.read_bytes() == b""

    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    ledger.flag(ledger.transactions[0], "!")
    ledger.write()
    assert (home.root / "history" / "2030.beancount").read_bytes() == before.replace(b"*", b"!")  # Windows line endings stay


def test_refuses_to_write_over_someone_elses_change(home):
    home.ledger('2030-01-02 * "A" ""\n  Assets:Bank:Checking  -5 USD\n  Expenses:Food\n')
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    ledger.flag(ledger.transactions[0], "!")
    home.ledger(home.text() + "; typed meanwhile\n")
    with pytest.raises(ledger_edit.EditError, match="changed since"):
        ledger.write()
    assert "typed meanwhile" in home.text()


@pytest.mark.parametrize("contents", [b"", b"; Acme added this year\r\n"])
def test_refuses_to_overwrite_a_year_created_after_insert(home, contents):
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    ledger.insert(date(2030, 1, 3), "2030-01-03 balance Assets:Bank:Checking  0 USD")
    ledger.insert(date(2031, 1, 3), "2031-01-03 balance Assets:Bank:Checking  0 USD")
    new_year = home.root / "history" / "2031.beancount"
    new_year.write_bytes(contents)
    with pytest.raises(ledger_edit.EditError, match=r"2031\.beancount.*changed since"):
        ledger.write()
    assert new_year.is_file() and new_year.read_bytes() == contents
    assert (home.root / "history" / "2030.beancount").read_bytes() == b""


def test_a_year_created_during_the_write_is_left_alone(home, monkeypatch):
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    ledger.insert(date(2031, 1, 3), "2031-01-03 balance Assets:Bank:Checking  0 USD")
    new_year = home.root / "history" / "2031.beancount"
    encode = ledger._bytes

    def create_after_checks(name, text):
        new_year.write_bytes(b"; Acme got here first\r\n")
        return encode(name, text)

    monkeypatch.setattr(ledger, "_bytes", create_after_checks)
    with pytest.raises(ledger_edit.EditError, match=r"2031\.beancount.*changed since"):
        ledger.write()
    assert new_year.is_file() and new_year.read_bytes() == b"; Acme got here first\r\n"


@pytest.mark.parametrize("year", [2030, 2031])  # originally empty or absent
@pytest.mark.parametrize("replace", [False, True])
def test_rollback_leaves_other_writes_during_validation_alone(home, monkeypatch, year, replace):
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    entry = f"{year}-01-03 balance Assets:Bank:Checking  1 USD"
    ledger.insert(date(year, 1, 3), entry)
    path = home.root / "history" / f"{year}.beancount"
    expected = (entry + "\n").encode() if replace else b"; Acme edited this year\r\n"
    load = ledger_edit.load

    def edit_then_load(main):
        if replace:  # Different file with identical bytes.
            other = path.with_suffix(".tmp")
            other.write_bytes(expected)
            other.replace(path)
        else:  # Same file with different bytes.
            path.write_bytes(expected)
        return load(main)

    monkeypatch.setattr(ledger_edit, "load", edit_then_load)
    with pytest.raises(ledger_edit.EditError, match="nothing was changed"):
        ledger.write()
    assert path.is_file() and path.read_bytes() == expected


def test_editing_a_copy_never_touches_the_original(home, tmp_path_factory):
    """Beancount's cache is copied along with the folder, and names the original's files."""
    home.ledger('2030-01-02 * "A" ""\n  Assets:Bank:Checking  -5 USD\n  Expenses:Food\n')
    original, before = home.root / "main.beancount", home.text()
    (home.root / ".main.beancount.picklecache").write_bytes(pickle.dumps(loader.load_file(str(original))))
    copy = tmp_path_factory.mktemp("copy") / "ledger"
    shutil.copytree(home.root, copy)
    assert loader.load_file(str(copy / "main.beancount"))[2]["include"][0].startswith(str(home.root))  # the trap
    ledger = ledger_edit.Ledger(copy / "main.beancount")
    ledger.flag(ledger.transactions[0], "!")
    ledger.write()
    assert home.text() == before
    assert (copy / "history" / "2030.beancount").read_text() == before.replace("*", "!")


def test_refuses_to_lose_a_comment(home):
    home.ledger('2030-01-02 * "A" ""\n  Assets:Bank:Checking  -5 USD  ; ask Sam\n  Expenses:Food\n')
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    with pytest.raises(ledger_edit.EditError, match="comment"):
        ledger.delete(ledger.transactions[0])


@pytest.mark.parametrize("bank_id", [r'"a\"b"', r'"a\\"'])
def test_refuses_a_comment_after_an_escaped_bank_id(home, bank_id):
    home.ledger('2030-01-02 * "Acme" ""\n  Assets:Bank:Checking  -5 USD\n'
                f'    bank_id: {bank_id}  ; keep "this note"\n  Expenses:Food\n')
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    (txn,) = ledger.transactions
    with pytest.raises(ledger_edit.EditError, match="can't copy this label"):
        ledger.labels(txn.postings[0])
    with pytest.raises(ledger_edit.EditError, match="comment"):
        ledger.delete(txn)


def test_refuses_to_copy_only_the_first_line_of_a_bank_id(home):
    home.ledger('2030-01-02 * "Acme" ""\n  Assets:Bank:Checking  -5 USD\n'
                '    bank_id: "first\n    second"\n  Expenses:Food\n')
    ledger = ledger_edit.Ledger(home.root / "main.beancount")
    with pytest.raises(ledger_edit.EditError, match="can't copy this label"):
        ledger.labels(ledger.transactions[0].postings[0])


def test_command_reports_a_problem_without_a_traceback(home, capsys):
    assert cli.main(["bank", "rows", str(home.root / "missing.toml")]) == 1
    assert "PROBLEM" in capsys.readouterr().err
    home.file("checking.qfx", qfx([("20300102", "-1.00", "a", "A")], "-1.00"))
    home.config(CHECKING)
    assert cli.main(["bank", "rows", str(home.root / "import.toml")]) == 0
    assert "nothing was changed" in capsys.readouterr().out and home.text() == ""


def test_example_settings_load():
    assert len(bank_import.load_config("examples/import.toml").accounts) == 4
    assert set(household.load("x", "examples/household.toml").parts) == {"paycheck", "service"}


def test_a_purchase_entered_first_keeps_its_labels_when_the_bank_record_arrives(home, capsys):
    (home.root / "household.toml").write_text('statements = ["Liabilities"]\n[businesses.music]\nname = "Music"\nowner = "Sam"\n')
    ledger = ["--ledger", str(home.root / "main.beancount")]
    assert cli.main(["business", "add", "2030-02-03", "25", "Acme", *ledger, "--from", "Liabilities:Cards:One", "--category", "Expenses:Food",
                     "--business", "music", "--purpose", "Rehearsal lunch", "--today", "2030-02-04"]) == 0
    home.file("one.qfx", qfx([("20300205", "-25.00", "a", "ACME 0042")], "-25.00", number="2222"))
    home.config(("Liabilities:Cards:One", "one.qfx"))
    assert home.run("rows") == home.run("reconcile") == []
    entry, = home.entries()
    assert (entry.flag, entry.payee, entry.postings[0].meta["bank_id"]) == ("*", "Acme", "a")
    assert entry.postings[1].meta["business"] == "music" and entry.postings[1].meta["purpose"] == "Rehearsal lunch"
    capsys.readouterr()
    assert cli.main(["business", "report", "2030", *ledger]) == 0
    assert "$25" in (out := capsys.readouterr().out) and "not confirmed" not in out


def test_a_shared_cost_and_its_repayment_match_the_bank_records(home):
    (home.root / "household.toml").write_text('statements = ["Assets:Bank", "Liabilities"]\nowed_account = "Assets:Owed"\n')
    with (home.root / "accounts.beancount").open("a") as f:
        f.write("2030-01-01 open Assets:Owed\n")
    file, day = ["--file", str(home.root / "due.json")], ["--today", "2030-02-08"]
    assert cli.main(["due", "ledger", str(home.root / "main.beancount"), *file]) == 0
    assert cli.main(["due", "shared", "2030-02-01", "120", "Acme Diner", "Dinner", "--paid-from", "Liabilities:Cards:One", "--category",
                     "Expenses:Food", "--share", "Pat", "80", "--owner", "Sam", "--by", "2030-03-01", *file, *day]) == 0
    assert cli.main(["due", "paid", "dinner", "80", "--by", "Pat", "--to", "Assets:Bank:Checking", *file, *day]) == 0
    home.file("one.qfx", qfx([("20300203", "-120.00", "a", "ACME DINER 0042")], "-120.00", "2222"))
    home.file("checking.qfx", qfx([("20300209", "80.00", "b", "TRANSFER FROM PAT")], "80.00"))
    home.config(CARD, CHECKING)
    home.run("rows")
    cost, repayment = home.entries()
    assert (cost.postings[0].meta["bank_id"], repayment.postings[0].meta["bank_id"]) == ("a", "b")
    assert [p.meta["from"] for p in cost.postings if p.account == "Assets:Owed"] == ["Pat"] and cost.links == repayment.links == {"dinner"}
