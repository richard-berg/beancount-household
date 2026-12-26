"""All data here is made up."""

from pathlib import Path

import pytest
from test_acemoney import XML
from test_paystubs import DATES, EARNINGS, MISPLACED_TITLE, MISSING_WORKDAY_ROWS, ZERO_CURRENT, WorkdayPage, gusto_page, mock_pdfs, payslip

from beancount_household import cli

MAIN = 'include "accounts.beancount"\ninclude "commodities.beancount"\ninclude "history/*.beancount"\n'


def test_convert_and_verify(tmp_path, capsys):
    xml, out = tmp_path / "a.xml", tmp_path / "ledger"
    xml.write_text(XML, encoding="cp1252")
    out.mkdir()
    with pytest.raises(SystemExit):  # no main.beancount yet
        cli.main(["convert-acemoney", str(xml), str(out)])
    main = out / "main.beancount"
    main.write_text(MAIN)
    assert cli.main(["convert-acemoney", str(xml), str(out)]) == 0
    assert "0 problems" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # refuses to overwrite
        cli.main(["convert-acemoney", str(xml), str(out)])
    assert "history" in capsys.readouterr().err
    assert cli.main(["convert-acemoney", str(xml), str(out), "--force"]) == 0
    year = out / "history" / "2030.beancount"
    year.write_text(year.read_text().replace("20.50", "20.51"))
    assert cli.main(["verify-acemoney", str(xml), str(main)]) == 1


@pytest.mark.parametrize("filename,expected", [
    ("accounts.beancount", b"open Assets:Bank:Bank"),
    ("commodities.beancount", b"commodity ACM"),
    ("acemoney-rules.tsv", b"SHOP\tShop\tFood"),
])
@pytest.mark.parametrize("has_history", [False, True], ids=["absent-history", "empty-history"])
def test_convert_protects_existing_output(tmp_path, capsys, filename, expected, has_history):
    xml, out = tmp_path / "a.xml", tmp_path / "ledger"
    xml.write_text(XML, encoding="cp1252")
    out.mkdir()
    (out / "main.beancount").write_text(MAIN)
    if has_history:
        (out / "history").mkdir()
    target = out / filename
    target.write_bytes(b"; Acme manual edits\r\n")
    args = ["convert-acemoney", str(xml), str(out), "--db", str(tmp_path / "export.db")]

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}

    before = snapshot()
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert filename in err and "--force" in err
    assert snapshot() == before

    assert cli.main([*args, "--force"]) == 0
    assert expected in target.read_bytes()


@pytest.mark.parametrize("bad_options, problem", [
    ({"stop": 4}, "incomplete Workday export"),
    ({"repeat_section": "Employer Paid Benefits"}, "duplicate Workday section Employer Paid Benefits"),
    ({"omit_rows": ("Old Plan",), "repeat_section": "Employer Paid Benefits"}, "duplicate Workday section Employer Paid Benefits"),
    (MISPLACED_TITLE, "no column headings under Workday section Taxable Wages"),
    *MISSING_WORKDAY_ROWS,
])
def test_paystub_reports_bad_files_and_keeps_going(tmp_path, capsys, bad_options, problem):
    config = tmp_path / "paystubs.toml"
    config.write_text("""
[banks]
"1111" = "Assets:Bank:Main"
"2222" = "Assets:Bank:Side"
[[employer]]
match = "Acme"
payee = "Acme"
gross = "Income:Wages"
employer_match = "Income:Match"
noncash_earnings = ["Imputed Income"]
ignored_benefits = ["Employer Dental"]
[employer.lines]
"Federal" = "Expenses:Tax"
"401k" = "Assets:K401"
"401k Match" = "Assets:K401"
""")
    bad, good = payslip(tmp_path / "bad.xlsx", **bad_options), payslip(tmp_path / "good.xlsx")
    assert cli.main(["paystub", "--config", str(config), str(bad), str(good)]) == 1
    got = capsys.readouterr()
    assert '2030-01-15 * "Acme"' in got.out and problem in got.err
    assert f"PROBLEM {bad}" in got.err
    assert got.out.count("Paycheck") == 1
    assert 'paystub: "good.xlsx p1"' in got.out
    assert "bad.xlsx" not in got.out
    assert "Assets:K401  30.00 USD" in got.out
    assert "Income:Match  -30.00 USD" in got.out


@pytest.mark.parametrize("value", ["nan", "inf", "true", "-1", "1.5", '"1"'])
def test_check_rejects_invalid_limit(tmp_path, capsys, value):
    ledger, limits = tmp_path / "main.beancount", tmp_path / "checks.toml"
    ledger.write_text("2030-01-01 open Assets:Bank\n")
    limits.write_text(f"accounts_without_owner = {value}")
    assert cli.main(["check", str(ledger), "--limits", str(limits)]) == 1
    got = capsys.readouterr()
    assert got.err == f"PROBLEM {limits}: accounts_without_owner must be a nonnegative integer\n"
    assert "note:" not in got.out


