"""Shared costs, repayments and progress read from a made-up ledger."""

import datetime
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
from test_due import item, step, target

from beancount_household import cli, due, due_commands, due_ledger, household, ledger_edit

ROOT = Path(__file__).parent.parent
SETTINGS = 'owed_account = "Assets:Owed"\n'
MAIN = """\
2030-01-01 open Assets:Checking USD
2030-01-01 open Assets:Owed USD
2030-01-01 open Liabilities:Cards:Example5 USD
2030-01-01 open Expenses:Dining USD
2030-01-01 open Expenses:Groceries USD

include "history/*.beancount"
"""
BOOK = """\
2030-02-03 * "Acme Market" "Groceries"
  Liabilities:Cards:Example5  -200.00 USD
  Expenses:Groceries           200.00 USD

2030-02-05 * "Acme Market" "Returned something"
  Liabilities:Cards:Example5    30.00 USD
  Expenses:Groceries           -30.00 USD

2030-02-07 * "Card payment" ""
  Liabilities:Cards:Example5   150.00 USD
  Assets:Checking             -150.00 USD
"""
SHARED = """\
2030-02-01 ! "Acme Diner" "Dinner for three" ^dinner-for-three
  Liabilities:Cards:Example5  -120.00 USD
  Expenses:Dining               40.00 USD
  Assets:Owed                   40.00 USD
    from: "Pat"
  Assets:Owed                   40.00 USD
    from: "Kim"
"""
PAID = """\
2030-02-06 ! "Pat" "Dinner for three" ^dinner-for-three
  Assets:Checking               25.00 USD
  Assets:Owed                  -25.00 USD
    from: "Pat"
"""
DINNER = ["shared", "2030-02-01", "120", "Acme Diner", "Dinner for three", "--paid-from", "Liabilities:Cards:Example5",
          "--category", "Expenses:Dining", "--share", "Pat", "40", "--share", "Kim", "40", "--owner", "Sam", "--by", "2030-03-01",
          "--group", "Friends"]
REPAY = ["paid", "dinner", "25", "--by", "Pat", "--to", "Assets:Checking", "--on", "2030-02-06"]


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run `due` beside a small ledger, on February 8, 2030. Returns (exit code, output, errors)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(due_commands, "today", lambda: datetime.date(2030, 2, 8))
    (tmp_path / "history").mkdir()
    Path("household.toml").write_text(SETTINGS)
    Path("main.beancount").write_text(MAIN, newline="")
    Path("history/2030.beancount").write_text(BOOK, newline="")
    write()

    def run(*args):
        code = cli.main(["due", *args])
        got = capsys.readouterr()
        return code, got.out, got.err

    return run


def write(*items, **fields):
    due.save("due.json", {"version": 1, "ledger": "main.beancount", "items": list(items), **fields})


def ledger(*entries):
    """Replace the year's file."""
    Path("history/2030.beancount").write_text("\n".join(entries), newline="")


def files():
    return {p: p.read_bytes() for p in Path().rglob("*") if p.is_file()}


def linked(**fields):
    return item(step(type="expect by"), **{"id": "dinner", "name": "Dinner", "link": "dinner", "account": "Assets:Owed",
                                          "group": "Friends", **fields})


def counted(kind="spending", account="Liabilities:Cards:Example5", start="2030-01-15", date="2030-04-30", **fields):
    return target(date=date, kind=kind, counts_account=account, counts_from=start, **fields)


def share(day="2030-02-01", name="Pat", amount="40", link="dinner", account="Assets:Owed"):
    who = f'    from: "{name}"\n' if name else ""
    return f'{day} * "Acme Diner" "Dinner" ^{link}\n  Assets:Checking  {-Decimal(amount)} USD\n  {account}  {amount} USD\n{who}'


def spend(day, amount="10", other="Expenses:Groceries", account="Liabilities:Cards:Example5", tag="", currency="USD"):
    return f'{day} * "Acme Market" ""{tag}\n  {account}  {-Decimal(amount)} {currency}\n  {other}  {amount} {currency}\n'


# --- the worked example in issue 37 ---


