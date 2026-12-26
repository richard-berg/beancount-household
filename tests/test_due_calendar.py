"""All data here is made up."""

import datetime
import re

import pytest
from test_due import OFFER, item, on, repeating, run, step, target  # noqa: F401 (on and run are fixtures)

from beancount_household import due, due_calendar

NOW = datetime.datetime(2030, 2, 8, 12, tzinfo=datetime.UTC)


def export(*items, now=NOW):
    data = {"version": 1, "items": list(items)}
    due.validate(data)
    return due_calendar.export(data, now)


def events(text):
    """Read the file back as {ID: {field: value}}."""
    found, event = {}, None
    for line in text.replace("\r\n ", "").split("\r\n"):
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT":
            assert event["UID"] not in found, "two events share an ID"
            found[event["UID"].split("@")[0]] = event
            event = None
        elif event is not None:
            field, _, value = line.partition(":")
            event[field.split(";")[0]] = re.sub(r"\\(.)", lambda m: "\n" if m[1] == "n" else m[1], value)
    return found


def test_event_for_each_step_that_is_not_waiting():
    got = events(export(item(step(1, "2030-02-28"), step(2, "2030-03-15", after=1), step(3, "2031-02", "hold until")))[0])
    assert set(got) == {"thing-1", "thing-3"}
    assert (got["thing-1"]["DTSTART"], got["thing-1"]["DTEND"]) == ("20300228", "20300301")
    assert got["thing-3"]["DTSTART"] == "20310228"  # a month means its last day
    assert got["thing-1"]["SUMMARY"] == "Thing: do by, part 1"
    assert "Then: part 2, do by 2030-03-15" in got["thing-1"]["DESCRIPTION"]


def test_later_file_updates_the_same_events(run, on):  # noqa: F811
    run("add", answers=OFFER)
    data = due.load("due.json")
    first = events(due_calendar.export(data, NOW)[0])
    run("change", "acme", "--name", "Renamed bonus")
    run("change", "acme", "1", "--date", "2030-02-20", "--text", "call the bank")
    second = events(due_calendar.export(due.load("due.json"), NOW + datetime.timedelta(minutes=1))[0])
    assert set(first) == set(second) == {"acme-bank-bonus-1"}
    assert int(second["acme-bank-bonus-1"]["SEQUENCE"]) > int(first["acme-bank-bonus-1"]["SEQUENCE"])
    assert second["acme-bank-bonus-1"]["DTSTAMP"] > first["acme-bank-bonus-1"]["DTSTAMP"]
    assert second["acme-bank-bonus-1"]["DTSTART"] == "20300220"
    run("done", "acme", "1")
    third = events(due_calendar.export(due.load("due.json"), NOW)[0])
    assert third["acme-bank-bonus-1"]["SUMMARY"] == "Done: Renamed bonus: check, call the bank"
    assert "acme-bank-bonus-2" in third


def test_ended_items_say_so():
    kept = step(2, "2030-05", "hold until")
    assert {k: e["SUMMARY"] for k, e in events(export(item(step(1), kept, state="arrived"))[0]).items()} == {
        "thing-1": "Arrived: Thing: do by, part 1", "thing-2": "Thing: hold until, part 2"}
    gone = events(export(item(step(), state="given up", reason="bank said no"))[0])["thing-1"]
    assert gone["SUMMARY"].startswith("Given up: ") and "bank said no" in gone["DESCRIPTION"]


def test_repeating_item_moves_its_event():
    thing = repeating(step(1, "2030-03-31"), repeats="quarterly")
    thing["steps"][0]["day"] = 31
    before = events(export(thing)[0])
    due.next_period(thing)
    after = events(export(thing)[0])
    assert (before["thing-1"]["DTSTART"], after["thing-1"]["DTSTART"]) == ("20300331", "20300630") and set(before) == set(after)


def test_unconfirmed_date_is_marked():
    assert events(export(item(step(unconfirmed=True)))[0])["thing-1"]["SUMMARY"].endswith("(date unconfirmed)")


@pytest.mark.parametrize("text, expected", [
    ("move in 5000", "move in [amount]"),  # equals an amount in the item
    ("move in 5,000.00 now", "move in [amount] now"),
    ("spend $1,234.56, then wait", "spend [amount], then wait"),
    ("pay US$ 70 or $3k", "pay [amount] or [amount]"),
    ("pay 75 dollars", "pay [amount]"),
    ("pay 12.34.", "pay [amount]."),
    ("pay 1,234", "pay [amount]"),
    ("pay 5k", "pay [amount]"),
    ("Card #5000, form 1099, 401k", "Card #5000, form 1099, 401k"),
    ("by 2030-03-15 at acme.example/5000", "by 2030-03-15 at acme.example/5000"),
    ("wait 45 days", "wait 45 days"),
])
def test_amounts_stay_out(text, expected):
    thing = item(step(type="hold until", held="5000"), name="Plan")
    assert due_calendar.hide_amounts(thing, text) == expected


