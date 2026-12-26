"""Purchases and yearly reports for made-up businesses."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path
from threading import Event

import pytest
from beancount import loader
from beancount.core import data

from beancount_household import cli, household, labels

EXAMPLES = Path(__file__).parents[1] / "examples"
MAIN = "main.beancount"
HAND = "by-hand.beancount"
INCLUDE = 'include "by-hand.beancount"\n'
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
ADD = [
    "business", "add", "2030-05-20", "25", "Acme Parking", "--from", "Liabilities:Cards:Example5",
    "--category", "Expenses:Parking", "--business", "music", "--purpose", "Parking for a rehearsal", "--today", "2030-05-20",
]
REPORT = ["business", "report", "2030"]
EXTRA = b'2030-05-21 * "Acme Music" "Concert"\n  Assets:Checking  -4 USD\n  Expenses:Music   4 USD\n'
BALANCE = "2030-06-01 balance Expenses:Parking  0 USD\n"


def snapshot(folder):
    return {path: path.read_bytes() if path.is_file() else None for path in folder.rglob("*")}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "household.toml").write_text(SETTINGS)
    path = tmp_path / MAIN
    path.write_text(INCLUDE + ACCOUNTS)
    return path


def purchases(ledger):
    entries, errors, _ = loader.load_file(ledger)
    assert not errors
    return [t for t in entries if isinstance(t, data.Transaction)]


def test_worked_example(ledger, capsys):
    ledger.write_bytes((EXAMPLES / MAIN).read_bytes())
    Path("household.toml").write_bytes((EXAMPLES / "household.toml").read_bytes())
    assert not Path(HAND).exists()
    assert cli.main(ADD) == 0
    assert HAND in capsys.readouterr().out
    assert Path(HAND).read_text() == (EXAMPLES / HAND).read_text()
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


def append_on_sync(monkeypatch, hand, number, extra=EXTRA):
    sync = os.fsync
    calls = 0

    def append_during_sync(fd):
        nonlocal calls
        sync(fd)
        calls += 1
        if calls == number:
            with hand.open("ab") as editor:
                editor.write(extra)

    monkeypatch.setattr(os, "fsync", append_during_sync)


def assert_appended_purchase(ledger, prefix):
    assert Path(HAND).read_bytes().startswith(prefix)
    purchase, editor = purchases(ledger)
    assert [purchase.payee, editor.payee] == ["Acme Parking", "Acme Music"]

    def without_locations(entry):
        def metadata(item):
            return {k: v for k, v in item.meta.items() if not household.reserved(k)}

        return entry._replace(meta=metadata(entry), postings=[p._replace(meta=metadata(p)) for p in entry.postings])

    entries, errors, _ = loader.load_string(ACCOUNTS + (EXAMPLES / HAND).read_text())
    assert not errors
    expected, = (t for t in entries if isinstance(t, data.Transaction))
    assert without_locations(purchase) == without_locations(expected)


@pytest.mark.parametrize("exists", [False, True])
def test_editor_appends_during_save_fsync(ledger, exists, monkeypatch, capsys):
    original = b"; Acme\r\n" if exists else b""
    hand = Path(HAND)
    if exists:
        hand.write_bytes(original)
    append_on_sync(monkeypatch, hand, 1)
    assert cli.main(ADD) == 0
    result = capsys.readouterr()
    assert not result.err and HAND in result.out
    assert_appended_purchase(ledger, original + EXTRA)
    assert set(ledger.parent.iterdir()) == {ledger, ledger.with_name(HAND), ledger.with_name("household.toml")}


def test_editor_appends_during_rollback_fsync(ledger, monkeypatch, capsys):
    ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    original = b"; Acme\r\n"
    hand = Path(HAND)
    hand.write_bytes(original)
    append_on_sync(monkeypatch, hand, 2)
    assert cli.main(ADD) == 1
    result = capsys.readouterr()
    assert hand.read_bytes() == original + EXTRA
    assert "balance" in result.err.lower() and not result.out
    assert [t.payee for t in purchases(ledger)] == ["Acme Music"]
    assert set(ledger.parent.iterdir()) == {ledger, ledger.with_name(HAND), ledger.with_name("household.toml")}


def edit_at_operation(monkeypatch, hand, edit, *, before=False):
    """Interleave a real edit with creation, replacement or rollback removal."""
    def intercept(operation):
        def call(*args, **kwargs):
            if Path(args[-1]) != hand:
                return operation(*args, **kwargs)
            if before:
                edit(hand)
            result = operation(*args, **kwargs)
            if not before:
                edit(hand)
            return result

        return call

    for name in ("replace", "link", "unlink"):
        monkeypatch.setattr(os, name, intercept(getattr(os, name)))


@pytest.mark.parametrize("exists", [False, True])
@pytest.mark.parametrize("rollback", [False, True])
def test_editor_appends_at_file_operation(ledger, exists, rollback, monkeypatch, capsys):
    hand = ledger.with_name(HAND)
    original = b"; Acme original\r\n" if exists else b""
    if exists:
        hand.write_bytes(original)
    if rollback:
        ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    extra = EXTRA.replace(b"\n", b"\r\n") + b"; Acme note"
    calls = 0

    def append_first(path):
        nonlocal calls
        calls += 1
        if calls == (2 if rollback else 1):
            with path.open("ab") as editor:
                editor.write(extra)

    edit_at_operation(monkeypatch, hand, append_first, before=True)
    status = cli.main(ADD)
    result = capsys.readouterr()
    assert calls >= (2 if rollback else 1)
    if rollback:
        assert status == 1 and "balance" in result.err.lower() and not result.out
        assert hand.read_bytes() == original + extra
        assert [t.payee for t in purchases(ledger)] == ["Acme Music"]
    else:
        assert status == 0 and not result.err and HAND in result.out
        assert_appended_purchase(ledger, original + extra)
    assert set(ledger.parent.iterdir()) == {ledger, hand, ledger.with_name("household.toml")}


@pytest.mark.parametrize("write_to_old_file", [False, True])
def test_another_edit_during_recovery_keeps_both_versions(ledger, monkeypatch, capsys, write_to_old_file):
    hand = ledger.with_name(HAND)
    original = b"; Acme original\r\n"
    hand.write_bytes(original)
    replace = os.replace
    revision = b"; Acme revision\r\n"

    # Keep access to the old file even on systems that cannot replace an open file.
    writer = ledger.with_name("editor")
    writer.hardlink_to(hand)

    def edit_both_versions(source, destination):
        first = hand.samefile(writer)
        with writer.open("ab") as editor:
            editor.write(EXTRA if first else revision)
        replace(source, destination)
        if first and not write_to_old_file:
            hand.write_bytes(revision)

    monkeypatch.setattr(os, "replace", edit_both_versions)
    assert cli.main(ADD) == 1
    result = capsys.readouterr()
    saved, = ledger.parent.glob("*.recovery")
    assert "changed" in result.err and str(saved) in result.err and not result.out
    assert hand.read_bytes() == (original + EXTRA if write_to_old_file else revision)
    assert saved.read_bytes() == original + EXTRA + (revision if write_to_old_file else b"")
    assert set(ledger.parent.iterdir()) == {ledger, hand, saved, writer, ledger.with_name("household.toml")}


def test_invalid_intervening_append_is_left_untouched(ledger, monkeypatch, capsys):
    original = b"; Acme\r\n"
    hand = Path(HAND)
    hand.write_bytes(original)
    unbalanced = EXTRA.replace(b"4 USD\n", b"5 USD\n", 1)
    append_on_sync(monkeypatch, hand, 1, unbalanced)
    assert cli.main(ADD) == 1
    output = capsys.readouterr()
    assert "balance" in output.err.lower() and not output.out
    assert hand.read_bytes() == original + unbalanced
    assert set(ledger.parent.iterdir()) == {ledger, ledger.with_name(HAND), ledger.with_name("household.toml")}


def test_comment_between_booking_and_label_checks(ledger, monkeypatch, capsys):
    ledger.write_bytes((EXAMPLES / MAIN).read_bytes())
    hand = Path(HAND)
    original = (EXAMPLES / HAND).read_bytes()
    hand.write_bytes(original)
    check = labels.checked_scopes

    def edit_then_check(*args, **kwargs):
        hand.write_bytes(b"; Acme note\n" + original)
        return check(*args, **kwargs)

    monkeypatch.setattr(labels, "checked_scopes", edit_then_check)
    status = cli.main(REPORT)
    output = capsys.readouterr()
    assert hand.read_bytes() == b"; Acme note\n" + original
    if status == 0:
        summary = " ".join(output.out.split())
        assert "Expenses $135" in summary and "Profit $165" in summary and "Acme Parking" in summary
        assert not output.err
    else:
        assert status == 1 and "changed" in output.err and not output.out


def test_atomic_write_failure(ledger, monkeypatch, capsys):
    def fail(source, destination):
        assert Path(source).resolve().parent == ledger.parent
        assert Path(destination).resolve() == ledger.with_name(HAND)
        raise OSError("cannot replace file")

    Path(HAND).write_text("; old file")
    before = snapshot(ledger.parent)
    monkeypatch.setattr(os, "replace", fail)
    assert cli.main(ADD) == 1
    assert "cannot replace file" in capsys.readouterr().err
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("exists", [False, True])
def test_overlapping_additions_preserve_every_success(ledger, monkeypatch, exists, fails):
    if exists:
        Path(HAND).write_bytes(b"; Acme\r\n")
    if fails:
        ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    second = ADD.copy()
    second[4] = "Acme Scores"
    second[second.index("--category") + 1] = "Expenses:Music"
    first_ready, second_started, second_done = Event(), Event(), Event()
    sync = os.fsync

    def pause_before_first_replace(fd):
        if not first_ready.is_set():
            first_ready.set()
            assert second_started.wait(5)
            # Without serialization the second writer can finish after the
            # first read but before replacement (and possible rollback).
            second_done.wait(0.5)
        sync(fd)

    def add_second():
        second_started.set()
        try:
            return cli.main(second)
        finally:
            second_done.set()

    monkeypatch.setattr(os, "fsync", pause_before_first_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cli.main, ADD)
        assert first_ready.wait(5)
        other = pool.submit(add_second)
        assert first.result(timeout=10) == int(fails)
        assert other.result(timeout=10) == 0
    payees = [t.payee for t in purchases(ledger)]
    assert sorted(payees) == (["Acme Scores"] if fails else ["Acme Parking", "Acme Scores"])
    if exists:
        assert Path(HAND).read_bytes().startswith(b"; Acme\r\n")


@pytest.mark.parametrize("original", [None, b"; Acme comment without a newline", b"; Acme\r\n", b""])
def test_rollback_preserves_an_intervening_append(ledger, monkeypatch, capsys, original):
    ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    if original is not None:
        Path(HAND).write_bytes(original)

    def append_during_validation(path):
        if b"Acme Parking" in path.read_bytes():
            with path.open("ab") as file:
                file.write(EXTRA)

    edit_at_operation(monkeypatch, ledger.with_name(HAND), append_during_validation)
    assert cli.main(ADD) == 1
    assert "balance" in capsys.readouterr().err.lower()
    expected = original + b"\n" if original and not original.endswith(b"\n") else original or b""
    assert Path(HAND).read_bytes() == expected + EXTRA
    assert [t.payee for t in purchases(ledger)] == ["Acme Music"]


@pytest.mark.parametrize("exists", [False, True])
@pytest.mark.parametrize("rollback", [False, True])
def test_add_never_reports_success_after_an_editor_replaces_the_purchase(ledger, monkeypatch, capsys, rollback, exists):
    if exists:
        Path(HAND).write_bytes(EXTRA)
    if rollback:
        ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    other = "; Acme revision from another editor\n"
    edit_at_operation(monkeypatch, ledger.with_name(HAND), lambda path: path.write_text(other))
    assert cli.main(ADD) == 1
    output = capsys.readouterr()
    assert not output.out and "changed" in output.err
    assert Path(HAND).read_text() == other


def test_input_and_exact_bytes(ledger, monkeypatch, capsys):
    old = (
        b'; Acme comments\r\n2030-01-02 * "Acme"\r\n'
        b"  Assets:Checking  -3 USD\r\n  Expenses:Music  3 USD\r\n; no final newline"
    )
    Path(HAND).write_bytes(old)
    payee = 'Acme "Café" \\Music\\'
    purpose = r'  Buy "scores" for Acme\new \"concert\"  '
    receipt = r'mail: "music" \tickets'
    answers = iter(["2030-05-20", "25.05", payee, "Assets:Checking", "Expenses:Music", "music", purpose, receipt])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert cli.main(["business", "add", "--today", "2030-05-21"]) == 0
    assert not capsys.readouterr().err
    assert Path(HAND).read_bytes().startswith(old + b"\n")
    first, purchase = purchases(ledger)
    assert first.narration == "Acme"
    assert (purchase.date, purchase.flag, purchase.payee, purchase.narration) == (date(2030, 5, 20), "!", payee, purpose)
    paid, expense = purchase.postings
    assert paid.account == "Assets:Checking" and paid.units.number == Decimal("-25.05")
    assert expense.account == "Expenses:Music" and expense.units.number == Decimal("25.05")
    assert paid.units.currency == expense.units.currency == "USD"
    expected = {"purpose": purpose, "receipt": receipt, "business": "music", "added": date(2030, 5, 21)}
    for key, value in expected.items():
        assert key not in purchase.meta and key not in paid.meta
        assert expense.meta[key] == value


def test_cancel_questions(ledger, monkeypatch, capsys):
    def interrupt(prompt):
        raise EOFError

    before = snapshot(ledger.parent)
    monkeypatch.setattr("builtins.input", interrupt)
    assert cli.main(["business", "add"]) == 1
    assert "stopped" in capsys.readouterr().err
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize(("field", "value", "message"), [
    ("--purpose", None, "purpose"),
    ("--purpose", "   ", "purpose"),
    ("--purpose", "Music\n  added: 2030-01-01", "line break"),
    ("--business", "none", "no business"),
    ("--business", "other", "no business"),
    ("--business", None, "business"),
    ("--from", "Expenses:Music", "--from"),
    ("--category", "Assets:Checking", "--category"),
    ("--from", "Assets:NoAccount", "not open"),
    ("--category", "Expenses:NoAccount", "not open"),
    ("--from", "Assets:Closed", "not open"),
    ("--category", "Expenses:Closed", "not open"),
    ("--category", "Expenses:Future", "not open"),
    ("--from", "Liabilities:Future", "not open"),
    ("payee", "Acme\rAcme", "line break"),
    ("payee", "", "payee"),
    ("--receipt", "email\nAcme", "line break"),
    ("date", "2030-05-21", "future"),
    ("date", "2030-02-30", "date"),
    ("amount", "0.00", "amount"),
    ("amount", "-1", "amount"),
    ("amount", "NaN", "amount"),
    ("amount", "Infinity", "amount"),
    ("amount", "25 USD", "amount"),
    ("amount", "1" * 256, "amount"),
])
def test_refusal_leaves_every_file_untouched(ledger, capsys, field, value, message):
    ledger.write_text(INCLUDE + ACCOUNTS + """\