def test_worked_example(run):
    write(item(counted(), id="card", name="Card bonus"))
    code, out, err = run(*DINNER)
    assert (code, err) == (0, "") and SHARED in out
    code, out, err = run(*REPAY)
    assert (code, err) == (0, "") and PAID in out and "Pat: owes $40, paid $25, $15 left" in out
    groceries, returned, payment = (e.rstrip("\n") for e in BOOK.split("\n\n"))
    expected = [SHARED.rstrip("\n"), groceries, returned, PAID.rstrip("\n"), payment]
    assert Path("history/2030.beancount").read_text() == "\n\n".join(expected) + "\n"
    assert Path("main.beancount").read_text() == MAIN

    out = run()[1]
    assert "$55 left" in out and "Pat: owes $40, paid $25, $15 left" in out and "Kim: owes $40, paid $0, $40 left" in out
    assert "from the ledger: $290 of $3,000 as of 2030-02-07; $2,710 left" in out
    assert run("statement", "friends")[1] == """\
Friends: what's owed, as of 2030-02-08

Dinner for three, $120
  Pat: $40 share, paid $25 on 2030-02-06, $15 left
  Kim: $40 share, $40 left

Left to pay: Pat $15, Kim $40. Total $55
"""
    assert cli.main(["check", "main.beancount"]) == 1  # these made-up accounts have no owner
    assert "due" not in run()[2]


def test_shared_adds_one_item(run):
    run(*DINNER)
    assert due.load("due.json")["items"] == [{
        "id": "dinner-for-three", "name": "Dinner for three", "owner": "Sam", "group": "Friends", "link": "dinner-for-three",
        "account": "Assets:Owed", "state": "waiting", "waiting_on": "Pat, Kim",
        "steps": [{"id": 1, "type": "expect by", "text": "shares paid back", "date": "2030-03-01"}],
    }]


def test_paid_leaves_the_list_alone(run):
    run(*DINNER)
    before = Path("due.json").read_bytes()
    assert run(*REPAY)[0] == 0 and Path("due.json").read_bytes() == before


def test_no_money_is_saved_in_the_list(run):
    run(*DINNER)
    run(*REPAY)
    run("change", "dinner", "--name", "Dinner out")  # any later edit saves the list again
    run()
    text = Path("due.json").read_text()
    assert not any(n in text for n in ("120", "40", "25", "15", "55", "paid\"", "owed\""))
    shown, _, _ = due_ledger.read("due.json", due.load("due.json"), due.load("due.json")["items"], datetime.date(2030, 2, 8))
    with pytest.raises(due.DueError, match="unknown field 'owed'"):
        due.save("due.json", shown)


def test_others_owe_all_of_it(run):
    args = [a for a in DINNER if a not in ("--category", "Expenses:Dining")]
    args[args.index("120")] = "80"
    assert run(*args)[0] == 0
    assert "Expenses" not in Path("history/2030.beancount").read_text().split("\n\n")[0]


def test_link_gets_a_number_when_the_ledger_or_the_list_has_it(run):
    ledger(share(link="dinner-for-three"))
    write(linked(link="dinner-for-three-2"))
    assert run(*DINNER)[0] == 0
    added = due.load("due.json")["items"][-1]
    assert added["id"] == added["link"] == "dinner-for-three-3"


def test_text_is_kept_exactly(run):
    args = list(DINNER)
    args[3:5] = ['Acme "Best" \\ Diner', 'Dinner "out"']
    assert run(*args)[0] == 0
    entry = next(t for t in ledger_edit.Ledger("main.beancount").transactions if t.links)
    assert (entry.payee, entry.narration) == ('Acme "Best" \\ Diner', 'Dinner "out"')


def test_similar_payment_is_pointed_out(run):
    ledger(spend("2030-02-02", "120"))
    assert "already takes 120.00 from this account on 2030-02-02" in run(*DINNER)[1]
    ledger(share("2030-02-01", "Pat", link="dinner-for-three"), spend("2030-02-05", "-25", account="Assets:Checking"))
    assert "already puts 25.00 in this account on 2030-02-05" in run(*REPAY)[1]


# --- refusals ---


def swap(args, *pairs):
    args = list(args)
    for old, new in pairs:
        args[args.index(old)] = new
    return args


