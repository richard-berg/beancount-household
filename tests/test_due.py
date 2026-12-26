"""All data here is made up."""

import copy
import datetime
import json
import os
from pathlib import Path

import pytest

from beancount_household import cli, due, due_commands

EXAMPLE = Path(__file__).parent.parent / "examples" / "due.json"
OFFER = [  # what someone types at the questions, for the offer in issue 10
    "Acme Bank bonus", "Sam", "400", "acme.example/bonus", "unconfirmed", "",
    "check", "ask if past customers qualify", "2030-02-15",
    "do by", "open the account", "", "1", "2030-03-15",
    "do by", "move in 5000", "", "2", "45d",
    "expect by", "bonus paid", "3", "2030-08-31",
    "hold until", "keep the money in the new account", "5000", "3", "2031-03",
    "", "y",
]


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run `due` on a list in a temporary folder, on February 8, 2030. Returns (exit code, output, errors)."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(due_commands, "today", lambda: datetime.date(2030, 2, 8))

    def run(*args, answers=()):
        remaining = iter(answers)

        def answer(_prompt):
            try:
                return next(remaining)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr("builtins.input", answer)
        code = cli.main(["due", *args])
        assert not list(remaining), "not every answer was used"
        got = capsys.readouterr()
        return code, got.out, got.err

    return run


@pytest.fixture
def on(monkeypatch):
    return lambda day: monkeypatch.setattr(due_commands, "today", lambda: datetime.date.fromisoformat(day))


def item(*steps, **fields):
    return {"id": "thing", "name": "Thing", "owner": "Sam", "state": "planned", "steps": list(steps), **fields}


def step(number=1, date="2030-03-01", type="do by", **fields):
    return {"id": number, "type": type, "text": f"part {number}", "date": date, **fields}


def view(*items, today="2030-02-08", **kwargs):
    data = {"version": 1, "items": list(items)}
    due.validate(data)
    return due.view(data, datetime.date.fromisoformat(today), **kwargs)


def sections(text):
    """Map each part of the view to the steps in it."""
    found, name = {}, None
    for line in text.splitlines():
        if line in due.SECTIONS:
            name = line
        elif line.endswith("]"):
            found.setdefault(name, []).append(line.rsplit("[", 1)[1][:-1])
    return found


# --- entering and following an item ---


def test_offer_from_first_question_to_last_step(run, on):
    assert run("add", answers=OFFER)[0] == 0
    out = run()[1]
    assert sections(out) == {"Next 14 days": ["acme-bank-bonus 1"]}  # the rest is quiet
    assert "then: open the account, do by 2030-03-15" in out  # but the deadline behind it shows
    run("done", "acme", "1")
    assert sections(run()[1]) == {"Next 60 days": ["acme-bank-bonus 2"]}
    on("2030-03-10")
    run("done", "acme", "2")
    out = run()[1]
    assert sections(out) == {"Next 60 days": ["acme-bank-bonus 3"]} and "2030-04-24" in out  # 45 days after it was opened
    run("done", "acme", "3")
    out = run("show", "--all")[1]
    assert sections(out) == {"Waiting on others": ["acme-bank-bonus 4"], "Later": ["acme-bank-bonus 5"]}
    assert "2031-03-31" in out and "holding $5,000" in out
    on("2030-08-20")
    run("done", "acme", "4")
    run("change", "acme", "--state", "arrived")
    on("2031-03-31")
    out = run()[1]
    assert sections(out) == {"Next 14 days": ["acme-bank-bonus 5"]} and "free now" in out
    assert "arrived" in run("done", "acme", "5")[1]
    assert run()[1].startswith("Nothing overdue")


def test_example_matches_what_the_questions_build(run):
    run("add", answers=OFFER)
    assert json.loads(EXAMPLE.read_text(encoding="utf-8"))["items"][0] == due.load("due.json")["items"][0]


