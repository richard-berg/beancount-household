"""The example dinner and synthetic postings for the dated list."""

from pathlib import Path

import pytest
from test_due import item, run, step, target  # noqa: F401 (run is a fixture)
from test_due_payments import dinner, refused, saved

from beancount_household import due

EXAMPLE = Path(__file__).parent.parent / "examples" / "dinner.json"
LEDGER = EXAMPLE.with_suffix(".beancount")


def example():
    Path("due.json").write_bytes(EXAMPLE.read_bytes())
    Path("dinner.beancount").write_bytes(LEDGER.read_bytes())


def test_example_from_ledger_and_typed(run):  # noqa: F811
    example()
    code, out, err = run()
    assert code == 0 and not err and "$290 of $3,000 as of 2030-02-07" in out and "$271 a week" in out
    assert "ledger" in out and "$55 left" in out and "paid $25" in out and "2030-02-06" in out
    assert "$290 as of 2030-02-07 (ledger)" in run("show", "card")[1]
    assert "$55 left" in run("show", "dinner")[1]
    assert "$80 left" in run("--no-ledger")[1]
    assert "$80 left" in run("show", "dinner", "--today", "2030-02-05")[1]
    assert "$320 of $3,000" in run("--today", "2030-02-04", "show")[1]
    statement = run("statement", "Friends")[1]
    assert "Pat: $40 share, paid $25 on 2030-02-06, $15 left" in statement and "Pat $15, Kim $40. Total $55" in statement
    assert "Total $80" in run("statement", "friends", "--today", "2030-02-05")[1]
    assert "Total $80" in run("statement", "friends", "--no-ledger")[1]
    assert Path("due.json").read_bytes() == EXAMPLE.read_bytes() and Path("dinner.beancount").read_bytes() == LEDGER.read_bytes()
    assert {p.name for p in Path(".").iterdir()} == {"due.json", "dinner.beancount"}
    run("ledger", "none")
    assert "ledger" not in due.load("due.json")
    run("progress", "card", "290", "--on", "2030-02-07")
    run("paid", "dinner", "25", "--from", "pat", "--on", "2030-02-06")
    assert "typed" in run()[1] and "$290 of $3,000 as of 2030-02-07" in run()[1] and "$271 a week" in run()[1]
    assert run("statement", "Friends")[1] == statement


@pytest.mark.parametrize("amount, left, difference", [("25", "55", ""), ("40", "40", "$15 not in the ledger yet"),
                                                       ("10", "55", "$15 more in the ledger")])
def test_payments_are_alternatives(run, amount, left, difference):  # noqa: F811
    example()
    run("paid", "dinner", amount, "--from", "Pat")
    out = run("show", "dinner")[1]
    assert f"${left} left" in out
    if difference:
        assert difference in out
    else:
        assert "not in the ledger" not in out and "more in the ledger" not in out
    assert f"Total ${left}" in run("statement", "friends")[1]
    assert saved()["payments"] == [{"date": "2030-02-08", "amount": amount, "from": "Pat"}]


def test_linked_subaccounts_names_unknowns_and_overpayments(run):  # noqa: F811
    example()
    with Path("dinner.beancount").open("a") as f:
        f.write("""
2030-01-01 open Assets:Owed:Lunch USD
2030-01-01 open Assets:OwedExtra USD

2030-02-07 * "Acme" "Two payments" ^acme-dinner
  from: "kIM"
  Assets:Owed:Lunch     -15 USD
    from: "pat"
  Assets:Owed           -35 USD
  Assets:OwedExtra       -1 USD
  Assets:Checking        51 USD

2030-02-08 * "Acme" "Unmatched" ^acme-dinner
  Assets:Owed           -10 USD
    from: "MARKER"
  Assets:Checking        10 USD

2030-02-08 * "Acme" "Different link" ^other
  Assets:Owed           -20 USD
  Assets:Checking        20 USD

2030-02-09 * "Acme" "Future" ^acme-dinner
  Assets:Owed           -10 USD
  Assets:Checking        10 USD
""")
    out = run()[1]
    assert "Pat: $40 share, paid $40" in out and "Kim: $40 share, paid $35" in out
    assert "not matched to a person" in out and "overpaid by $5" in out
    assert "Dinner" not in run("statement", "friends")[1]
    out = run("statement", "friends", "--all")[1]
    assert "MARKER" not in out and "paid $10 on 2030-02-08" in out and "Total $0" in out
    assert "overpaid by $15" in run("show", "dinner", "--today", "2030-02-09")[1]
    refused(run, "share", "dinner", "none", "Kim")