@pytest.mark.parametrize("args, message", [
    (swap(DINNER, ("2030-02-01", "2030-02-09")), "2030-02-09 is in the future"),
    (swap(DINNER, ("2030-02-01", "soon")), "invalid date"),
    (swap(DINNER, ("120", "0")), "amount must be dollars"),
    (swap(DINNER, ("120", "79.99")), "the shares add up to $80, more than the $79.99 it cost"),
    (swap(DINNER, ("40", "0")), "amount must be dollars"),
    (swap(DINNER, ("Kim", "pat")), "pat has two shares"),
    (swap(DINNER, ("Kim", " ")), "a name must be one line"),
    (swap(DINNER, ("Acme Diner", "two\nlines")), "payee must be one line"),
    (swap(DINNER, ("Dinner for three", " ")), "description must be one line"),
    (swap(DINNER, ("Liabilities:Cards:Example5", "Expenses:Dining")), "use an account under Assets: or Liabilities:"),
    (swap(DINNER, ("Liabilities:Cards:Example5", "Assets:Owed")), "is where shares are kept"),
    (swap(DINNER, ("Liabilities:Cards:Example5", "Liabilities:Cards:Nope")), "Liabilities:Cards:Nope isn't open on 2030-02-01"),
    (swap(DINNER, ("Expenses:Dining", "Expenses:Nope")), "Expenses:Nope isn't open"),
    (swap(DINNER, ("Expenses:Dining", "Assets:Checking")), "the category must be under Expenses:"),
    ([a for a in DINNER if a not in ("--category", "Expenses:Dining")], "your part is $40, so it needs --category"),
    (swap(DINNER, ("2030-03-01", "45d")), "counts from another step"),
    (swap(DINNER, ("Sam", " ")), "owner must be one line"),
    ([*DINNER, "--no-ledger"], "due shared needs the ledger"),
])
def test_shared_refuses(run, args, message):
    before = files()
    code, out, err = run(*args)
    assert code == 1 and message in err and not out and files() == before


@pytest.mark.parametrize("args, message", [
    (swap(REPAY, ("25", "40.01")), "Pat has only $40 left on Dinner for three"),
    (swap(REPAY, ("25", "0")), "amount must be dollars"),
    (swap(REPAY, ("Pat", "Lee")), "Lee owes nothing on Dinner for three"),
    (swap(REPAY, ("2030-02-06", "2030-02-09")), "in the future"),
    (swap(REPAY, ("Assets:Checking", "Assets:Nope")), "Assets:Nope isn't open"),
    (swap(REPAY, ("Assets:Checking", "Expenses:Dining")), "use an account under"),
    (swap(REPAY, ("Assets:Checking", "Assets:Owed")), "is where shares are kept"),
    (swap(REPAY, ("dinner", "plain")), "Plain isn't a shared cost"),
    (swap(REPAY, ("dinner", "nothing")), "no item matches"),
])
def test_paid_refuses(run, args, message):
    run(*DINNER)
    data = due.load("due.json")
    write(*data["items"], item(step(), id="plain", name="Plain"))
    before = files()
    code, out, err = run(*args)
    assert code == 1 and message in err and not out and files() == before


def test_paid_twice_is_refused_once_nothing_is_left(run):
    run(*DINNER)
    assert run(*swap(REPAY, ("25", "40"), ("Pat", "PAT")))[0] == 0  # names match in any case, and keep the first spelling
    assert Path("history/2030.beancount").read_text().count('from: "Pat"') == 2
    before = files()
    assert "Pat owes nothing" in run(*REPAY)[2] and files() == before


def test_owed_account_must_be_set(run):
    Path("household.toml").write_text("")
    before = files()
    code, _, err = run(*DINNER)
    assert code == 1 and 'add owed_account = "Assets:Owed"' in err and files() == before


@pytest.mark.parametrize("value", ['"Expenses:Owed"', '"Assets"', '"Assets:owed"', "5", '["Assets:Owed"]'])
def test_owed_account_is_checked(tmp_path, value):
    path = tmp_path / "household.toml"
    path.write_text(f"owed_account = {value}\n")
    with pytest.raises(household.SettingsError, match="owed_account must be an account under Assets:"):
        household.load("main.beancount", path)


@pytest.mark.parametrize("args", [DINNER, REPAY, ["statement", "friends"]])
def test_commands_that_need_a_ledger_say_so(run, args):
    due.save("due.json", {"version": 1, "items": [linked()]})
    assert "due ledger PATH" in run(*args)[2]


def test_ledger_with_errors_is_not_changed(run):
    ledger('2030-02-03 * "Acme" ""\n  Assets:Checking  1 USD\n')
    before = files()
    assert "fix the ledger first" in run(*DINNER)[2] and files() == before


# --- both files or neither ---


def test_list_is_put_back_when_the_ledger_cannot_be_written(run, monkeypatch):
    before = files()
    replace = os.replace

    def fail(source, destination):
        if str(destination).endswith(".beancount"):
            assert "dinner" in Path("due.json").read_text()  # the list was already written
            raise OSError("disk full")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail)
    code, out, err = run(*DINNER)
    assert code == 1 and "disk full" in err and not out and files() == before