def test_commands_build_the_same_offer_as_the_questions(run):
    run("add", answers=OFFER)
    run("--file", "b.json", "add", "Acme Bank bonus", "check", "2030-02-15", "ask if past customers qualify",
        "--owner", "Sam", "--amount", "$400", "--source", "acme.example/bonus", "--state", "unconfirmed")
    run("step", "acme", "do-by", "2030-03-15", "open the account", "--after", "1", "--file", "b.json")
    run("step", "acme", "do-by", "45d", "move in 5000", "--after", "2", "--file", "b.json")
    run("step", "acme", "expect-by", "2030-08-31", "bonus paid", "--after", "3", "--file", "b.json")
    run("step", "acme", "hold", "2031-03", "keep the money in the new account", "--held", "5,000", "--after", "3", "--file", "b.json")
    assert Path("b.json").read_bytes() == Path("due.json").read_bytes()


def test_wrong_answers_are_asked_again(run):
    answers = ["Refund", "Sam", "4.5", "4.50", "", "soon", "", "daily", "", "ex", "exp", "expect", "Acme pays", "2030-02-30", "+5d", "2030-03", "", ""]
    assert run("add", answers=answers)[0] == 0
    assert due.load("due.json")["items"][0] == {
        "id": "refund", "name": "Refund", "owner": "Sam", "amount": "4.50", "state": "planned",
        "steps": [{"id": 1, "type": "expect by", "text": "Acme pays", "date": "2030-03"}]}
    assert "no source" in run()[1]


def test_owner_defaults_to_the_last_one(run):
    run("add", "A", "check", "2030-03-01", "x", "--owner", "Pat")
    run("add", answers=["B", "", "", "", "waiting", "Kim", "", "check", "x", "2030-03-01", "", ""])
    assert due.load("due.json")["items"][1]["owner"] == "Pat" and "waiting on Kim" in run("show", "B")[1]


def test_naming_who_implies_waiting(run):
    run("add", "Refund", "expect-by", "2030-03-01", "Acme pays", "--owner", "Sam", "--waiting-on", "Acme")
    assert "waiting on Acme" in run("show", "refund")[1]


def test_stopping_or_saying_no_saves_nothing(run):
    assert "nothing was saved" in run("add", answers=OFFER[:9])[2]
    assert "nothing was saved" in run("add", answers=[*OFFER[:-1], "n"])[2]
    assert os.listdir() == []


def answers_creating_list_at_confirmation(contents):
    yield from OFFER[:-1]
    Path("due.json").write_bytes(contents)
    yield OFFER[-1]


def test_add_preserves_list_created_during_questions(run):
    existing = item(step(), id="acme-bank-bonus", name="Acme Bank bonus", owner="Pat")
    contents = json.dumps({"version": 1, "items": [existing]}).encode()
    assert run("add", answers=answers_creating_list_at_confirmation(contents))[0] == 0
    added = {**due.load(EXAMPLE)["items"][0], "id": "acme-bank-bonus-2"}
    assert due.load("due.json")["items"] == [existing, added]


def test_add_rejects_invalid_list_created_during_questions(run):
    contents = b'{"version": 2, "items": []}\n'
    code, _, err = run("add", answers=answers_creating_list_at_confirmation(contents))
    assert Path("due.json").read_bytes() == contents
    assert code == 1 and "due.json: version 2 isn't supported, only 1" in err


def test_hash_is_ordinary_text(run):
    run("add", "Example Card #4", "check", "2030-03-01", "ask about #1 after #2; then + wait", "--owner", "Sam", "--source", "note #7")
    out = run()[1]
    assert "Example Card #4: check, ask about #1 after #2; then + wait" in out and "note #7" in out
    assert run("done", "Card #4", "1")[0] == 0


def test_change_give_up_and_undo(run):
    run("add", answers=OFFER)
    run("change", "acme", "--amount", "450", "--source", "none", "--waiting-on", "Pat")
    run("change", "acme", "4", "--date", "2030-09?", "--text", "bonus lands")
    run("change", "acme", "5", "--held", "none", "--after", "4")
    got = due.load("due.json")["items"][0]
    assert (got["amount"], got["state"], got["waiting_on"], "source" in got) == ("450", "waiting", "Pat", False)
    assert got["steps"][3] == {"id": 4, "type": "expect by", "text": "bonus lands", "date": "2030-09", "unconfirmed": True, "after": 3}
    assert "held" not in got["steps"][4]
    run("change", "acme", "4", "--date", "2030-09-15")  # confirmed now
    assert "unconfirmed" not in due.load("due.json")["items"][0]["steps"][3]
    run("give-up", "acme", "bank said no")
    assert "given up: bank said no" in run("show", "acme")[1] and run()[1].startswith("Nothing overdue")
    run("change", "acme", "--state", "in-progress")
    assert "reason" not in due.load("due.json")["items"][0] and sections(run()[1])

    run("add", "Bill", "do-by", "2030-02-09", "pay it", "--owner", "Sam")
    assert "arrived" in run("done", "bill", "1")[1]
    assert "in progress" in run("change", "bill", "1", "--not-done")[1]