2030-01-01 open Assets:Closed
2030-02-01 close Assets:Closed
2030-01-01 open Expenses:Closed
2030-02-01 close Expenses:Closed
2030-05-21 open Liabilities:Future
2030-05-21 open Expenses:Future
""")
    Path(HAND).write_bytes(b"; keep this\r\n")
    args = ADD.copy()
    if field == "--receipt":
        args.extend([field, value])
    elif value is None:
        i = args.index(field)
        del args[i:i + 2]
    elif field.startswith("--"):
        args[args.index(field) + 1] = value
    else:
        args[["date", "amount", "payee"].index(field) + 2] = value
    before = snapshot(ledger.parent)
    assert cli.main(args) == 1
    out = capsys.readouterr()
    assert message in out.err.lower() and not out.out
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("exists", [True, False])
def test_require_include(ledger, exists, capsys):
    ledger.write_text("; " + INCLUDE + ACCOUNTS)
    if exists:
        Path(HAND).write_text("; existing")
    before = snapshot(ledger.parent)
    assert cli.main(ADD) == 1
    assert INCLUDE.strip() in capsys.readouterr().err
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize(("problem", "message"), [
    ('include "elsewhere/by-hand.beancount"\n', "elsewhere"),
    ('2030-02-01 * "Acme"\n  Expenses:Music  1 USD\n', "balance"),
])
def test_preexisting_ledger_errors(ledger, capsys, exists, problem, message):
    ledger.write_text(INCLUDE + ACCOUNTS + problem)
    if exists:
        Path(HAND).write_text("; keep this")
    before = snapshot(ledger.parent)
    for args in (ADD, REPORT):
        assert cli.main(args) == 1
        out = capsys.readouterr()
        assert message in out.err.lower() and not out.out
        assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("exists", [False, True])
@pytest.mark.parametrize("directory", [".", "parts"])
def test_nested_purchase_include(ledger, directory, exists, capsys):
    sections = Path(directory) / "sections.beancount"
    sections.parent.mkdir(exist_ok=True)
    ledger.write_text(ACCOUNTS + f'include "{sections.as_posix()}"\n')
    sections.write_text(INCLUDE if directory == "." else 'include "../by-hand.beancount"\n')
    if exists:
        Path(HAND).write_bytes(EXTRA)
    assert cli.main(ADD) == 0
    assert not capsys.readouterr().err
    if exists:
        assert_appended_purchase(ledger, EXTRA)
    else:
        assert Path(HAND).read_text() == (EXAMPLES / HAND).read_text()


@pytest.mark.parametrize("include", ["", INCLUDE])
def test_other_missing_nested_file_is_fatal(ledger, include, capsys):
    ledger.write_text(ACCOUNTS + 'include "sections.beancount"\n')
    Path("sections.beancount").write_text(include + 'include "missing.beancount"\n')
    before = snapshot(ledger.parent)
    assert cli.main(ADD) == 1
    output = capsys.readouterr()
    assert "missing.beancount" in output.err and not output.out
    assert snapshot(ledger.parent) == before


@pytest.mark.parametrize("command", [ADD, REPORT])
def test_ordinary_loader_error_refuses_business_command(ledger, command, capsys):
    Path(HAND).write_bytes(EXTRA)
    ledger.write_text(INCLUDE + ACCOUNTS + """\
