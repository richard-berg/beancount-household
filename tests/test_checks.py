"""All data here is made up."""

import pickle
import subprocess

import pytest
from beancount import loader

from beancount_household import checks, cli


def test_ledger_checks():
    entries, errors, _ = loader.load_string('''
2030-01-01 open Assets:Bank
  owner: "me"
2030-01-01 open Liabilities:Cards:A
2030-01-01 open Expenses:Uncategorized
2030-01-02 * "AUTOPAY" "THANK YOU"
  ace_id: "1"
  Liabilities:Cards:A  5 USD
  Expenses:Uncategorized  -5 USD
2030-01-02 * "Bank" "payment, thank you"
  ace_id: "1"
  Liabilities:Cards:A  5 USD
  Assets:Bank  -5 USD
''')
    assert not errors
    problems, counts = checks.ledger_problems(entries)
    assert len(problems) == 1 and "already imported" in problems[0]
    assert counts["card_payments_with_category"] == 1 and counts["uncategorized"] == 1 and counts["accounts_without_owner"] == 1


def test_secret_patterns():
    hit = lambda s: [k for k, p in checks.SECRETS.items() if p.search(s)]
    assert hit("ssn 123-45" + "-6789") == ["Social Security number"]
    assert hit("pass" + 'word: "abc"') == ["password"]
    assert hit('number: "4000123412341234"') == []
    assert hit("call 1-800-555-0119") == []


def test_file_scan(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "ok.txt").write_text("number 4000123412341234")
    (tmp_path / "bad.txt").write_text("fine\nssn 123-45" + "-6789")
    (tmp_path / "stub.pdf").write_text("x")
    assert sorted(checks.file_problems(tmp_path)) == [
        "bad.txt:2: looks like a Social Security number", "stub.pdf: source documents stay out of git"]


def test_limits(tmp_path):
    ledger, limits = tmp_path / "main.beancount", tmp_path / "checks.toml"
    ledger.write_text("2030-01-01 open Assets:Bank\n")
    assert checks.run(ledger)[0] == ["accounts_without_owner: 1, up from 0"]
    limits.write_text("accounts_without_owner = 2")
    problems, notes, _, _ = checks.run(ledger, limits)
    assert problems == [] and "1, down from 2" in notes[0]

    limits.write_text("accounts_without_owner = 1\nuncategorized = 0")
    assert checks.run(ledger, limits)[:2] == ([], [])


@pytest.mark.parametrize("value", ["nan", "inf", "true", "false", "-1", "1.0", "1.5", '"1"'])
def test_invalid_limit_keeps_other_checks(tmp_path, value):
    ledger, limits = tmp_path / "main.beancount", tmp_path / "checks.toml"
    ledger.write_text("2030-01-01 open Assets:Bank\n")
    limits.write_text(f"uncategorized = {value}\nimport_discrepancies = 2")
    problems, notes, _, _ = checks.run(ledger, limits)
    assert problems == [
        "accounts_without_owner: 1, up from 0",
        f"{limits}: uncategorized must be a nonnegative integer",
    ]
    assert notes == [f"import_discrepancies: 0, down from 2; lower the limit in {limits}"]


def test_an_out_of_date_cache_is_ignored(tmp_path, capsys):
    """Beancount keeps a cache beside the ledger. A copied one still describes the original."""
    original, copy = tmp_path / "a" / "main.beancount", tmp_path / "b" / "main.beancount"
    text = """2030-01-01 open Assets:Bank
  owner: "Sam"
2030-01-01 open Expenses:Uncategorized
2030-01-02 * "Shop" ""
  Assets:Bank  -5 USD
  Expenses:Uncategorized  5 USD
"""
    for path, content in ((original, "2030-01-01 open Assets:Bank\n"), (copy, text)):
        path.parent.mkdir()
        path.write_text(content)
    (copy.parent / ".main.beancount.picklecache").write_bytes(pickle.dumps(loader.load_file(str(original))))
    assert len(loader.load_file(str(copy))[0]) == 1  # the trap: it reads the original
    counts = checks.run(str(copy))[2]
    assert (counts["accounts_without_owner"], counts["uncategorized"]) == (0, 1)
    cli.main(["incomplete", str(copy)])
    assert "1 incomplete" in capsys.readouterr().out