@pytest.mark.parametrize("args, message", [
    (["done", "acme", "2"], "step 2: is done, but step 1 that it waits for isn't"),
    (["done", "acme", "1", "--on", "2030-02-09"], "in the future"),
    (["done", "acme", "9"], "has no step 9"),
    (["done", "bonus", "1"], "matches several items: acme-bank-bonus, acme-bank-bonus-2"),
    (["done", "zebra", "1"], "no item matches 'zebra'"),
    (["change", "acme-bank-bonus", "--state", "lost"], "state 'lost' must be one of"),
    (["change", "acme-bank-bonus", "--state", "waiting"], "'waiting' needs waiting_on"),
    (["change", "acme-bank-bonus", "--state", "given-up"], "due give-up"),
    (["change", "acme-bank-bonus", "--state", "arrived"], "mark step 3 done before calling this arrived"),
    (["change", "acme-bank-bonus", "--date", "2030-01-01"], "which step"),
    (["change", "acme-bank-bonus", "1", "--owner", "Pat"], "leave out the step number"),
    (["change", "acme-bank-bonus"], "nothing to change"),
    (["change", "acme-bank-bonus", "1", "--after", "3"], "waits in a circle"),
    (["change", "acme-bank-bonus", "2", "--date", "2030-02-01"], "before step 1 that it waits for"),
    (["change", "acme-bank-bonus", "2", "--date", "2030-03"], "needs a day"),
    (["change", "acme-bank-bonus", "--amount", "12,34"], "must be dollars"),
    (["give-up", "acme-bank-bonus", " "], "reason must be one line of text"),
    (["step", "acme-bank-bonus", "do-by", "45d", "x"], "must wait for one"),
    (["step", "acme-bank-bonus", "do-by", "2030-03-01", "x", "--held", "5"], "only a 'hold until' step"),
    (["add", "C", "check", "2030-03-01", "x"], "--owner is needed"),
    (["add", "C"], "or nothing at all"),
    (["step", "acme-bank-bonus", "check", "2030-03-01", "x", "--kind", "credit"], "--kind needs --target"),
    (["progress", "acme-bank-bonus", "5"], "has 0 unfinished targets"),
])
def test_refused_changes_leave_the_file_alone(run, args, message):
    run("add", answers=OFFER)
    run("add", answers=OFFER)
    before = Path("due.json").read_bytes()
    if args[1] == "acme":
        args = [args[0], "acme-bank-bonus", *args[2:]]
    code, _, err = run(*args)
    assert code == 1 and message in err
    assert Path("due.json").read_bytes() == before and os.listdir() == ["due.json"]


# --- the view ---


def test_sections_by_date():
    days = {1: "2030-02-07", 2: "2030-02-08", 3: "2030-02-22", 4: "2030-02-23", 5: "2030-04-09", 6: "2030-04-10"}
    thing = item(*(step(n, d) for n, d in days.items()))
    assert sections(view(thing)) == {"Overdue": ["thing 1"], "Next 14 days": ["thing 2", "thing 3"], "Next 60 days": ["thing 4", "thing 5"]}
    assert "1 more step later" in view(thing) and sections(view(thing, everything=True))["Later"] == ["thing 6"]
    assert "1 day late" in view(thing) and "today" in view(thing) and "in 14 days" in view(thing)


def test_waiting_on_others():
    late, coming = step(1, "2030-02-01", "expect by"), step(2, "2031-01-01", "expect by")
    assert sections(view(item(late, coming))) == {"Overdue": ["thing 1"], "Waiting on others": ["thing 2"]}
    asked = item(step(1, "2030-02-10"), step(2, "2030-03-20"), state="waiting", waiting_on="Pat")
    assert sections(view(asked)) == {"Next 14 days": ["thing 1"], "Waiting on others": ["thing 2"]}  # my own deadline still shows