2030-02-01 * "Acme"
  business: "music"
  Assets:Checking -1 USD
  Expenses:Music (10000000000000000000000000000 + 1 - 10000000000000000000000000000) USD
""")
    with localcontext(prec=28):
        error, = loader.load_file(ledger)[1]
        assert "does not balance" in error.message
        before = snapshot(ledger.parent)
        assert cli.main(command) == 1
    result = capsys.readouterr()
    assert error.message in result.err and not result.out
    assert snapshot(ledger.parent) == before


def test_ordinary_loader_error_after_add_rolls_back(ledger, capsys):
    Path(HAND).write_bytes(EXTRA)
    args = ADD.copy()
    args[3] = "10000000000000000000000000001"
    before = snapshot(ledger.parent)
    with localcontext(prec=28):
        assert cli.main(args) == 1
    result = capsys.readouterr()
    assert "does not balance" in result.err and not result.out
    assert snapshot(ledger.parent) == before


def test_report_preserves_exact_postings_and_sums(ledger, capsys):
    ledger.write_text(ACCOUNTS + """\
2030-02-01 * "Acme Choir"
  business: "music"
  Assets:Checking    10000000000000000000000000000 USD
  Income:Performing -10000000000000000000000000000 USD
2030-03-01 * "Acme Choir"
  business: "music"
  Assets:Checking     0.12345678901234567890123456789 USD
  Income:Performing  -0.12345678901234567890123456789 USD
