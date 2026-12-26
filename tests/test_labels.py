"""All ledger entries and settings here are made up."""

from pathlib import Path

import pytest
from beancount import loader

from beancount_household import checks, cli

SETTINGS = """\
[businesses.music]
name = "Music"
owner = "Sam"

[labels.vintage]
on = ["posting"]
type = "number"
"""


def test_worked_example(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    (tmp_path / "household.toml").write_text(SETTINGS)
    ledger.write_text("""\
2030-01-01 open Liabilities:Cards:Example5 USD
  owner: "Sam"
  renews: "soonish"
  anual_fee: 95 USD
2030-01-01 open Expenses:Music USD
  tax_line: "Supplies"
  tax_line: "Other"

2030-04-02 * "Acme Music" "Scores"
  renews: 2031-01-15
  Liabilities:Cards:Example5  -45 USD
  Expenses:Music               45 USD
    business: "musik"
""")
    assert not loader.load_file(ledger)[1]
    assert cli.main(["check", str(ledger)]) == 1
    assert capsys.readouterr().err.splitlines() == [
        f"PROBLEM {ledger}:3: label 'renews' needs a date",
        f"PROBLEM {ledger}:4: unknown label 'anual_fee'; did you mean 'annual_fee'?",
        f"PROBLEM {ledger}:7: label 'tax_line' given twice (first on line 6)",
        f"PROBLEM {ledger}:10: label 'renews' on transaction is only for accounts",
        f"PROBLEM {ledger}:13: label 'business': no business called 'musik'",
    ]


@pytest.mark.parametrize(("label", "typo"), [
    ("vat", "vaz"),
    ("id", "iz"),
    ("vat", "vta"),
    ("coco", "cco"),
    ("ccy", "cycy"),
])
def test_short_household_label_suggestion(tmp_path, capsys, label, typo):
    ledger = tmp_path / "main.beancount"
    (tmp_path / "household.toml").write_text(f'[labels.{label}]\non = ["account"]\ntype = "number"\n')
    ledger.write_text(f"2030-01-01 open Expenses:Music\n  {typo}: 5\n")
    assert cli.main(["check", str(ledger)]) == 1
    assert capsys.readouterr().err == f"PROBLEM {ledger}:2: unknown label '{typo}'; did you mean '{label}'?\n"

    ledger.write_text(f"2030-01-01 open Expenses:Music\n  {label}: 5\n")
    assert cli.main(["check", str(ledger)]) == 0
    assert not capsys.readouterr().err


def test_near_miss_with_repeated_letters(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
2030-01-01 open Expenses:Music
2030-01-02 * "Acme"
  Expenses:Music  0 USD
    momo: "Scores"
""")
    assert cli.main(["check", str(ledger)]) == 1
    assert capsys.readouterr().err == f"PROBLEM {ledger}:4: unknown label 'momo'; did you mean 'memo'?\n"


def test_duplicate_scopes_in_includes(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text('include "accounts.beancount"\n')
    accounts = tmp_path / "accounts.beancount"
    accounts.write_text("""\
include "history-*.beancount"
2030-01-01 open Expenses:Music
  owner: "Sam"
  owner: "Sam"
2030-01-01 commodity USD
  name: "Dollars"
  name: "Dollars"
""")
    history = tmp_path / "history-2030.beancount"
    history.write_text("""\
2030-01-02 * "Acme"
  owner: "Sam"
  owner: "Sam"
  ! Expenses:Music   5 USD
    owner: "Sam"
    ; same label again
    owner: "Sam"
  Expenses:Music    -5 USD
    owner: "Sam"
""")
    problems, *_ = checks.run(ledger)
    assert problems == [
        f"{accounts}:4: label 'owner' given twice (first on line 3)",
        f"{accounts}:7: label 'name' given twice (first on line 6)",
        f"{history}:3: label 'owner' given twice (first on line 2)",
        f"{history}:7: label 'owner' given twice (first on line 5)",
    ]


def test_labels_are_always_problems(tmp_path):
    ledger, limits = tmp_path / "main.beancount", tmp_path / "limits.toml"
    ledger.write_text('2030-01-01 open Assets:Bank\n  owner: "  "\n')
    limits.write_text("labels = 1\n")
    problems, _, counts, _ = checks.run(ledger, limits)
    assert len(problems) == 1 and f"{ledger}:2: label 'owner'" in problems[0]
    assert "labels" not in counts


def test_no_settings_owner_plugin_and_multiline_text(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
plugin "beancount_household.plugins.owner"
2030-01-01 commodity USD
  name: "Dollars"
2030-01-01 open Assets:Bank USD
  name: "Acme
  name: still part of the name
  typo: also text"
  owner: "Sam"
  number: "1111"
  note: "Acme"
  renews: 2031-01-15
  annual_fee: 95 USD
  tax_line: "Supplies"
2030-01-01 open Expenses:Music USD
2030-01-01 balance Assets:Bank  0 USD
  ignored: TRUE
  ignored: FALSE
2030-01-01 note Assets:Bank "Acme"
  owner: 12
2030-01-02 * "Acme"
  ace_id: "acme"
  paystub: "Acme"
  bank_id: "acme"
  number: "1111"
  owner: "Sam"
  business: "none"
  purpose: "Scores"
  client: "Acme"
  from: "Acme"
  added: 2030-01-02
  receipt: "Scores"
  Assets:Bank  -45 USD
  Expenses:Music
    memo: "Acme"
    business: "none"
    purpose: "Scores"
    client: "Acme"
    from: "Acme"
    added: 2030-01-02
    receipt: "Scores"
""")
    assert cli.main(["check", str(ledger)]) == 0
    output = capsys.readouterr()
    assert output.out == "1 transactions; import_discrepancies 0, uncategorized 0\n"
    assert not output.err


@pytest.mark.parametrize(("kind", "right", "wrong", "message"), [
    ("text", '"Acme"', "95", "quoted text"),
    ("text", '"Acme"', "USD", "quoted text"),
    ("text", '"Acme"', '"   "', "empty"),
    ("text", '"Acme"', "#Acme", "quoted text"),
    ("text", '"Expenses:Music"', "Expenses:Music", "quoted text"),
    ("date", "2031-01-15", '"2031-01-15"', "date"),
    ("amount", "95 USD", "95", "amount"),
    ("amount", "95 A", "95", "amount"),
    ("number", "95", "95 A", "number"),
    ("amount", "(100 - 5) USD", "USD", "amount"),
    ("amount", "0 USD", '"95 USD"', "amount"),
    ("number", "0", "95 USD", "number"),
    ("number", "(1 + 2) / 3", '"1"', "number"),
    ("number", "-1.5", "TRUE", "number"),
    ("yes/no", "TRUE", '"TRUE"', "TRUE or FALSE"),
    ("yes/no", "FALSE", "1", "TRUE or FALSE"),
    ("account", "Expenses:Music", '"Expenses:Other"', "account"),
    ("account", '"Expenses:Music"', "Expenses:Other", "account"),
    ("business", '"music"', '"other"', "no business"),
    ("business", '"none"', "#music", "business"),
    ("business", '"music"', "FALSE", "business"),
])
def test_types(tmp_path, kind, right, wrong, message):
    ledger = tmp_path / "main.beancount"
    (tmp_path / "household.toml").write_text(SETTINGS + f"""
[labels.detail]
on = ["account", "commodity"]
type = "{kind}"
""")
    ledger.write_text(f"""\
2030-01-01 commodity USD
  detail: {right}
2030-01-01 open Expenses:Music
  detail: {wrong}
2030-01-01 open Expenses:OtherMusic
  detail:
""", newline="\n")  # Beancount rejects "95 A" before a Windows line ending
    assert not loader.load_file(ledger)[1]
    problems, *_ = checks.run(ledger)
    assert len(problems) == 2
    assert problems[0].startswith(f"{ledger}:4: label 'detail'") and message in problems[0]
    assert problems[1].startswith(f"{ledger}:6: label 'detail'") and "empty" in problems[1]


def test_settings_override_and_custom_places(tmp_path, capsys):
    ledger, custom = tmp_path / "main.beancount", tmp_path / "other.toml"
    (tmp_path / "household.toml").write_text("[unknown]")
    custom.write_text(SETTINGS.replace("music", "acme-music") + """
[labels.vat]
on = ["account"]
type = "number"
""")
    ledger.write_text("""\
2030-01-01 open Expenses:Music
2030-01-02 txn "Acme"
  business: "acme-music"
  vintage: 2030
  Expenses:Music  0 USD
    vintage: 2030
    vintag: 2030
2030-01-03 open Expenses:Scores
  vaz: 5
""")
    assert cli.main(["check", "--settings", str(custom), str(ledger)]) == 1
    assert capsys.readouterr().err.splitlines() == [
        f"PROBLEM {ledger}:4: label 'vintage' on transaction is only for postings",
        f"PROBLEM {ledger}:7: unknown label 'vintag'; did you mean 'vintage'?",
        f"PROBLEM {ledger}:9: unknown label 'vaz'; did you mean 'vat'?",
    ]
    fixed = ledger.read_text().replace("  vintage: 2030\n", "", 1).replace("    vintag: 2030\n", "")
    ledger.write_text(fixed.replace("vaz:", "vat:"))
    assert cli.main(["check", str(ledger), "--settings", str(custom)]) == 0
    assert not capsys.readouterr().err


@pytest.mark.parametrize("path", ["~/main.beancount", "$ACME_BOOKS/main.beancount"])
def test_settings_are_beside_a_ledger_named_with_a_shortcut(tmp_path, monkeypatch, capsys, path):
    books, elsewhere = tmp_path / "books", tmp_path / "elsewhere"
    books.mkdir()
    elsewhere.mkdir()
    (books / "household.toml").write_text(SETTINGS)
    (books / "main.beancount").write_text("""\
2030-01-01 open Expenses:Music
2030-01-02 * "Acme"
  business: "music"
  Expenses:Music  0 USD
    vintage: 2030
""")
    for name in ("HOME", "USERPROFILE", "ACME_BOOKS"):
        monkeypatch.setenv(name, str(books))
    monkeypatch.chdir(elsewhere)
    assert cli.main(["check", str(books / "main.beancount")]) == 0
    expected = capsys.readouterr()
    assert cli.main(["check", path]) == 0
    assert capsys.readouterr() == expected and not expected.err


def test_example_settings_and_no_cross_household_state(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
2030-01-01 open Expenses:Music
2030-01-02 * "Acme"
  business: "music"
  Expenses:Music  0 USD
    vintage: 2030
    line: "Acme"
""")
    example = Path(__file__).parents[1] / "examples" / "household.toml"
    assert checks.run(ledger, settings_file=example)[0] == []
    problems, *_ = checks.run(ledger)
    assert len(problems) == 3
    assert "no business called 'music'" in problems[0]
    assert "unknown label 'vintage'" in problems[1]
    assert "unknown label 'line'" in problems[2]


def test_missing_explicit_settings(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("2030-01-01 open Expenses:Music\n")
    missing = tmp_path / "missing.toml"
    assert cli.main(["check", str(ledger), "--settings", str(missing)]) == 1
    assert str(missing) in capsys.readouterr().err


@pytest.mark.parametrize(("contents", "message"), [
    ("[", "Invalid"),
    ("[business]", "unknown section"),
    ('businesses = "music"', "businesses must be a table"),
    ('[businesses]\nmusic = "Acme"', "businesses.music must be a table"),
    ('[businesses.music]\nname = "Music"', "owner"),
    ('[businesses.music]\nowner = "Sam"', "name"),
    ('[businesses.music]\nname = " "\nowner = "Sam"', "name"),
    ('[businesses.music]\nname = "Music"\nowner = 1', "owner"),
    ('[businesses.music]\nname = "Music"\nowner = "Sam"\nextra = 1', "unknown field"),
    ('labels = []', "labels must be a table"),
    ('[labels]\nvintage = "number"', "labels.vintage must be a table"),
    ('[labels.owner]\non = ["account"]\ntype = "number"', "built-in"),
    ('[labels.vintage]\non = ["posting"]', "type"),
    ('[labels.vintage]\ntype = "number"', "on"),
    ('[labels.vintage]\non = "posting"\ntype = "number"', "on"),
    ('[labels.vintage]\non = []\ntype = "number"', "on"),
    ('[labels.vintage]\non = ["posting", "note"]\ntype = "number"', "on"),
    ('[labels.vintage]\non = [1]\ntype = "number"', "on"),
    ('[labels.vintage]\non = ["posting"]\ntype = "integer"', "type"),
    ('[labels.vintage]\non = ["posting"]\ntype = ["number"]', "type"),
    (SETTINGS + "extra = 1", "unknown field"),
    (SETTINGS.replace("vintage", "lineno"), "reserved"),
    (SETTINGS.replace("vintage", "filename"), "reserved"),
    (SETTINGS.replace("vintage", "__internal"), "reserved"),
    (SETTINGS.replace("vintage", '"bad label"'), "valid"),
])
def test_bad_settings(tmp_path, contents, message):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("2030-01-01 open Expenses:Music\n")
    settings = tmp_path / "household.toml"
    settings.write_text(contents)
    problems, *_ = checks.run(ledger)
    assert len(problems) == 1 and str(settings) in problems[0] and message in problems[0]


@pytest.mark.parametrize("key", ["none", "Music", "acme_music", "acme--music", "-music", "music-", "music1"])
def test_invalid_business_keys(tmp_path, key):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("2030-01-01 open Expenses:Music\n")
    (tmp_path / "household.toml").write_text(SETTINGS.replace("music", key))
    problems, *_ = checks.run(ledger)
    assert len(problems) == 1 and f"businesses.{key}" in problems[0]


def test_report_every_label(tmp_path, capsys):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("2030-01-01 open Expenses:Music\n" + "".join(f"  typo{i}: 1\n" for i in range(55)))
    assert cli.main(["check", str(ledger)]) == 1
    errors = capsys.readouterr().err.splitlines()
    assert len(errors) == 55
    assert all(f"{ledger}:{i+2}: unknown label 'typo{i}'" in errors[i] for i in range(55))


def test_generated_padding_does_not_turn_balance_labels_into_posting_labels(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
2030-01-01 open Assets:Bank
  owner: "Sam"
2030-01-01 open Equity:Opening
2030-01-01 pad Assets:Bank Equity:Opening
  outside: "Acme"
2030-01-02 balance Assets:Bank  2 USD
  ignored: TRUE
""")
    problems, _, _, count = checks.run(ledger)
    assert count == 1 and problems == []


def test_check_each_occurrence_even_when_the_loader_drops_a_value(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
2030-01-01 open Expenses:Music
  renews: "soon"
  renews: 2031-01-15
2030-01-02 * "Acme"
  owner: "Sam"
  owner:
  Expenses:Music  0 USD
""")
    problems, *_ = checks.run(ledger)
    assert f"{ledger}:2: label 'renews' needs a date" in problems
    assert any(f"{ledger}:3: label 'renews' given twice" in p for p in problems)
    assert any(f"{ledger}:6: label 'owner' given twice" in p for p in problems)
    assert any(f"{ledger}:6: label 'owner' must not be empty" in p for p in problems)


def test_pushed_label_is_located_at_its_definition(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
pushmeta added: "2030-01-01"
2030-01-01 * "Acme"
2030-01-02 * "Acme"
  added: 2030-01-02
popmeta added:
""")
    assert checks.run(ledger)[0] == [f"{ledger}:1: label 'added' needs a date"]


def test_unrelated_beancount_errors_survive_duplicate_reporting(tmp_path):
    ledger = tmp_path / "main.beancount"
    ledger.write_text("""\
2030-01-01 * "Acme"
  owner: "Sam"
  owner: "Sam"
  Expenses:Music 0 USD
""")
    problems, *_ = checks.run(ledger)
    assert len(problems) == 2
    assert any(f"{ledger}:3: label 'owner' given twice" in p for p in problems)
    assert any("unknown account 'Expenses:Music'" in p for p in problems)
