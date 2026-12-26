"""Made-up expenses and payments, all in US dollars."""

import json
from pathlib import Path

import pytest
from test_due import item, run, step, target  # noqa: F401 (run is a fixture)

from beancount_household import due


def dinner(command):
    assert command("add", "Dinner", "expect-by", "2030-02-15", "collect", "--owner", "Sam", "--amount", "120")[0] == 0
    assert command("share", "dinner", "40", "Pat", "Kim")[0] == 0
    assert command("change", "dinner", "--group", "Friends")[0] == 0


def saved():
    return due.load("due.json")["items"][0]


def refused(command, *args):
    before = Path("due.json").read_bytes()
    code, _, err = command(*args)
    assert code == 1 and err
    assert Path("due.json").read_bytes() == before
    return err


def test_typed_dinner(run):  # noqa: F811
    dinner(run)
    run("paid", "dinner", "25", "--from", "PAT", "--on", "2030-02-06")
    assert saved()["payments"] == [{"date": "2030-02-06", "amount": "25", "from": "Pat"}]
    for output in (run()[1], run("show", "dinner")[1]):
        assert "Pat" in output and "Kim" in output and "typed" in output and "2030-02-06" in output
        assert "paid $25" in output and "$15 left" in output and "$40 left" in output and "$55 left" in output
    out = run("statement", "frIEnds")[1]
    assert "Friends" in out and "2030-02-08" in out and "Dinner, $120" in out
    assert "Pat: $40 share, paid $25 on 2030-02-06, $15 left" in out
    assert "Kim: $40 share, $40 left" in out and "Pat $15, Kim $40. Total $55" in out
    run("share", "dinner", "35", "pat")
    assert saved()["shares"][0] == {"name": "Pat", "amount": "35"}
    run("paid", "dinner", "10", "--from", "pat")
    run("paid", "dinner", "40", "--on", "2030-02-01")
    assert saved()["payments"][-1]["from"] == "Kim"
    assert "paid in full, so mark it done" in run()[1] and "done" not in saved()["steps"][0]
    assert "Dinner" not in run("statement", "friends")[1]
    assert "Dinner" in run("statement", "friends", "--all")[1]
    run("paid", "dinner", "--undo")
    assert saved()["payments"][-1]["amount"] == "10"
    run("share", "dinner", "none", "kIM")
    assert len(saved()["shares"]) == 1
    run("change", "dinner", "--group", "none")
    assert "group" not in saved() and run("statement", "friends")[0] == 1


def test_invalid_payments_and_changes_are_atomic(run):  # noqa: F811
    dinner(run)
    refused(run, "paid", "dinner", "--undo")
    refused(run, "paid", "dinner", "10")
    refused(run, "paid", "dinner", "10", "--from", "Sam")
    refused(run, "paid", "dinner", "10", "--from", "Pat", "--on", "2030-02-09")
    refused(run, "paid", "dinner", "0", "--from", "Pat")
    refused(run, "share", "dinner", "41", "Sam")
    refused(run, "change", "dinner", "--amount", "none")
    run("paid", "dinner", "35", "--from", "Pat")
    refused(run, "paid", "dinner", "5.01", "--from", "Pat")
    refused(run, "paid", "dinner", "1", "--undo")
    refused(run, "share", "dinner", "none", "Kim", "Pat")
    refused(run, "share", "dinner", "34", "Pat")
    run("paid", "dinner", "--undo")
    run("share", "dinner", "none", "Pat", "Kim")
    assert "shares" not in saved() and "payments" not in saved()
    refused(run, "paid", "dinner", "20", "--from", "Pat")
    run("paid", "dinner", "119.99")
    refused(run, "paid", "dinner", "0.02")
    assert "$0.01 left" in run("statement", "friends")[1]
    run("paid", "dinner", "0.01")
    assert "paid in full, so mark it done" in run()[1]


def test_statement_only_prints_allowed_fields(run):  # noqa: F811
    one = item(target(text="MARKER", counts_account="Assets:MARKER", counts_from="2030-01-01", progress="1111",
                      progress_on="2030-01-31"), name="Dinner", id="marker", source="MARKER", state="waiting", waiting_on="MARKER",
               owner="MARKER", group="Friends", amount="50", shares=[{"name": "Pat", "amount": "30"}],
               payments=[{"from": "Pat", "amount": "20", "date": "2030-02-05"}], account="Assets:MARKER", link="MARKER",
               history=[{"steps": [{"id": 1, "date": "2030-01-01"}], "skipped": "MARKER"}])
    two = item(step(text="MARKER"), name="Lunch", id="marker-two", group="FRIENDS", amount="20", owner="MARKER",
               shares=[{"name": "pat", "amount": "15"}])
    other = item(step(text="MARKER"), name="MARKER", id="marker-other", owner="MARKER", group="MARKER", amount="1111")
    gone = dict(other, id="marker-gone", group="Friends", state="given up", reason="MARKER")
    due.save("due.json", {"version": 1, "items": [one, two, other, gone], "monthly_spending": "1"})
    code, out, err = run("statement", "friends", "--all")
    assert code == 0 and not err
    assert "Dinner" in out and "Lunch" in out and "Pat $25. Total $25" in out
    for private in ("marker", "waiting", "given up", "do by", "spending", "1,111", "3,000", "warning", "2030-01", "typed"):
        assert private not in out.lower()