def test_list_is_put_back_when_the_new_ledger_has_errors(run):
    main = Path("main.beancount")
    main.write_text(MAIN.replace("open Assets:Owed USD", "open Assets:Owed EUR"), newline="")
    before = files()
    code, _, err = run(*DINNER)
    assert code == 1 and "nothing was changed" in err and files() == before


def test_ledger_is_untouched_when_the_list_cannot_be_written(run, monkeypatch):
    before = files()

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    assert "disk full" in run(*DINNER)[2] and files() == before


def test_list_changed_meanwhile_is_not_overwritten(run, monkeypatch):
    insert = ledger_edit.Ledger.insert

    def edit_the_list_too(self, when, text):
        write(item(step()))
        insert(self, when, text)

    monkeypatch.setattr(ledger_edit.Ledger, "insert", edit_the_list_too)
    history = Path("history/2030.beancount").read_bytes()
    assert "changed since it was read" in run(*DINNER)[2]
    assert [i["name"] for i in due.load("due.json")["items"]] == ["Thing"] and Path("history/2030.beancount").read_bytes() == history


# --- what's owed ---


def test_names_match_in_any_case_and_show_as_first_written(run):
    ledger(share(name="Pat"), share("2030-02-02", "PAT", "10"), share("2030-02-03", "pat", "-20"))
    write(linked())
    assert "  Pat: owes $50, paid $20, $30 left\n" in run("show", "dinner")[1]


def test_who_can_be_on_the_transaction(run):
    ledger('2030-02-01 * "Acme" "" ^dinner\n  from: "Pat"\n  Assets:Checking  -30 USD\n  Assets:Owed  30 USD\n')
    write(linked())
    assert "Pat: owes $30" in run()[1]


def test_overpaid_is_not_an_error(run):
    ledger(share(), share("2030-02-03", amount="-45"))
    write(linked())
    code, out, err = run()
    assert (code, err) == (0, "") and "Pat: owes $40, paid $45, overpaid by $5" in out and "paid in full, so mark it done" in out


def test_someone_overpaying_does_not_hide_what_another_owes(run):
    ledger(share(), share(name="Kim"), share("2030-02-03", amount="-80"))
    write(linked())
    assert "paid in full" not in run()[1]
    assert "Kim: $40 share, $40 left" in run("statement", "friends")[1]


def test_posting_without_a_name(run):
    ledger(share(), share(name=None, amount="10"), share("2030-02-03", None, "-30"))
    write(linked())
    out = run()[1]
    assert "$20 left" in out and "not matched to a person: owes $10, paid $30, overpaid by $20" in out
    ledger(share(), share("2030-02-03", None, "-30"))
    assert "not matched to a person: paid $30\n" in run()[1]
    assert "Left to pay: Pat $40, $30 paid but not matched to a person. Total $10" in run("statement", "friends")[1]


def test_paid_in_full_is_never_marked_done(run):
    ledger(share(), share("2030-02-03", amount="-40"))
    write(linked())
    before = Path("due.json").read_bytes()
    assert "paid in full, so mark it done" in run()[1]
    assert Path("due.json").read_bytes() == before


def test_only_the_link_and_the_account_count(run):
    ledger(share(), share(link="other", amount="7"), spend("2030-02-02", "9", other="Assets:Owed"))
    write(linked())
    assert "$40 left" in run()[1]


def test_accounts_under_it_count_but_similar_names_do_not(run):
    Path("main.beancount").write_text(MAIN + "2030-01-01 open Assets:Owed:Friends\n2030-01-01 open Assets:Owed2\n")
    ledger(share(account="Assets:Owed:Friends"), share(account="Assets:Owed2", amount="7"))
    write(linked())
    assert "$40 left" in run()[1]


def test_later_entries_wait_for_their_day(run):
    ledger(share("2030-02-10"))
    write(linked())
    assert "no share in the ledger yet" in run()[1]
    assert "$40 left" in run("show", "--today", "2030-02-10")[1]
    assert "Total $40" in run("statement", "friends", "--today", "2030-02-10")[1]


# --- statements ---


def test_statement_covers_open_items_unless_asked_for_all(run):
    ledger(share(), share(link="cab", amount="20"), share("2030-02-03", link="cab", amount="-20"), share(link="film", amount="9"))
    write(linked(), linked(id="cab", name="Cab", link="cab"),
          linked(id="film", name="Film", link="film", state="given up", reason="forgot"), item(step(), id="plan", name="Plan", group="Friends"))
    out = run("statement", "FRIENDS")[1]
    assert "Dinner" in out and not any(name in out for name in ("Cab", "Film", "Plan"))
    out = run("statement", "friends", "--all")[1]
    assert "Cab, $20\n  Pat: $20 share, paid $20 on 2030-02-03, nothing left" in out and "Film" not in out
    assert "Left to pay: Pat $40. Total $40" in out


