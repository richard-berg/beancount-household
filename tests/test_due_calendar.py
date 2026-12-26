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
    ("pay 75 USD", "pay [amount]"),
    ("pay USD 75", "pay [amount]"),
    ("pay USD 1,200.50, then wait", "pay [amount], then wait"),
    ("USD 2030-03-15, card #1111", "USD 2030-03-15, card #1111"),
    ("USD 2030/03/15", "USD 2030/03/15"),
    ("USD 2030.03.15", "USD 2030.03.15"),
    ("USD 03/15/2030", "USD 03/15/2030"),
    ("USD 15/Mar/2030", "USD 15/Mar/2030"),
    ("USD 15 March 2030", "USD 15 March 2030"),
    ("USD 2030-03", "USD 2030-03"),
    ("USD 75/ USD 25", "[amount]/ [amount]"),
    ("USD 75 / USD 25", "[amount] / [amount]"),
    ("USD 75-USD 100", "[amount]-[amount]"),
    ("USD 75/month", "[amount]/month"),
    ("USD75 or USD 5k", "[amount] or [amount]"),
    ("USD 75 may expire", "[amount] may expire"),
    ("AUSD 7", "AUSD 7"),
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


@pytest.mark.parametrize("credit, spending, expected", [
    ("USD 75", "USD 1,200.50", "[amount]"),
    ("USD 75/month", "USD 1,200.50/month", "[amount]/month"),
    ("USD 2030.03/month", "USD 1200.50/month", "[amount]/month"),
])
def test_currency_first_usd_is_hidden_except_in_the_source(credit, spending, expected):
    source = f"Acme terms: {credit} after spending {spending}"
    thing = item(step(text=f"spend {spending}"),
                 step(2, "2030-03-15", after=1, text=f"check {credit} credit for {spending} spent on card #1111"),
                 name=f"Acme {credit} credit", source=source)
    event = events(export(thing)[0])["thing-1"]
    assert event["SUMMARY"] == f"Acme {expected} credit: do by, spend {expected}"
    assert event["DESCRIPTION"].splitlines()[1:] == [
        f"Then: check {expected} credit for {expected} spent on card #1111, do by 2030-03-15",
        f"Source: {source}",
    ]


@pytest.mark.parametrize("annual", ["USD 1,200.50", "USD 1200.50"])
def test_slash_separated_usd_amounts_are_both_hidden(annual):
    fees = f"Acme annual/monthly fees {annual}/USD 75"
    hidden = "Acme annual/monthly fees [amount]/[amount]"
    thing = item(step(text="review fees"), step(2, "2030-03-15", after=1, text=fees), name=fees, source=fees)
    event = events(export(thing)[0])["thing-1"]
    assert event["SUMMARY"] == f"{hidden}: do by, review fees"
    assert event["DESCRIPTION"].splitlines()[1:] == [
        f"Then: {hidden}, do by 2030-03-15",
        f"Source: {fees}",
    ]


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


def test_calendar_default_cannot_overwrite_the_list(run, tmp_path):  # noqa: F811
    path = tmp_path / "Acme.ics"
    due.save(path, {"version": 1, "items": [item(step())]})
    before = path.read_bytes()

    code, _, err = run("--file", "Acme.ics", "calendar")
    assert path.read_bytes() == before
    assert code == 1 and "overwrite the due list" in err

    assert run("--file", "Acme.ics", "calendar", "events.ics")[0] == 0
    assert (tmp_path / "events.ics").read_bytes().endswith(b"END:VCALENDAR\r\n")
    assert path.read_bytes() == before


def link(path, target):
    try:
        path.symlink_to(target)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        pytest.skip("Windows only lets administrators and developers make symlinks")


def test_calendar_symlink_cannot_overwrite_the_list(run, tmp_path):  # noqa: F811
    path = tmp_path / "due.json"
    due.save(path, {"version": 1, "items": [item(step())]})
    before = path.read_bytes()
    link(tmp_path / "Acme.ics", path)

    code, _, err = run("calendar", "Acme.ics")
    assert path.read_bytes() == before
    assert code == 1 and "overwrite the due list" in err


def test_calendar_rejects_symlink_created_during_export(run, tmp_path, monkeypatch):  # noqa: F811
    path = tmp_path / "due.json"
    due.save(path, {"version": 1, "items": [item(step())]})
    before = path.read_bytes()
    real_export = due_calendar.export

    def export_then_link(data, now):
        result = real_export(data, now)
        link(tmp_path / "Acme.ics", path)
        return result

    monkeypatch.setattr(due_calendar, "export", export_then_link)
    code, _, err = run("calendar", "Acme.ics")
    assert path.read_bytes() == before
    assert code == 1 and "overwrite the due list" in err