def workday_401k_page(deductions):
    return WorkdayPage(DATES, f"Current 1,000.00 {deductions} 900.00",
                       "Earnings", "Description Amount YTD", "Current 1,000.00 1,000.00",
                       "Pre Tax Deductions", "Description Amount YTD", "401k 100.00 100.00",
                       "Payment Information", "****1111 900.00 USD")


@pytest.mark.parametrize("bad_page, problem", [
    (WorkdayPage(ZERO_CURRENT), "date row"),
    (WorkdayPage(DATES), "Current"),
    (WorkdayPage(DATES, *EARNINGS, "Absences 1.00 1.00 10.00 10.00 10.00", ZERO_CURRENT), "Current"),
    (WorkdayPage(DATES, "Current 0.00 . 0.00 0.00 0.00"), "Current"),
    (WorkdayPage(DATES, "Current . 0.00 0.00 0.00 0.00"), "Current"),
    (WorkdayPage(DATES, "Current 0.00 100.00 0.00 0.00 0.00"), "net"),
    (workday_401k_page("0.00 100.00 0.00"), "Employee Taxes"),
], ids=["undated", "missing", "only-in-earnings", "malformed-deduction", "malformed-gross", "unbalanced", "misclassified"])
def test_paystub_rejects_incomplete_workday_pdf_and_prints_only_valid_file(monkeypatch, capsys, bad_page, problem):
    config = Path(__file__).parent.parent / "examples" / "paystubs.toml"
    mock_pdfs(monkeypatch, {
        "bad.pdf": [bad_page],
        "good.pdf": [workday_401k_page("100.00 0.00 0.00")],
    })
    status = cli.main(["paystub", "--config", str(config), "bad.pdf", "good.pdf"])
    got = capsys.readouterr()
    assert status == 1
    assert "PROBLEM bad.pdf" in got.err and problem in got.err
    assert got.out.count("Paycheck") == 1
    assert 'paystub: "good.pdf p1"' in got.out
    assert "bad.pdf" not in got.out
    assert "Income:Wages:Gross-Pay  -1000.00 USD" in got.out
    assert "Assets:Investments:401k  100.00 USD" in got.out
    assert "Assets:Bank:Checking  900.00 USD" in got.out


def test_paystub_rejects_combined_gusto_pdf_and_prints_only_valid_file(monkeypatch, capsys):
    config = Path(__file__).parent.parent / "examples" / "paystubs.toml"
    mock_pdfs(monkeypatch, {
        "combined.pdf": [gusto_page("Jan 15, 2030", 1), gusto_page("Jan 31, 2030", 2)],
        "single.pdf": [gusto_page("Feb 15, 2030", 3)],
    })
    status = cli.main(["paystub", "--config", str(config), "combined.pdf", "single.pdf"])
    got = capsys.readouterr()
    assert status == 1
    assert "PROBLEM combined.pdf" in got.err and "separate single-page PDF" in got.err
    assert got.out.count("Paycheck") == 1
    assert "combined.pdf" not in got.out and "2030-01" not in got.out
    assert '2030-02-15 * "Acme" "Paycheck 2030-02-15"' in got.out
    assert 'paystub: "single.pdf p1"' in got.out
    assert "Assets:Bank:Checking  700.00 USD" in got.out
    assert "Income:Wages:Gross-Pay  -1000.00 USD" in got.out
    assert "Expenses:Taxes:Federal  200.00 USD" in got.out
    assert "Assets:Investments:401k  100.00 USD" in got.out


def test_paystub_prints_only_gusto_paychecks_with_matching_totals(monkeypatch, capsys):
    config = Path(__file__).parent.parent / "examples" / "paystubs.toml"
    mock_pdfs(monkeypatch, {
        "taxes.pdf": [gusto_page("Jan 15, 2030", 1, tax_total=199)],
        "deductions.pdf": [gusto_page("Jan 31, 2030", 2, deduction_total=99)],
        "valid.pdf": [gusto_page("Feb 15, 2030", 3, tax_total=200, deduction_total=100)],
    })
    status = cli.main(["paystub", "--config", str(config), "taxes.pdf", "deductions.pdf", "valid.pdf"])
    got = capsys.readouterr()
    assert status == 1
    assert "PROBLEM taxes.pdf p1: Employee Taxes" in got.err
    assert "PROBLEM deductions.pdf p1: Pre Tax Deductions" in got.err
    assert got.out.count("Paycheck") == 1
    assert 'paystub: "valid.pdf p1"' in got.out
    assert "taxes.pdf" not in got.out and "deductions.pdf" not in got.out