def test_statement_with_nothing_owed(run):
    ledger(share(), share("2030-02-03", amount="-10"), share("2030-02-04", amount="-30"))
    write(linked())
    assert run("statement", "friends")[1] == "Friends: nothing owed, as of 2030-02-08\n"
    out = run("statement", "friends", "--all")[1]
    assert "paid $10 on 2030-02-03 and $30 on 2030-02-04, nothing left" in out and out.endswith("Left to pay: nothing\n")


def test_unknown_group(run):
    write(linked())
    assert "no group called 'family'; use one of: Friends" in run("statement", "family")[2]


def test_statement_prints_nothing_else(run):
    """Fill every other field, and every other item, with marker text."""
    Path("main.beancount").write_text(MAIN + "2030-01-01 open Assets:Secret:Owed\n2030-01-01 open Assets:Secret:Bank\n")
    ledger(
        '2030-02-01 * "SECRET payee" "SECRET words" ^SECRET-link #SECRET-tag\n  memo: "SECRET"\n  Assets:Secret:Bank  -100 USD\n'
        '    memo: "SECRET"\n  Expenses:Dining  60 USD\n  Assets:Secret:Owed  40 USD\n    from: "Pat"\n    memo: "SECRET"\n',
        share(name="SECRET person", link="other", amount="77"),
        spend("2030-02-02", "5", currency="USD").replace('""', '"SECRET" ^other'),
    )
    steps = [step(1, "2030-03-02", type="do by", text="SECRET", target="88", kind="spending", counts_account="Assets:Secret:Bank",
                  counts_from="2030-01-01", progress="88", progress_on="2030-02-01", unconfirmed=True),
             step(2, "+3d", type="hold until", text="SECRET", held="88", after=1), step(3, "2030-01-01", text="SECRET", done="2030-01-01")]
    mine = {"id": "secret-id", "name": "Dinner", "owner": "SECRET", "source": "SECRET", "group": "Friends", "link": "SECRET-link",
            "account": "Assets:Secret:Owed", "state": "waiting", "waiting_on": "SECRET", "steps": steps}
    theirs = linked(id="secret-other", name="SECRET other", link="other", group="SECRET group", owner="SECRET")
    gone = linked(id="secret-gone", name="SECRET gone", link="gone", state="given up", reason="SECRET")
    broken = linked(id="secret-broken", name="SECRET broken", link="broken", account="Assets:Secret:Missing", group="SECRET group")
    plan = item(step(date="2031-03-01", text="SECRET"), id="secret-plan", name="SECRET plan", group="Friends", amount="88", repeats="yearly",
                history=[{"steps": [{"id": 1, "date": "2030-03-01"}], "skipped": "SECRET"}])
    write(mine, theirs, gone, broken, plan, monthly_spending="88")
    code, out, err = run("statement", "friends", "--all")
    assert (code, err) == (0, "") and out == """\
Friends: what's owed, as of 2030-02-08

Dinner, $100
  Pat: $40 share, $40 left

Left to pay: Pat $40. Total $40
"""


def test_statement_warnings_stay_out_of_it(run):
    ledger(share(), share(amount="5").replace("USD", "EUR"))
    Path("main.beancount").write_text(MAIN.replace("Assets:Owed USD", "Assets:Owed").replace("Assets:Checking USD", "Assets:Checking"))
    write(linked(), linked(id="later", name="Later", link="later"))
    code, out, err = run("statement", "friends")
    assert code == 0 and "EUR" not in out and "Later" not in out
    assert "2030-02-01 Acme Diner: 5 EUR isn't in US dollars" in err and "Later has no share in the ledger yet" in err


# --- progress ---