def test_passed_opening_is_open_until_a_deadline_behind_it_passes():
    thing = item(step(1, "2030-02-01", "opens"), step(2, "2030-02-20", after=1))
    assert sections(view(thing)) == {"Next 14 days": ["thing 1"]} and "open now" in view(thing)
    assert sections(view(thing, today="2030-02-21")) == {"Overdue": ["thing 1"]}


def test_deadline_behind_moves_a_step_up():
    # Step 2's date moved past step 3's, because step 1 was done late.
    thing = item(step(1, "2030-01-01", done="2030-02-01"), step(2, "+3m", after=1), step(3, "2030-02-15", after=2))
    out = view(thing)
    assert sections(out) == {"Next 14 days": ["thing 2"]} and "2030-05-01" in out and "then: part 3, do by 2030-02-15" in out


def test_finished_item_with_no_state_is_not_forgotten():
    assert "every step is done" in view(item(step(done="2030-02-01")))


@pytest.mark.parametrize("start, count, unit, end", [
    ("2030-03-10", 45, "d", "2030-04-24"), ("2030-01-31", 1, "m", "2030-02-28"), ("2031-11-30", 3, "m", "2032-02-29"),
    ("2030-12-15", 12, "m", "2031-12-15"), ("2030-12-25", 2, "w", "2031-01-08")])
def test_shift(start, count, unit, end):
    assert str(due.shift(datetime.date.fromisoformat(start), count, unit)) == end


# --- repeats ---


def repeating(*steps, repeats="monthly", **fields):
    return item(*steps, repeats=repeats, **fields)


@pytest.mark.parametrize("repeats, date, day, expected", [
    ("monthly", "2030-01-31", None, ["2030-02-28", "2030-03-31", "2030-04-30"]),
    ("monthly", "2030-01-30", None, ["2030-02-28", "2030-03-30", "2030-04-30", "2030-05-30"]),
    ("monthly", "2030-04-30", 31, ["2030-05-31", "2030-06-30"]),
    ("monthly", "2030-04-30", 30, ["2030-05-30", "2030-06-30", "2030-07-30"]),
    ("quarterly", "2030-06-30", 31, ["2030-09-30", "2030-12-31", "2031-03-31"]),
    ("twice a year", "2030-06-30", 31, ["2030-12-31", "2031-06-30"]),
    ("yearly", "2030-12-31", None, ["2031-12-31"]),
    ("yearly", "2031-02-28", 31, ["2032-02-29", "2033-02-28"]),
    ("yearly", "2031-02-28", 28, ["2032-02-28", "2033-02-28"]),
    ("membership year", "2030-04-12", None, ["2031-04-12", "2032-04-12"]),
])
def test_dates_of_later_periods(repeats, date, day, expected):
    thing = repeating(step(1, date, "expires", **({"day": day} if day else {})), repeats=repeats)
    got = []
    for _ in expected:
        due.next_period(thing)
        due.check_item(thing)
        got.append(thing["steps"][0]["date"])
    assert got == expected


def test_month_only_and_relative_dates_repeat():
    thing = repeating(step(1, "2030-11-15"), step(2, "+10d", after=1), step(3, "2030-11", "expect by", after=2))
    due.next_period(thing)
    assert [s["date"] for s in thing["steps"]] == ["2030-12-15", "+10d", "2030-12"]


def test_unclear_month_end_must_be_settled(run):
    args = ["add", "Credit", "expires", "2030-06-30", "use it", "--owner", "Sam", "--repeats", "twice-a-year"]
    assert "--month-end yes or no" in run(*args)[2]
    assert run(*args, "--month-end", "yes")[0] == 0
    run("skip", "credit")
    assert due.load("due.json")["items"][0]["steps"][0]["date"] == "2030-12-31"
    run("add", answers=["Dues", "", "", "", "", "monthly", "do", "pay", "", "2030-04-30", "no", "", ""])
    assert due.load("due.json")["items"][1]["steps"][0]["day"] == 30