def test_infer_only_remaining_payer_from_ledger(run):  # noqa: F811
    example()
    path = Path("dinner.beancount")
    path.write_text(path.read_text().replace("25 USD", "40 USD"))
    assert run("paid", "dinner", "10")[0] == 0 and saved()["payments"][0]["from"] == "Kim"
    assert "Total $40" in run("statement", "friends")[1]  # max of totals, independent of max per person


def test_single_share_without_metadata_and_relative_path(run, tmp_path):  # noqa: F811
    dinner(run)
    run("share", "dinner", "none", "Kim")
    run("change", "dinner", "--link", "acme-dinner", "--account", "Assets:Owed")
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "ledger.beancount").write_text(LEDGER.read_text().replace('    from: "Pat"', ""))
    (folder / "main.beancount").write_text('include "ledger.beancount"\n')
    due.save(folder / "list.json", due.load("due.json"))
    args = ("--file", "acme/list.json")
    run(*args, "ledger", str(folder / "main.beancount"))
    assert due.load(folder / "list.json")["ledger"] == "main.beancount"
    assert "Pat $15. Total $15" in run(*args, "statement", "friends")[1]
    run(*args, "change", "dinner", "--account", "none")
    got = due.load(folder / "list.json")["items"][0]
    assert "account" not in got and "link" not in got


@pytest.mark.parametrize("day, amount, source", [
    ("2030-02-06", "290", "ledger"), ("2030-02-07", "290", "ledger"), ("2030-02-08", "900", "typed")])
def test_freshest_progress_pace_and_warning(run, day, amount, source):  # noqa: F811
    example()
    run("limit", "1000")
    run("progress", "card", "900", "--on", day)
    out = run()[1]
    assert f"${amount} of $3,000" in out and f"{source}:" in out
    assert ("spending targets need $1,162" in out) == (source == "ledger")
    assert ("$210 a week" in out) == (source == "typed")
    assert due.load("due.json")["items"][1]["steps"][0]["progress"] == "900"
    assert "Warning" not in run("show", "--no-ledger")[1]


def test_every_kind_and_date_window(run):  # noqa: F811
    Path("acme.beancount").write_text("""
2030-01-01 open Assets:Checking USD
2030-01-01 open Expenses:Dining USD
2030-01-01 open Expenses:Dining:Lunch USD
2030-01-01 open Liabilities:Cards:Example5 USD
2030-01-01 open Income:Bonus USD

2030-01-31 * "Before window"
  Liabilities:Cards:Example5  -100 USD
  Expenses:Dining              100 USD

2030-02-01 * "First day"
  Liabilities:Cards:Example5   -50 USD
  Expenses:Dining:Lunch         50 USD

2030-02-02 * "Return"
  Liabilities:Cards:Example5    30 USD
  Expenses:Dining              -30 USD

2030-02-03 * "Fee" #not-counted
  Liabilities:Cards:Example5    -2 USD
  Expenses:Dining                2 USD

2030-02-04 * "Card payment"
  Liabilities:Cards:Example5    10 USD
  Assets:Checking              -10 USD

2030-02-05 * "Last day"
  Liabilities:Cards:Example5    -4 USD
  Expenses:Dining                4 USD

2030-02-06 * "After window"
  Liabilities:Cards:Example5    -5 USD
  Expenses:Dining                5 USD

2030-02-07 * "Bonus" ^acme
  Assets:Checking                5 USD
  Income:Bonus                  -5 USD

2030-02-09 * "After today"
  Liabilities:Cards:Example5    -9 USD
  Expenses:Dining                9 USD
""")
    def counted(n, kind, account, start="2030-02-01", end="2030-02-05"):
        return target(n, end, "100", kind, counts_account=account, counts_from=start)

    card = "Liabilities:Cards:Example5"
    thing = item(counted(1, "spending", card), counted(2, "deductible", "Expenses:Dining"), counted(3, "credit", card),
                 counted(4, "spending", card, "2030-02-02"), counted(5, "spending", card, "2030-02-07", "2030-02-28"),
                 counted(6, "spending", card, end="2030-02-28"), amount="10", link="acme", account="Income:Bonus")
    due.save("due.json", {"version": 1, "items": [thing], "ledger": "acme.beancount"})
    code, out, err = run("show", "thing")
    assert code == 0 and not err and "paid $5" in out and "$5 left" in out
    assert out.count("$24 as of 2030-02-06 (ledger)") == 2
    assert "$54 as of 2030-02-06 (ledger)" in out and "$0 as of 2030-02-06 (ledger)" in out
    assert "$29 as of 2030-02-06 (ledger)" in out and out.count("(ledger)") == 6
    assert "no progress entered" in run()[1]