@pytest.mark.parametrize("kind, account, entries, expected", [
    ("spending", "Liabilities:Cards:Example5", [spend("2030-02-01", "100"), spend("2030-02-02", "-30")], "70"),
    ("spending", "Liabilities:Cards:Example5", [spend("2030-02-01", "100"), spend("2030-02-02", "-60", "Assets:Checking")], "100"),
    ("spending", "Liabilities:Cards:Example5", [spend("2030-02-01", "100"), spend("2030-02-02", "95", tag=" #not-counted")], "100"),
    ("spending", "Liabilities:Cards:Example5", [spend("2030-02-02", "-30")], "0"),  # never below zero
    ("spending", "Liabilities:Cards", [spend("2030-02-01", "19.50")], "19.50"),  # an account under it
    ("spending", "Assets:Checking", [spend("2030-02-01", "12", account="Assets:Checking")], "12"),
    ("deductible", "Expenses:Groceries", [spend("2030-02-01", "80"), spend("2030-02-02", "-20")], "60"),
    ("credit", "Income:Credits", [spend("2030-02-01", "-50", "Liabilities:Cards:Example5", "Income:Credits"),
                                  spend("2030-02-02", "15", "Liabilities:Cards:Example5", "Income:Credits")], "15"),
])
def test_what_each_kind_counts(run, kind, account, entries, expected):
    Path("main.beancount").write_text(MAIN + "2030-01-01 open Liabilities:Cards\n2030-01-01 open Income:Credits\n")
    ledger(*entries)
    write(item(counted(kind, account)))
    code, out, err = run()
    assert (code, err) == (0, "") and f"from the ledger: ${expected} of $3,000 as of" in out


def test_both_edge_dates_count(run):
    ledger(spend("2030-01-14", "1"), spend("2030-01-15", "2"), spend("2030-02-05", "4"), spend("2030-02-06", "8"))
    write(item(counted(date="2030-02-05")))
    assert "from the ledger: $6 of $3,000 as of 2030-02-06" in run("show", "--today", "2030-02-08")[1]


@pytest.mark.parametrize("typed_on, expected", [
    ("2030-02-06", "from the ledger: $290 of"), ("2030-02-07", "from the ledger: $290 of"), ("2030-02-08", "typed: $500 of"),
])
def test_newer_progress_wins_and_the_ledger_wins_a_tie(run, typed_on, expected):
    ledger(spend("2030-02-01", "290"), spend("2030-02-07", "-1", "Assets:Checking"))
    write(item(counted(progress="500", progress_on=typed_on)))
    assert expected in run()[1]
    assert expected.split(":")[0] in run("show", "thing")[1]


def test_ledger_that_does_not_reach_the_start_yet(run):
    ledger(spend("2030-01-10", "290"))
    write(item(counted()))
    assert "no progress entered (the ledger doesn't cover it yet)" in run()[1]
    write(item(counted(progress="500", progress_on="2030-01-20")))
    assert "typed: $500 of $3,000 as of 2030-01-20 (the ledger doesn't cover it yet)" in run()[1]


def test_pace_and_warning_use_the_same_figure(run):
    ledger(spend("2030-02-01", "2000"))
    write(item(counted(date="2030-03-10", progress="0", progress_on="2030-01-20"), name="Card"), monthly_spending="1000")
    out = run()[1]
    assert "$1,000 left, $234 a week" in out and "Warning: spending" not in out
    assert "Warning: spending targets need $3,000" in run("--no-ledger")[1]


def test_reached_from_the_ledger(run):
    ledger(spend("2030-02-01", "3000"))
    write(item(counted()))
    before = Path("due.json").read_bytes()
    assert "reached, so mark it done" in run()[1] and Path("due.json").read_bytes() == before


def test_start_moves_when_an_item_repeats(run):
    write(item(counted("deductible", "Expenses:Groceries", "2030-01-01", "2030-01-31", day=31), repeats="monthly"))
    before = Path("due.json").read_bytes()
    run("done", "thing", "1")
    after = due.load("due.json")["items"][0]
    assert (after["steps"][0]["counts_from"], after["steps"][0]["date"]) == ("2030-02-01", "2030-02-28")
    assert after["history"][0]["steps"][0]["counts_from"] == "2030-01-01"
    run("change", "thing", "1", "--not-done")
    assert json.loads(Path("due.json").read_bytes())["items"][0]["steps"] == json.loads(before)["items"][0]["steps"]
    run("done", "thing", "1")
    run("change", "thing", "1", "--counts-from", "2030-02-05")
    assert "this one has already changed" in run("change", "thing", "1", "--not-done")[2]


# --- when the ledger can't be used ---


@pytest.mark.parametrize("break_it, message", [
    (lambda: Path("main.beancount").unlink(), "doesn't exist"),
    (lambda: ledger('2030-02-03 * "Acme" ""\n  Assets:Checking  1 USD\n'), "has 1 error, such as"),
])
def test_unusable_ledger_gives_one_warning(run, break_it, message):
    break_it()
    write(linked(), linked(id="cab", name="Cab", link="cab"), item(counted(progress="500", progress_on="2030-01-20"), id="card"))
    code, out, err = run()
    assert (code, err) == (0, "") and out.count("Warning:") == 1 and f"{message}" in out
    assert out.count("needs the ledger") == 2 and "typed: $500 of" in out