def test_finishing_a_period_brings_up_the_next_when_it_starts(run, on):
    run("add", "Credit", "expires", "2030-03-31", "use it", "--owner", "Sam", "--repeats", "quarterly", "--state", "unconfirmed")
    out = run("done", "credit", "1")[1]
    assert "expires 2030-06-30: use it" in out and "Last period: done 2030-02-08. 1 period so far." in out and "planned" in out
    assert run()[1].startswith("Nothing overdue")  # this quarter's is used, and the next hasn't started
    on("2030-03-31")
    assert sections(run()[1]) == {}
    on("2030-05-15")
    out = run()[1]
    assert sections(out) == {"Next 60 days": ["credit 1"]} and "repeats quarterly" in out


@pytest.mark.parametrize("date", ["2030-02-15", "2030-01-31"])
def test_done_by_mistake_goes_back_a_period(run, date):
    run("add", "Bill", "do-by", date, "pay it", "--owner", "Sam", "--repeats", "monthly", "--target", "90", "--kind", "credit")
    run("progress", "bill", "40")
    before = Path("due.json").read_bytes()
    run("done", "bill", "1")
    assert Path("due.json").read_bytes() != before
    run("change", "bill", "1", "--not-done")
    assert Path("due.json").read_bytes() == before
    run("done", "bill", "1")
    run("progress", "bill", "5")
    assert "already changed" in run("change", "bill", "1", "--not-done")[2]


@pytest.mark.parametrize("start, next_date, change", [
    ("2030-02-15", "2030-03-15", ["1", "--date", "2030-03-20"]),
    ("2030-01-31", "2030-02-28", ["1", "--month-end", "no"]),
    ("2030-02-15", "2030-03-15", ["--repeats", "none"]),
])
def test_undo_preserves_edits_to_the_next_period(run, start, next_date, change):
    assert run("add", "Acme", "do-by", start, "pay it", "--owner", "Sam", "--repeats", "monthly")[0] == 0
    assert run("done", "acme", "1")[0] == 0
    assert due.load("due.json")["items"][0]["steps"][0]["date"] == next_date
    assert run("change", "acme", *change)[0] == 0
    before = Path("due.json").read_bytes()
    code, _, err = run("change", "acme", "1", "--not-done")
    assert code == 1 and "already changed" in err
    assert Path("due.json").read_bytes() == before


def test_catching_up_after_months_away(run, on):
    run("add", "Credit", "expires", "2030-01-31", "use it", "--owner", "Sam", "--repeats", "monthly")
    on("2030-05-10")
    out = run("show", "--today", "2030-05-10")[1]
    assert sections(out) == {"Overdue": ["credit 1"]} and "4 periods missed" in out and "due skip credit --missed" in out
    run("skip", "credit", "away", "--missed")
    got = due.load("due.json")["items"][0]
    assert got["steps"][0]["date"] == "2030-05-31" and [p["skipped"] for p in got["history"]] == ["away"] * 4
    assert "no period is over yet" in run("skip", "credit", "--missed")[2]


def test_missed_periods_count_from_the_right_day():
    thing = repeating(step(1, "2030-02-28", "expires", day=31))
    assert due.periods_missed(thing, datetime.date(2030, 3, 31)) == 1  # March's ends on the 31st, not the 28th
    assert due.periods_missed(thing, datetime.date(2030, 4, 1)) == 2


def test_only_repeating_items_skip(run):
    run("add", "Bill", "do-by", "2030-02-15", "pay it", "--owner", "Sam")
    assert "due give-up bill" in run("skip", "bill")[2]
    run("change", "bill", "--repeats", "yearly")
    assert "never arrives for good" in run("change", "bill", "--state", "arrived")[2]
    assert run("skip", "bill")[0] == 0


# --- targets ---


def target(number=1, date="2030-04-19", amount="3000", kind="spending", **fields):
    return step(number, date, target=amount, kind=kind, **fields)