@pytest.mark.parametrize("finish", [("done", "dinner", "1"), ("skip", "dinner", "away")])
def test_repeat_and_undo(run, finish):  # noqa: F811
    dinner(run)
    run("change", "dinner", "--repeats", "monthly")
    run("change", "dinner", "1", "--type", "do-by", "--target", "400", "--counts-account", "Expenses:Dining",
        "--counts-from", "2030-01-16")
    run("paid", "dinner", "5", "--from", "Pat")
    before = Path("due.json").read_bytes()
    assert run(*finish)[0] == 0
    now = saved()
    assert "payments" not in now and len(now["shares"]) == 2
    assert now["history"][-1]["payments"] == [{"from": "Pat", "amount": "5", "date": "2030-02-08"}]
    assert now["steps"][0]["counts_from"] == "2030-02-16"
    run("paid", "dinner", "7", "--from", "Kim")
    refused(run, "change", "dinner", "1", "--not-done")
    run("paid", "dinner", "--undo")
    assert run("change", "dinner", "1", "--not-done")[0] == 0
    assert Path("due.json").read_bytes() == before


@pytest.mark.parametrize("fields", [
    {"group": " "}, {"group": 2}, {"shares": "Pat"}, {"shares": []}, {"shares": [{"name": "Pat", "amount": 1}]},
    {"shares": [{"name": "Pat", "amount": "40", "more": "1"}]}, {"shares": [{"name": "Pat", "amount": "41"}]},
    {"shares": [{"name": "Pat", "amount": "4"}, {"name": "PAT", "amount": "5"}]},
    {"payments": {}}, {"payments": [{"date": "2030-02-30", "amount": "25"}]},
    {"payments": [{"date": "2030-02-01", "amount": "25", "from": "Pat"}]},
    {"payments": [{"date": "2030-02-01", "amount": "0"}]},
    {"link": "acme"}, {"account": "Assets:Owed"}, {"link": "^acme", "account": "Assets:Owed"},
    {"link": "acme", "account": "not an account"}, {"link": "acme", "account": "Assets:Owed", "repeats": "monthly"},
    {"steps": [target(counts_account="Assets:Owed")]}, {"steps": [target(counts_from="2030-01-01")]},
    {"steps": [step(counts_account="Assets:Owed", counts_from="2030-01-01")]},
    {"steps": [target(counts_account="Assets:Owed", counts_from="soon")]},
    {"steps": [step(), target(2, "+45d", after=1, counts_account="Assets:Owed", counts_from="2030-01-01")], "repeats": "yearly"},
])
def test_bad_new_fields_name_item(tmp_path, fields):
    path = tmp_path / "due.json"
    path.write_text(json.dumps({"version": 1, "items": [item(step(), amount="40", **fields)]}))
    with pytest.raises(due.DueError, match="Thing:"):
        due.load(path)


def test_payment_input_errors_name_the_item(run):  # noqa: F811
    dinner(run)
    for args in [("paid", "dinner", "2.5"), ("share", "dinner", "0", "Sam"),
                 ("paid", "dinner", "5", "--from", "Pat", "--on", "2030-02-09")]:
        assert "Dinner" in refused(run, *args)


def test_new_nested_keys_have_a_stable_order(tmp_path):
    path = tmp_path / "due.json"
    one = item(target(counts_from="2030-01-01", counts_account="Expenses:Dining"),
               payments=[{"from": "Pat", "amount": "20", "date": "2030-02-05"}], shares=[{"amount": "30", "name": "Pat"}],
               account="Assets:Owed", link="acme", group="Friends", amount="50")
    due.save(path, {"items": [one], "ledger": "acme.beancount", "version": 1})
    data = due.load(path)
    assert list(data) == ["version", "ledger", "items"]
    current = data["items"][0]
    assert list(current) == ["id", "name", "owner", "amount", "state", "group", "shares", "payments", "link", "account", "steps"]
    assert list(current["shares"][0]) == ["name", "amount"]
    assert list(current["payments"][0]) == ["date", "amount", "from"]
    assert list(current["steps"][0])[-2:] == ["counts_account", "counts_from"]