def test_recorded_amounts_never_reach_the_file():
    thing = item(target(1, "2030-04-19", "3000", progress="1200.50", progress_on="2030-02-01", text="spend 3000"),
                 step(2, "2030-05", "hold until", held="5000", text="keep 5000"), step(3, "+5d", after=1, text="then 5000"),
                 amount="400", name="Acme $400 bonus", id="acme-400-bonus")
    text = "".join(line for line in export(thing)[0].splitlines(True) if not line.startswith(("UID", "DT", "SEQ")))
    assert not re.search("3000|5000|1200|400", text)


def test_titles_with_other_numbers_are_reported(run, tmp_path):  # noqa: F811
    run("add", "Taxes", "do-by", "2030-04-15", "send form 1099", "--owner", "Sam")
    run("add", "Dues", "do-by", "2030-04-15", "pay $75", "--owner", "Sam")
    code, out, _ = run("calendar")
    assert code == 0 and "2 events" in out and "send form 1099" in out and "Dues" not in out
    assert (tmp_path / "due.ics").read_bytes().endswith(b"END:VCALENDAR\r\n")


def test_long_and_special_text_survives():
    words = "Zoë; a, b \\ c \N{EURO SIGN} " * 12
    text = export(item(step(text=words.strip())))[0]
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert events(text)["thing-1"]["SUMMARY"] == f"Thing: do by, {words.strip()}"


def test_refuses_bad_file_names_and_empty_lists(run):  # noqa: F811
    run("add", "Bill", "do-by", "2030-04-15", "pay", "--owner", "Sam")
    assert "must end in .ics" in run("calendar", "due.json")[2] and due.load("due.json")["items"]
    with pytest.raises(due.DueError, match="empty"):
        export()


def test_current_and_past_shared_amounts_stay_out():
    thing = repeating(step(text="pay 8765"), step(2, "+5d", after=1, text="collect 7654"), name="Dinner 9876",
                      amount="9999", shares=[{"name": "Pat", "amount": "9876"}], source="receipt 9876",
                      payments=[{"amount": "7654", "date": "2030-01-15", "from": "Pat"}])
    due.next_period(thing, "away")
    thing["payments"] = [{"amount": "8765", "date": "2030-02-01", "from": "Pat"}]
    text = export(thing)[0]
    assert not re.search("9876|8765|7654", text)


def test_linked_item_hides_payment_figures_even_offline():
    thing = item(step(text="collect 8765"), name="Acme refund 9876", link="acme-refund", account="Expenses:Dining",
                 amount="9999", source="Acme 8765")
    text = export(thing)[0]
    assert not re.search("9876|8765", text)


def test_calendar_does_not_replace_the_ledger(run, tmp_path):  # noqa: F811
    run("add", "Dinner", "expect-by", "2030-03-01", "collect", "--owner", "Sam")
    ledger = tmp_path / "acme.ics"
    ledger.write_text("2030-01-01 open Assets:Checking USD\n")
    before = ledger.read_bytes()
    run("ledger", "acme.ics")
    assert run("calendar", "acme.ics")[0] == 1
    assert ledger.read_bytes() == before


def test_item_name_cannot_put_an_amount_into_the_event_id(run, tmp_path):  # noqa: F811
    run("add", "Acme dinner 9876", "expect-by", "2030-03-01", "collect 8765", "--owner", "Sam", "--amount", "9999")
    run("calendar")
    path = tmp_path / "due.ics"
    original = events(path.read_bytes().decode())
    run("share", "acme", "9876", "Pat")
    run("paid", "acme", "8765")
    run("calendar")
    current = events(path.read_bytes().decode())
    for event in current.values():
        for key in ("UID", "SUMMARY", "DESCRIPTION"):
            assert not re.search("9876|8765", event[key])
    assert set(current) == set(original)


def test_old_calendar_id_with_a_private_amount_fails_before_replacing_file(run, tmp_path):  # noqa: F811
    thing = item(step(), name="Acme dinner 9876", id="acme-dinner-9876", amount="9999")
    due.save("due.json", {"version": 1, "items": [thing]})
    assert run("calendar")[0] == 0
    path = tmp_path / "due.ics"
    before = path.read_bytes()
    run("share", "acme", "9876", "Pat")
    code, _, err = run("calendar")
    assert code == 1 and "calendar ID" in err and "9876" not in err
    assert path.read_bytes() == before