def test_progress_and_weekly_pace(run):
    run("add", "Card bonus", "do-by", "2030-04-19", "spend on the card", "--owner", "Sam", "--target", "3,000")
    assert "$3,000 target, no progress entered; $3,000 left, $300 a week" in run()[1]  # 70 days
    run("progress", "card", "$1,200.50", "--on", "2030-02-05")
    out = run()[1]
    assert "$1,200.50 of $3,000 as of 2030-02-05; $1,799.50 left, $180 a week" in out
    assert sections(out) == {"Targets further out": ["card-bonus 1"]}  # 70 days away, but too soon to forget
    run("progress", "card", "3000")
    assert "reached, so mark it done" in run()[1]
    assert "future" in run("progress", "card", "1", "--on", "2030-02-09")[2]


@pytest.mark.parametrize("kind", due.KINDS)
def test_target_kinds(run, kind):
    run("add", "Plan", "expires", "2030-12-31", "reach it", "--owner", "Sam", "--target", "1500", "--kind", kind, "--repeats", "yearly")
    run("progress", "plan", "0")
    assert f"{kind} target $1,500, $0 as of 2030-02-08" in run("show", "plan")[1]
    assert "$1,500 left" in run()[1]


def test_no_pace_in_the_last_week_or_after():
    assert "$3,000 left\n" in view(item(target(date="2030-02-15"))) + "\n"
    assert "a week" not in view(item(target(date="2030-02-01")))


def test_progress_needs_to_know_which_target(run):
    run("add", "Two", "do-by", "2030-03-01", "a", "--owner", "Sam", "--target", "10")
    run("step", "two", "do-by", "2030-03-02", "b", "--target", "20")
    run("step", "two", "check", "2030-03-02", "c")
    assert "2 unfinished targets; add --step" in run("progress", "two", "5")[2]
    assert "step 3 has no unfinished target" in run("progress", "two", "5", "--step", "3")[2]
    assert run("progress", "two", "5", "--step", "2")[0] == 0
    run("change", "two", "2", "--target", "none")
    assert set(due.load("due.json")["items"][0]["steps"][1]) == {"id", "type", "text", "date"}
    assert "--kind needs --target" in run("change", "two", "2", "--kind", "credit")[2]


def test_warning_when_targets_need_more_than_the_monthly_amount(run):
    run("add", "Card A", "do-by", "2030-04-09", "spend", "--owner", "Sam", "--target", "3000")  # 60 days: 1500 in the next 30
    run("add", "Card B", "do-by", "2030-02-20", "spend", "--owner", "Sam", "--target", "1000")  # due sooner: all of it
    run("add", "Plan", "do-by", "2030-02-20", "reach it", "--owner", "Sam", "--target", "9000", "--kind", "deductible")
    assert "Warning" not in run()[1]
    run("limit", "2,500")
    assert "Warning" not in run()[1]
    run("limit", "2499")
    assert "spending targets need $2,500 in the next 30 days, over your $2,499: Card A, Card B" in run()[1]
    run("progress", "card a", "500")
    assert "Warning" not in run()[1]
    run("limit", "none")
    assert "monthly_spending" not in due.load("due.json")


@pytest.mark.parametrize(("amount", "limit", "expected"), [
    ("1800", "300", None),
    ("1800", "299.99", "Warning: spending targets need $300 in the next 30 days, over your $299.99: Acme"),
    ("1800.01", "300", "Warning: spending targets need $301 in the next 30 days, over your $300: Acme"),
])
def test_spending_warning_at_monthly_limit(amount, limit, expected):
    card = item(target(date="2030-06-30", amount=amount), name="Acme")
    data = {"version": 1, "monthly_spending": limit, "items": [card]}
    due.validate(data)
    assert due.spending_warning(data, datetime.date(2030, 1, 1)) == expected


def test_spending_warning_combines_fractional_needs_before_rounding():
    # Over 45, 90 and 180 days, the next 30 days need (200 + 350 + 350) / 3 dollars.
    card = item(target(1, "2030-02-15", "100"), target(2, "2030-04-01", "350"), target(3, "2030-06-30", "700"))
    data = {"version": 1, "monthly_spending": "300", "items": [card]}
    due.validate(data)
    assert due.spending_warning(data, datetime.date(2030, 1, 1)) is None