def test_no_ledger_ignores_it_once(run, monkeypatch):
    write(linked(), item(counted(progress="500", progress_on="2030-01-20"), id="card"))
    monkeypatch.setattr(ledger_edit, "load", None)
    for args in (["--no-ledger"], ["show", "--no-ledger"], ["--no-ledger", "show"]):
        code, out, _ = run(*args)
        assert code == 0 and "Warning" not in out and "needs the ledger" in out and "typed: $500" in out


def test_ledger_is_not_read_when_nothing_needs_it(run, monkeypatch):
    write(item(step()))
    monkeypatch.setattr(ledger_edit, "load", None)
    assert run()[0] == run("show", "thing")[0] == run("change", "thing", "--name", "Other")[0] == 0


def test_list_with_links_but_no_ledger(run):
    due.save("due.json", {"version": 1, "items": [linked()]})
    code, out, _ = run()
    assert code == 0 and out.count("Warning:") == 1 and "due ledger PATH" in out and "needs the ledger" in out


def test_other_currencies_are_not_counted(run):
    Path("main.beancount").write_text(MAIN.replace("Example5 USD", "Example5").replace("Groceries USD", "Groceries"))
    ledger(spend("2030-02-01", "100"), spend("2030-02-02", "7", currency="EUR"))
    write(item(counted()))
    code, out, _ = run()
    assert code == 0 and "$100 of $3,000 as of 2030-02-02" in out
    assert out.count("Warning: 2030-02-02 Acme Market: -7 EUR isn't in US dollars, so it isn't counted") == 1


def test_accounts_the_ledger_does_not_open(run, capsys):
    write(linked(account="Assets:Ow"), item(counted(account="Liabilities:Cards:Example6"), id="card", name="Card"))
    code, out, err = run()
    assert code == 1 and "[dinner 1]" in out
    assert "PROBLEM Dinner: the ledger doesn't open Assets:Ow\n" in err
    assert "PROBLEM Card: step 1: the ledger doesn't open Liabilities:Cards:Example6\n" in err
    assert "Card" not in run("show", "dinner")[2]
    assert "Dinner: the ledger doesn't open Assets:Ow" in run("statement", "friends")[2]
    cli.main(["check", "main.beancount"])
    assert "PROBLEM Dinner: the ledger doesn't open Assets:Ow\n" in capsys.readouterr().err


def test_check_reads_only_the_list_that_goes_with_the_ledger(run, capsys):
    def problems():
        cli.main(["check", "main.beancount"])
        return [line for line in capsys.readouterr().err.splitlines() if "Owed2" in line or "due.json" in line]

    write(linked(account="Assets:Owed2"))
    assert len(problems()) == 1
    Path("other.beancount").touch()
    write(linked(account="Assets:Owed2"), ledger="other.beancount")
    assert not problems()
    Path("due.json").write_text("{")
    assert len(problems()) == 1
    Path("due.json").unlink()
    assert not problems()


# --- the remembered ledger ---


def test_ledger_path_is_kept_relative_to_the_list(run, tmp_path):
    (tmp_path / "lists").mkdir()
    assert run("--file", "lists/due.json", "ledger", "main.beancount")[0] == 0  # creates the list, as `due add` does
    assert json.loads(Path("lists/due.json").read_text()) == {"version": 1, "ledger": "../main.beancount", "items": []}
    ledger(share())
    due.save("lists/due.json", {**due.load("lists/due.json"), "items": [linked()]})
    os.chdir("history")
    assert "$40 left" in run("--file", "../lists/due.json")[1]
    run("--file", "../lists/due.json", "ledger", "none")
    assert "ledger" not in due.load("../lists/due.json")
    assert "doesn't exist" in run("--file", "../lists/due.json", "ledger", "nope.beancount")[2]


# --- editing and checking the new fields ---


def test_change_sets_and_clears_pairs(run):
    ledger(share(), spend("2030-02-01", "290"))
    write(item(target()))
    run("change", "thing", "--link", "dinner", "--account", "Assets:Owed", "--group", "Friends")
    run("change", "thing", "1", "--counts-account", "Liabilities:Cards:Example5", "--counts-from", "2030-01-15")
    out = run("show", "thing")[1]
    assert "Group: Friends" in out and "In the ledger: ^dinner on Assets:Owed" in out and "$40 left" in out
    assert "$290 as of 2030-02-01, from the ledger, counts Liabilities:Cards:Example5 from 2030-01-15" in out
    run("change", "thing", "--account", "none")
    run("change", "thing", "1", "--counts-from", "none")
    run("change", "thing", "--group", "none")
    assert due.load("due.json")["items"] == [item(target())]


