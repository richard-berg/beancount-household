"""Yearly reports for made-up businesses."""

from decimal import Decimal, localcontext
from pathlib import Path

import pytest
from beancount import loader
from beancount.core import data

from beancount_household import cli, labels

EXAMPLES = Path(__file__).parents[1] / "examples"
MAIN = "main.beancount"
SETTINGS = """\
[businesses.music]
name = "Music"
owner = "Sam"
"""
ACCOUNTS = """\
2030-01-01 open Assets:Checking
2030-01-01 open Liabilities:Cards:Example5
2030-01-01 open Expenses:Parking
2030-01-01 open Expenses:Music
  tax_line: "Supplies"
2030-01-01 open Income:Performing
"""
REPORT = ["business", "report", "2030"]


def snapshot(folder):
    return {path: path.read_bytes() if path.is_file() else None for path in folder.rglob("*")}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "household.toml").write_text(SETTINGS)
    path = tmp_path / MAIN
    path.write_text(ACCOUNTS)
    return path


def test_worked_example(ledger, capsys):
    ledger.write_bytes((EXAMPLES / MAIN).read_bytes())
    Path("household.toml").write_bytes((EXAMPLES / "household.toml").read_bytes())
    assert cli.main(["check", MAIN]) == 0
    capsys.readouterr()
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 0
    output = capsys.readouterr()
    assert not output.err
    assert [" ".join(s.split()) for s in output.out.splitlines() if s.strip()] == [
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
    assert snapshot(ledger.parent) == before


def test_report_preserves_exact_postings_and_sums(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-02-01 * "Acme Choir"
  business: "music"
  Assets:Checking    10000000000000000000000000000 USD
  Income:Performing -10000000000000000000000000000 USD
2030-03-01 * "Acme Choir"
  business: "music"
  Assets:Checking     0.1234567890123456789012345678 USD
  Income:Performing  -0.1234567890123456789012345678 USD
""")
    with localcontext(prec=28):
        assert cli.main(REPORT) == 0
    result = capsys.readouterr()
    assert "Profit $10,000,000,000,000,000,000,000,000,000.1234567890123456789012345678" in " ".join(result.out.split())
    assert not result.err


def test_report_does_not_touch_a_loader_cache(ledger, capsys):
    ledger.write_text(ACCOUNTS)
    Path(".main.beancount.picklecache").write_bytes(b"Acme cache placeholder")
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 0
    assert not capsys.readouterr().err
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("account", ["Assets:Checking", "Expenses:Music"])
def test_generated_padding_has_no_business_labels(ledger, capsys, account):
    ledger.write_text(ACCOUNTS + f"""\
2030-01-01 open Equity:Opening
2030-01-01 pad {account} Equity:Opening
  business: "music"
2030-01-02 balance {account}  2 USD
  business: "music"
""")
    entries, errors, _ = loader.load_file(ledger)
    assert not errors
    generated, = (t for t in entries if isinstance(t, data.Transaction))
    assert generated.postings[0].meta["business"] == "music"
    assert cli.main(REPORT) == 0
    output = capsys.readouterr()
    assert not output.err
    assert "Expenses $0" in " ".join(output.out.split())
    assert "To fix" not in output.out and "$2" not in output.out


def test_missing_details_do_not_merge_with_named_groups(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-01-01 open Expenses:Scores
  tax_line: "No tax form line yet"
2030-03-01 * "Acme Choir" "Concert"
  business: "music"
  Assets:Checking     70 USD
  Income:Performing  -50 USD
    client: "No client yet"
  Income:Performing  -20 USD
2030-03-02 * "Acme Music" "Scores"
  business: "music"
  purpose: "Concert"
  receipt: "email"
  added: 2030-03-02
  Assets:Checking    -13 USD
  Expenses:Scores     10 USD
  Expenses:Parking     3 USD
""")
    assert cli.main(REPORT) == 0
    output = capsys.readouterr()
    assert not output.err
    lines = [" ".join(line.split()) for line in output.out.splitlines() if line.strip()]
    assert lines[1:8] == [
        "Income $70", '"No client yet" $50', "No client yet $20",
        "Expenses $13", '"No tax form line yet" $10', "No tax form line yet $3", "Profit $57",
    ]
    assert lines[8:-1] == ["To fix", "2030-03-01 Acme Choir, $20: no client", "2030-03-02 Acme Music, $3: no tax form line"]


def test_paying_account_does_not_change_report(ledger, capsys):
    outputs = []
    for account in ("Assets:Checking", "Liabilities:Cards:Example5"):
        ledger.write_text(ACCOUNTS + f"""\
2030-03-01 ! "Acme" "Concert"
  business: "music"
  {account}  -34.56 USD
  Expenses:Music
""")
        assert cli.main(REPORT) == 0
        outputs.append(capsys.readouterr())
    assert outputs[0] == outputs[1] and "$34.56" in outputs[0].out
    assert "no purpose; no receipt; no added date; not confirmed by the bank yet" in outputs[0].out


def test_posting_overrides_two_businesses_and_filter(ledger, capsys):
    Path("household.toml").write_text(SETTINGS + """\
[businesses.art]
name = "Art"
owner = "Pat"
""")
    ledger.write_text(ACCOUNTS + """\
2030-02-01 * "Acme" "Shared order"
  business: "music"
  purpose: "Scores"
  receipt: "email"
  added: 2030-02-02
  Assets:Checking  -76 USD
  Expenses:Music    10 USD
  Expenses:Music    15 USD
    business: "art"
    purpose: "Sketches"
    receipt: "folder"
    added: 2030-04-03
  Expenses:Music    51 USD
    business: "none"
2030-05-01 * "Acme" "Customers"
  business: "art"
  client: "Acme Art"
  Assets:Checking     86 USD
  Income:Performing  -33 USD
  Income:Performing  -53 USD
    business: "music"
    client: "Acme Choir"
""")
    assert cli.main(REPORT) == 0
    output = capsys.readouterr()
    assert not output.err
    music, art = output.out.split("Art (Pat), 2030")
    assert "Music (Sam), 2030" in music and "Acme Choir" in music and "Acme Art" not in music
    assert "$53" in music and "$10" in music and "$43" in music and "To fix" not in music
    assert "Acme Art" in art and "Acme Choir" not in art
    assert "$33" in art and "$15" in art and "$18" in art and "labelled 61 days" in art
    assert "$51" not in output.out
    assert cli.main([*REPORT, "--business", "music"]) == 0
    result = capsys.readouterr()
    assert result.out.startswith(music) and "Art" not in result.out and not result.err
    assert cli.main([*REPORT, "--business", "unknown"]) == 1
    result = capsys.readouterr()
    assert not result.out and "no business" in result.err


def test_days_60_and_61_and_year_boundaries(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-12-31 * "Acme Scores" "Scores"
  business: "music"
  added: 2031-03-01
  purpose: "Concert"
  receipt: "email"
  Assets:Checking  -9 USD
  Expenses:Music    7 USD
  Expenses:Music    2 USD
    added: 2031-03-02
2031-01-01 * "Acme Choir" "Concert"
  business: "music"
  Assets:Checking     400 USD
  Income:Performing  -400 USD
""")
    assert cli.main(REPORT) == 0
    out = capsys.readouterr()
    assert not out.err and "Acme Choir" not in out.out and "$9" in out.out
    assert "$2: labelled 61 days" in out.out and "60 days" not in out.out and "$7:" not in out.out
    assert cli.main(["business", "report", "2031"]) == 0
    out = capsys.readouterr()
    assert not out.err and "Acme Scores" not in out.out and "$9" not in out.out
    assert "2031-01-01 Acme Choir, $400: no client" in out.out
    assert "No client yet $400" in " ".join(out.out.split())


def test_closest_tax_line_and_refunds(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-01-01 open Expenses:Music:Scores
2030-01-01 open Expenses:Music:Scores:Paper
  tax_line: "Paper"
2030-01-01 open Expenses:Music:Scores:Paper:Acme
2030-01-01 open Expenses:MusicOther
2030-03-02 * "Acme" "Refunds"
  business: "music"
  Assets:Checking                      60 USD
  Expenses:Music:Scores               -10 USD
  Expenses:Music:Scores:Paper:Acme    -20 USD
  Expenses:MusicOther                 -30 USD
""")
    assert cli.main(REPORT) == 0
    out = capsys.readouterr()
    assert not out.err
    summary = " ".join(out.out.split())
    assert "Supplies $-10" in summary and "Paper $-20" in summary and "No tax form line yet $-30" in summary
    assert "Profit $60" in summary
    assert out.out.split("To fix\n")[1].split("\n\n")[0].strip() == "2030-03-02 Acme, $-30: no tax form line"


@pytest.mark.parametrize(("bad_label", "message"), [
    ('business: "musik"', "no business called 'musik'"),
    ("business: TRUE", "quoted business key"),
    ('purpose: " "', "must not be empty"),
    ("purpose: Expenses:Music", "quoted text"),
    ("receipt: USD", "quoted text"),
    ('added: "2030-01-02"', "needs a date"),
    ("client: 3 USD", "quoted text"),
    ('tax_line: "Supplies"', "only for accounts"),
])
def test_bad_label_does_not_hide_good_entries(ledger, capsys, bad_label, message):
    ledger.write_text(ACCOUNTS + f"""\
2030-02-02 * "Acme Music" "Scores"
  business: "music"
  Assets:Checking -23 USD
  Expenses:Music   23 USD
    {bad_label}
2030-02-03 * "Acme Choir" "Concert"
  business: "music"
  client: "Acme Choir"
  Assets:Checking    200 USD
  Income:Performing -200 USD
""")
    assert not loader.load_file(ledger)[1]
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert "2030-02-02 Acme Music" in out.err and message in out.err and str(ledger) in out.err
    assert "Acme Choir" in out.out and "$200" in out.out and "doesn't decide" in out.out
    if bad_label.startswith("business:"):
        assert "$23" not in out.out
    assert snapshot(ledger.parent) == before


def test_transaction_and_account_label_errors(ledger, capsys):
    ledger.write_text(ACCOUNTS.replace('tax_line: "Supplies"', "tax_line: USD") + """\
pushmeta added: "2030-01-02"
2030-01-02 * "Acme Scores"
  business: "music"
  purpose: FALSE
  Assets:Checking -2 USD
  Expenses:Music   2 USD
popmeta added:
""")
    assert cli.main(REPORT) == 1
    output = capsys.readouterr()
    assert output.err.count("2030-01-02 Acme Scores") == 3
    assert "label 'added' needs a date" in output.err
    assert "label 'purpose' needs quoted text" in output.err
    assert "label 'tax_line' needs quoted text" in output.err
    assert "No tax form line yet $2" in " ".join(output.out.split())


def test_wrong_posting_and_currency_problems(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-01-01 open Equity:Opening
2030-01-02 * "Acme Currency" "Orders"
  business: "music"
  Assets:Checking -5 EUR
  Expenses:Music   5 EUR
  Assets:Checking  20 CAD
  Income:Performing -20 CAD
  Liabilities:Cards:Example5 -9 USD
    business: "music"
  Expenses:Music   9 USD
2030-01-03 * "Acme Transfer"
  Equity:Opening -5 USD
    business: "music"
  Assets:Checking 5 USD
    business: "none"
2030-01-04 * "Acme Personal" "Personal order"
  Assets:Checking -42 EUR
  Expenses:Music   42 EUR
2031-01-01 * "Acme Next Year"
  business: "missing"
  Expenses:Music   0 USD
""")
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert out.err.count("2030-01-02 Acme Currency") == 3
    assert out.err.count("2030-01-03 Acme Transfer") == 2
    for problem in ("EUR", "CAD", "Liabilities:Cards:Example5", "Equity:Opening", "Assets:Checking"):
        assert problem in out.err
    assert "Acme Personal" not in out.err and "Next Year" not in out.err
    assert "Expenses $9" in " ".join(out.out.split()) and "Income $0" in " ".join(out.out.split())
    assert "$5" not in out.out and "$20" not in out.out


def test_duplicate_posting_label_is_a_ledger_error(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-02-02 * "Acme Music" "Scores"
  business: "music"
  Assets:Checking -23 USD
  Expenses:Music   23 USD
    purpose: "Acme"
    purpose: "Acme"
""")
    assert loader.load_file(ledger)[1]
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert not out.out and "Duplicate" in out.err and "purpose" in out.err
    assert snapshot(ledger.parent) == before


def test_duplicate_tax_line_is_a_label_problem(ledger, capsys):
    ledger.write_text(ACCOUNTS.replace('tax_line: "Supplies"', 'tax_line: "Supplies"\n  tax_line: "Paper"') + """\
2030-01-02 * "Acme Music" "Scores"
  business: "music"
  Assets:Checking -4 USD
  Expenses:Music   4 USD
""")
    assert not loader.load_file(ledger)[1]
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert "2030-01-02 Acme Music" in out.err and "label 'tax_line' given twice" in out.err
    assert "No tax form line yet $4" in " ".join(out.out.split())


def test_misspelt_and_misplaced_business_labels_are_not_silent(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-01-01 open Expenses:Scores
  business: "music"
2030-02-02 * "Acme Music" "Scores"
  unrelated: 2030
  Assets:Checking -23 USD
  Expenses:Scores  23 USD
    buisness: "music"
""")
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert out.err.count("2030-02-02 Acme Music") == 2
    assert "label 'business' on account" in out.err and "did you mean 'business'?" in out.err
    assert "unrelated" not in out.err and "$23" not in out.out


def test_shared_label_error_is_reported_once_per_transaction(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-01-01 commodity USD
  purpose: "Scores"
2030-01-02 * "Acme Music" "Scores"
  business: "music"
  Assets:Checking -4 USD
  Expenses:Music   4 USD
2030-01-03 * "Acme Parking" "Concert"
  business: "music"
  Assets:Checking -5 USD
  Expenses:Parking 5 USD
""")
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert out.err.count("label 'purpose' on commodity") == 2
    assert "Acme Music" in out.err and "Acme Parking" in out.err
    assert "Expenses $9" in " ".join(out.out.split())


def test_offsetting_large_amounts_keep_a_small_expense(ledger, capsys):
    big = "10000000000000000000000000000"
    ledger.write_text(ACCOUNTS + "".join(f"""\
2030-02-0{day} * "Acme Music" "Scores"
  business: "music"
  Assets:Checking  {-Decimal(amount):f} USD
  Expenses:Music   {amount} USD
""" for day, amount in enumerate((big, "0.01", "-" + big), start=1)))
    with localcontext(prec=28):
        assert cli.main(REPORT) == 0
    result = capsys.readouterr()
    summary = " ".join(result.out.split())
    assert "Expenses $0.01" in summary and "Supplies $0.01" in summary and "Profit $-0.01" in summary
    assert not result.err


def test_ledger_and_settings_options(ledger, tmp_path, capsys, monkeypatch):
    Path("household.toml").write_text("invalid")
    books, other = tmp_path / "other", tmp_path / "other.toml"
    books.mkdir()
    other.write_text(SETTINGS)
    (books / "books.beancount").write_text(ACCOUNTS)
    (books / "household.toml").write_text("invalid")
    monkeypatch.setenv("ACME_BOOKS", str(books))
    args = [*REPORT, "--ledger", "$ACME_BOOKS/books.beancount"]
    assert cli.main([*args, "--settings", str(other)]) == 0
    assert "Music (Sam)" in capsys.readouterr().out
    assert cli.main(args) == 1
    out = capsys.readouterr()
    assert "household.toml" in out.err and not out.out


@pytest.mark.parametrize("text", [None, 'include "missing.beancount"\n' + ACCOUNTS, ACCOUNTS + "2030-06-01 balance Expenses:Parking  1 USD\n"])
def test_ledger_with_errors_gets_no_report(ledger, capsys, text):
    ledger.unlink() if text is None else ledger.write_text(text)
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert not out.out and "PROBLEM" in out.err
    assert snapshot(ledger.parent) == before


def test_change_between_reading_amounts_and_labels(ledger, monkeypatch, capsys):
    ledger.write_bytes((EXAMPLES / "main.beancount").read_bytes())
    check = labels.checked_scopes

    def edit_then_check(*args, **kwargs):
        ledger.write_bytes(b"; Acme note\n" + ledger.read_bytes())
        return check(*args, **kwargs)

    monkeypatch.setattr(labels, "checked_scopes", edit_then_check)
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert "changed" in out.err and not out.out