def test_waiting_targets_do_not_count_yet():
    data = {"version": 1, "monthly_spending": "100", "items": [item(step(1), target(2, after=1))]}
    due.validate(data)
    assert due.spending_warning(data, datetime.date(2030, 2, 8)) is None


def test_money_tied_up_and_when_it_is_free():
    def hold(number, date, held, **fields):
        return step(number, date, "hold until", held=held, **fields)

    out = view(item(hold(1, "2030-12", "5000"), hold(2, "2030-02-01", "250.50"), step(3), hold(4, "2031-01-01", "9", after=3)))
    assert "Tied up in holds: $5,250.50. Free: $250.50 now (Thing), $5,000 2030-12-31 (Thing)" in out
    assert "Tied up" not in view(item(step()))

    out = view(item(
        hold(2, "2030-12-31", "80.75"),
        hold(1, "2030-12", "1200.30"),
        step(3),
        hold(4, "2030-12-31", "9", after=3),
    ))
    assert [line for line in out.splitlines() if line.startswith("Tied up in holds:")] == [
        "Tied up in holds: $1,281.05. Free: $1,200.30 2030-12-31 (Thing), $80.75 2030-12-31 (Thing)"
    ]


def test_repeating_hold_counts_only_after_the_previous_date(run):
    run("add", "Acme", "hold-until", "2030-02-15", "keep funds", "--owner", "Sam", "--held", "100", "--repeats", "monthly")
    run("add", "Deposit", "hold-until", "2030-02-28", "keep funds", "--owner", "Sam", "--held", "25")
    assert run("done", "acme", "1", "--on", "2030-02-08")[0] == 0
    data = due.load("due.json")

    for day in range(8, 16):
        assert due.tied_up(data, datetime.date(2030, 2, day)) == "Tied up in holds: $25. Free: $25 2030-02-28 (Deposit)"
    assert due.tied_up(data, datetime.date(2030, 2, 16)) == (
        "Tied up in holds: $125. Free: $25 2030-02-28 (Deposit), $100 2030-03-15 (Acme)"
    )


@pytest.mark.parametrize("today, section", [("2030-02-03", "Next 14 days"), ("2030-02-08", "Overdue")])
def test_repeating_hold_changed_from_relative_to_fixed_date(run, today, section):
    run("add", "Acme", "opens", "2030-01-01", "open account", "--owner", "Sam", "--repeats", "monthly")
    run("step", "acme", "hold-until", "1d", "keep funds", "--after", "1", "--held", "100")
    run("step", "acme", "do-by", "2030-01-05", "move funds", "--after", "2")
    for number, date in [("1", "2030-01-01"), ("2", "2030-01-02"), ("3", "2030-01-05")]:
        assert run("done", "acme", number, "--on", date)[0] == 0
    assert run("change", "acme", "2", "--date", "2030-02-02")[0] == 0
    assert run("done", "acme", "1", "--on", "2030-02-01")[0] == 0

    code, out, err = run("show", "--today", today)
    assert code == 0 and not err
    assert sections(out) == {section: ["acme 2"]}
    assert "free now" in out
    assert [line for line in out.splitlines() if line.startswith("Tied up in holds:")] == [
        "Tied up in holds: $100. Free: $100 now (Acme)"
    ]


# --- the file ---