def test_clearing_a_target_stops_counting(run):
    write(item(counted()))
    run("change", "thing", "1", "--target", "none")
    assert due.load("due.json")["items"] == [item(step(date="2030-04-30"))]
    assert "need --target" in run("change", "thing", "1", "--counts-from", "2030-01-01")[2]


@pytest.mark.parametrize("bad, message", [
    (item(step(), link="x"), "a link needs an account"),
    (item(step(), account="Assets:Owed"), "an account needs a link"),
    (linked(link="^dinner"), "without the ^"),
    (linked(link="two words"), "without the ^"),
    (linked(link=5), "without the ^"),
    (linked(account="Expenses:Dining"), "must be under Assets:"),
    (linked(account="Assets:owed"), "must be a full account name"),
    (linked(account=["Assets:Owed"]), "must be a full account name"),
    (linked(amount="5"), "can't have both an amount and a link"),
    (linked(repeats="monthly"), "can't repeat and have a link"),
    (linked(group=" "), "group must be one line"),
    (linked(group=5), "group must be one line"),
    (item(target(counts_account="Assets:Checking")), "counts_account needs counts_from"),
    (item(target(counts_from="2030-01-01")), "counts_from needs counts_account"),
    (item(step(counts_account="Assets:Checking", counts_from="2030-01-01")), "only a step with a target"),
    (item(counted(start="soon")), "invalid date"),
    (item(counted(start="2030-05-01")), "counts_from 2030-05-01 is after its date"),
    (item(counted(account="card")), "must be a full account name"),
    (item(step(), counted(date="+45d", after=1) | {"id": 2}, repeats="monthly"), "needs a fixed date"),
])
def test_invalid_fields_are_named(run, bad, message):
    Path("due.json").write_text(json.dumps({"version": 1, "items": [bad]}))
    code, out, err = run()
    assert code == 1 and bad["name"] in err and message in err and not out


def test_two_items_cannot_share_a_link():
    with pytest.raises(due.DueError, match="Cab: Dinner already has the link 'dinner'"):
        due.validate({"version": 1, "items": [linked(), linked(id="cab", name="Cab")]})


@pytest.mark.parametrize("path", ["/main.beancount", "C:/main.beancount", "C:main.beancount", "books\\main.beancount", " ", 5])
def test_ledger_path_is_checked(path):
    with pytest.raises(due.DueError, match="ledger must be"):
        due.validate({"version": 1, "ledger": path, "items": []})


def test_new_fields_have_a_fixed_order(run):
    data = {"items": [dict(reversed((linked() | {"steps": [dict(reversed(counted().items()))]}).items()))],
            "ledger": "main.beancount", "monthly_spending": "5", "version": 1}
    due.save("due.json", data)
    saved = json.loads(Path("due.json").read_text())
    assert list(saved) == ["version", "monthly_spending", "ledger", "items"]
    assert list(saved["items"][0]) == ["id", "name", "owner", "group", "link", "account", "state", "steps"]
    assert list(saved["items"][0]["steps"][0]) == ["id", "type", "text", "date", "target", "kind", "counts_account", "counts_from"]


# --- elsewhere ---


def test_calendar_never_reads_the_ledger(run, monkeypatch):
    ledger(share(name="Robin", amount="43.21"), spend("2030-02-01", "1234.56"))
    write(linked(), item(counted(), id="card"))
    monkeypatch.setattr(ledger_edit, "load", None)
    assert run("calendar")[0] == 0
    text = Path("due.ics").read_text()
    assert "Dinner" in text and not any(secret in text for secret in ("Robin", "43.21", "1234", "1,234", "Assets:", "Liabilities:"))


def test_example_goes_with_its_ledger(capsys):
    example = ROOT / "examples" / "due.json"
    assert cli.main(["due", "--file", str(example), "show", "--today", "2030-02-08"]) == 0
    out = capsys.readouterr().out
    assert "from the ledger: $290 of $3,000 as of 2030-02-07" in out and "$55 left" in out
    assert cli.main(["due", "--file", str(example), "statement", "friends", "--today", "2030-02-08"]) == 0
    assert capsys.readouterr().out.endswith("Left to pay: Pat $15, Kim $40. Total $55\n")
    main = example.parent / due.load(example)["ledger"]
    assert household.load(main).owed_account == "Assets:Owed"
    assert cli.main(["check", str(main)]) == 0