@pytest.mark.parametrize("contents", [None, "broken ledger", '2030-01-01 * "Broken"\n  Assets:Checking 10 USD\n'])
def test_one_warning_and_typed_fallback(run, contents):  # noqa: F811
    example()
    if contents is None:
        run("ledger", "missing.beancount")
    else:
        Path("dinner.beancount").write_text(contents)
    run("progress", "card", "100")
    run("paid", "dinner", "5", "--from", "Kim")
    code, out, err = run()
    assert code == 0 and "$75 left" in out and "$100 of $3,000" in out
    assert (out + err).count("Warning") == 1 and "ledger" in (out + err)
    code, out, err = run("show", "--no-ledger")
    assert code == 0 and "$75 left" in out and not err and "Warning" not in out


def test_foreign_currency_fallback_for_whole_item_only_and_private_statement(run):  # noqa: F811
    example()
    path = Path("dinner.beancount")
    path.write_text(path.read_text().replace("Example5 USD", "Example5").replace("Expenses:Dining USD", "Expenses:Dining") + """
2030-02-07 * "Acme" "MARKER fee"
  Liabilities:Cards:Example5   -10 CAD
  Expenses:Dining               10 CAD
""")
    run("progress", "card", "80")
    code, out, err = run()
    assert code == 0 and "$80 of $3,000" in out and "$55 left" in out
    assert "MARKER fee" in out + err and "CAD" in out + err
    code, out, err = run("statement", "friends")
    assert code == 0 and "Total $55" in out and "MARKER" not in out + err and "Warning" not in out + err
    data = due.load("due.json")
    data["items"][0]["steps"].append({**data["items"][1]["steps"][0], "id": 2})
    due.save("due.json", data)
    code, out, err = run("show", "dinner")
    assert code == 0 and "$80 left" in out and "$80 as of" in out and "MARKER fee" in out + err
    code, out, err = run("statement", "friends")
    assert code == 0 and "Total $80" in out and "MARKER" not in out + err


def test_pairs_and_unique_links(run):  # noqa: F811
    example()
    refused(run, "change", "card", "--link", "acme-dinner", "--account", "Assets:Owed")
    refused(run, "change", "dinner", "--repeats", "monthly")
    run("change", "card", "1", "--counts-from", "none")
    assert "counts_account" not in due.load("due.json")["items"][1]["steps"][0]
    refused(run, "change", "card", "1", "--counts-account", "Expenses:Dining")
    run("change", "card", "1", "--counts-account", "Expenses:Dining", "--counts-from", "2030-01-15")
    run("change", "card", "1", "--target", "none")
    assert "counts_from" not in due.load("due.json")["items"][1]["steps"][0]


def test_payment_in_another_currency_names_transaction(run):  # noqa: F811
    example()
    run("paid", "dinner", "5", "--from", "Pat")
    path = Path("dinner.beancount")
    path.write_text(path.read_text().replace("Assets:Checking USD", "Assets:Checking").replace("Assets:Owed USD", "Assets:Owed")
                    .replace("25 USD", "25 CAD"))
    code, out, err = run()
    assert code == 0 and "$75 left" in out and "$290 of $3,000" in out
    assert "Part of dinner" in err and "CAD" in err and err.count("Warning") == 1


def test_ledger_plugin_is_not_imported(run, monkeypatch):  # noqa: F811
    example()
    Path("dinner.beancount").write_text('plugin "acme_unsupported"\n' + LEDGER.read_text())
    import importlib
    original = importlib.import_module

    def check(name, *args, **kwargs):
        assert name != "acme_unsupported"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", check)
    code, out, err = run()
    assert code == 0 and "$80 left" in out and err.count("Warning") == 1 and "plugin" in err


def test_statement_does_not_warn_about_another_groups_missing_ledger(run):  # noqa: F811
    example()
    run("ledger", "missing-marker.beancount")
    run("add", "Lunch", "expect-by", "2030-02-15", "collect", "--owner", "Sam", "--amount", "45")
    run("change", "lunch", "--group", "Acme")
    code, out, err = run("statement", "Acme")
    assert code == 0 and not err and "Warning" not in out and "Total $45" in out


def test_refund_on_expense_account_with_amount_still_unknown(run):  # noqa: F811
    example()
    run("add", "Refund", "expect-by", "2030-02-15", "check", "--owner", "Sam")
    run("change", "refund", "--link", "acme-return", "--account", "Expenses:Groceries")
    path = Path("dinner.beancount")
    path.write_text(path.read_text().replace('"Returned something"', '"Returned something" ^acme-return'))
    out = run("show", "refund")[1]
    assert "paid $30" in out and "2030-02-05" in out and "(ledger)" in out
    assert "overpaid" not in out and "paid in full" not in out