""")
    with localcontext(prec=28):
        assert cli.main(REPORT) == 0
    result = capsys.readouterr()
    assert "Profit $10,000,000,000,000,000,000,000,000,000.12345678901234567890123456789" in " ".join(result.out.split())
    assert not result.err


@pytest.mark.parametrize("exists", [True, False])
def test_rollback_after_new_balance_error(ledger, exists, capsys):
    ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    if exists:
        Path(HAND).write_bytes(b"; Acme\r\n; untouched")
    before = snapshot(ledger.parent)
    assert cli.main(ADD) == 1
    out = capsys.readouterr()
    assert "balance" in out.err.lower() and "Expenses:Parking" in out.err and not out.out
    assert snapshot(ledger.parent) == before


def test_ledger_and_settings_options(ledger, tmp_path, capsys, monkeypatch):
    other = tmp_path / "other.toml"
    other.write_text(SETTINGS)
    Path("household.toml").write_text("invalid")
    books = tmp_path / "other"
    books.mkdir()
    main = books / "books.beancount"
    main.write_text(ACCOUNTS + 'include "./by-hand.beancount"\n')
    main.with_name("household.toml").write_text("invalid")
    monkeypatch.setenv("ACME_BOOKS", str(books))
    args = ["--ledger", "$ACME_BOOKS/books.beancount", "--settings", str(other)]
    assert cli.main([*ADD, *args, "--receipt", "email"]) == 0
    assert not Path(HAND).exists() and main.with_name(HAND).is_file()
    capsys.readouterr()
    assert cli.main(["business", *args, "report", "2030"]) == 0
    got = capsys.readouterr()
    assert "Music (Sam)" in got.out and "$25" in got.out and "no receipt" not in got.out
    assert not got.err
    before = snapshot(tmp_path)
    for command in (ADD, REPORT):
        assert cli.main([*command, "--ledger", str(main)]) == 1
        out = capsys.readouterr()
        assert "household.toml" in out.err and not out.out
        assert snapshot(tmp_path) == before


def test_wrong_include_also_shows_required_line(ledger, capsys):
    ledger.write_text('include "other/by-hand.beancount"\n' + ACCOUNTS)
    before = snapshot(ledger.parent)
    assert cli.main(ADD) == 1
    output = capsys.readouterr()
    assert INCLUDE.strip() in output.err and "other/by-hand.beancount" in output.err
    assert snapshot(ledger.parent) == before


def test_report_requires_clean_ledger_and_never_creates_missing_file(ledger, capsys):
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 1
    out = capsys.readouterr()
    assert not out.out and HAND in out.err
    assert snapshot(ledger.parent) == before


def test_report_does_not_touch_a_loader_cache(ledger, capsys):
    ledger.write_text(ACCOUNTS)
    Path(".main.beancount.picklecache").write_bytes(b"Acme cache placeholder")
    before = snapshot(ledger.parent)
    assert cli.main(REPORT) == 0
    assert not capsys.readouterr().err
    assert snapshot(ledger.parent) == before


def test_date_of_open_and_later_close(ledger, capsys):
    ledger.write_text(INCLUDE + """\