@pytest.mark.parametrize("bad, message", [
    (item(step(date="2030-02-30")), "Thing: step 1: invalid date '2030-02-30'"),
    (item(step(date="20300301")), "invalid date"),
    (item(step(date="3030-03-01")), "invalid date"),
    (item(step(date=20300301)), "invalid date"),
    (item(step(done="2030-13-01")), "invalid date"),
    (item(step(), state="lost"), "Thing: unknown state 'lost'"),
    (item(step(), state="given up"), "needs reason"),
    (item(step(), reason="x"), "reason is only for 'given up'"),
    (item(step(), state=["planned"]), "unknown state"),
    (item(step(type="pay")), "Thing: step 1: unknown type 'pay'"),
    (item(step(1, after=2), step(2, after=1)), "Thing: step 1: waits in a circle"),
    (item(step(1, after=2, done="2030-02-01"), step(2, after=1, done="2030-02-01")), "waits in a circle"),
    (item(step(after=1)), "waits in a circle"),
    (item(step(after=7)), "waits for step 7, which doesn't exist"),
    (item(step(after=True)), "waits for step True"),
    (item(step(), step()), "same id"),
    (item(step(True)), "whole number"),
    (item(), "at least one step"),
    (item(step(), amount=400), "amount must be dollars as text"),
    (item(step(), amount="0"), "amount must be dollars"),
    (item(step(), amount="-5"), "amount must be dollars"),
    (item(step(), owner=""), "owner must be one line"),
    (item(step(), name="A\nB"), "name must be one line"),
    (item(step(), colour="red"), "unknown field 'colour'"),
    (item(step(colour="red")), "step 1: unknown field 'colour'"),
    (item(step(unconfirmed=False)), "unconfirmed must be true"),
    ({"id": "thing", "name": "Thing"}, "owner is missing"),
    ("Thing", "item 1: expected a record"),
    (repeating(step(), repeats="daily"), "Thing: unknown repeat 'daily'"),
    (repeating(step(), repeats=["monthly"]), "unknown repeat"),
    (repeating(step(date="2030-06-30")), "--month-end yes or no"),
    (repeating(step(date="2030-06-30", day=29)), "day is only for"),
    (repeating(step(date="2030-06-15", day=31)), "day is only for"),
    (repeating(step(), history=[{"steps": []}]), "history, period 1: needs its steps"),
    (repeating(step(), history=[{"steps": [{"id": 1, "date": "2030-02-30"}]}]), "history, period 1: invalid date"),
    (repeating(step(), history=[{"steps": [{"id": 1, "date": "2030-02-01", "text": "x"}]}]), "unknown field 'text'"),
    (item(target(amount="0")), "target must be dollars"),
    (item(target(kind="points")), "unknown kind of target"),
    (item(target(type="check")), "can have a target"),
    (item(step(target="5")), "a target needs a kind"),
    (item(step(progress="5", progress_on="2030-02-01")), "progress needs a target"),
    (item(target(progress="5")), "progress needs its date"),
    (item(target(progress="5", progress_on="soon")), "invalid date"),
])
def test_invalid_items_are_named(tmp_path, bad, message):
    path = tmp_path / "due.json"
    path.write_text(json.dumps({"version": 1, "items": [bad]}))
    with pytest.raises(due.DueError) as e:
        due.load(path)
    assert message in str(e.value) and str(path) in str(e.value)


@pytest.mark.parametrize("text, message", [
    ("{", "Expecting"), ("[]", "expected {"), ('{"version": 2, "items": []}', "version 2 isn't supported"),
    ('{"version": 1, "items": [], "items": []}', "appears twice"), ('{"version": 1, "items": [], "more": 1}', "expected {"),
])
def test_invalid_files(tmp_path, text, message):
    path = tmp_path / "due.json"
    path.write_text(text)
    with pytest.raises(due.DueError, match=message):
        due.load(path)


def test_two_items_cannot_share_an_id():
    with pytest.raises(due.DueError, match="already has the id 'thing'"):
        due.validate({"version": 1, "items": [item(step()), item(step())]})


def test_missing_file_says_what_to_do(run):
    code, _, err = run()
    assert code == 1 and "`due add` creates it" in err


def test_saving_keeps_a_stable_order(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    data = due.load(EXAMPLE)
    due.save(a, data)
    backwards = dict(reversed({**data, "items": [dict(reversed(i.items())) for i in data["items"]]}.items()))
    due.save(b, backwards)
    assert a.read_bytes() == b.read_bytes() == EXAMPLE.read_bytes().replace(b"\r\n", b"\n")


def test_failed_save_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "due.json"
    due.save(path, due.load(EXAMPLE))
    before = path.read_bytes()
    changed = copy.deepcopy(due.load(path))
    changed["items"][0]["name"] = "Changed"

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        due.save(path, changed)
    assert path.read_bytes() == before and os.listdir(tmp_path) == ["due.json"]


def test_example_view(capsys):
    assert cli.main(["due", "--file", str(EXAMPLE), "show", "--today", "2030-02-08"]) == 0
    assert set(sections(capsys.readouterr().out)) == {"Overdue", "Next 14 days", "Next 60 days", "Waiting on others", "Targets further out"}