2030-05-20 open Liabilities:Cards:Example5 USD
2030-05-20 open Expenses:Parking USD
2030-06-01 close Liabilities:Cards:Example5
2030-06-01 close Expenses:Parking
""")
    assert cli.main(ADD) == 0
    assert not capsys.readouterr().err
    assert Path(HAND).read_text() == (EXAMPLES / HAND).read_text()


@pytest.mark.parametrize("account", ["Assets:Checking", "Expenses:Music"])
def test_generated_padding_has_no_business_labels(ledger, capsys, account):
    ledger.write_text(ACCOUNTS + f"""\
2030-01-01 open Equity:Opening
2030-01-01 pad {account} Equity:Opening
  business: "music"
2030-01-02 balance {account}  2 USD
  business: "music"
""")
    generated, = purchases(ledger)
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


def test_source_change_cannot_make_a_bad_added_date_look_valid(ledger, monkeypatch, capsys):
    hand = Path(HAND)
    valid = (EXAMPLES / HAND).read_bytes()
    hand.write_bytes(valid.replace(b"added: 2030-05-20", b'added: "2030-05-20"'))
    check = labels.checked_scopes

    def correct_date(*args, **kwargs):
        hand.write_bytes(valid)
        return check(*args, **kwargs)

    monkeypatch.setattr(labels, "checked_scopes", correct_date)
    assert cli.main(REPORT) == 1
    output = capsys.readouterr()
    assert "changed" in output.err and not output.out


@pytest.mark.parametrize("rollback", [False, True])
def test_substituted_file_during_fsync_is_never_replaced(ledger, rollback, monkeypatch, capsys):
    if rollback:
        ledger.write_text(INCLUDE + ACCOUNTS + BALANCE)
    hand = Path(HAND)
    hand.write_bytes(b"; Acme original\n")
    sync = os.fsync
    calls = 0

    def substitute_during_sync(fd):
        nonlocal calls
        sync(fd)
        calls += 1
        if calls == (2 if rollback else 1):
            hand.write_bytes(EXTRA)

    monkeypatch.setattr(os, "fsync", substitute_during_sync)
    assert cli.main(ADD) == 1
    output = capsys.readouterr()
    assert "changed" in output.err and not output.out
    if rollback:
        assert "balance" in output.err.lower()
    assert hand.read_bytes() == EXTRA
    assert [t.payee for t in purchases(ledger)] == ["Acme Music"]
    assert set(ledger.parent.iterdir()) == {ledger, ledger.with_name(HAND), ledger.with_name("household.toml")}
