"""All data here is made up."""

from pathlib import Path

import pytest
from test_acemoney import XML
from test_paystubs import DATES, ZERO_CURRENT, WorkdayPage, payslip, workday_pdfs

from beancount_household import cli


def test_convert_and_verify(tmp_path, capsys):
    xml, out = tmp_path / "a.xml", tmp_path / "ledger"
    xml.write_text(XML, encoding="cp1252")
    out.mkdir()
    with pytest.raises(SystemExit):  # no main.beancount yet
        cli.main(["convert-acemoney", str(xml), str(out)])
    main = out / "main.beancount"
    main.write_text('include "accounts.beancount"\ninclude "commodities.beancount"\ninclude "history/*.beancount"\n')
    assert cli.main(["convert-acemoney", str(xml), str(out)]) == 0
    assert "0 problems" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # refuses to overwrite
        cli.main(["convert-acemoney", str(xml), str(out)])
    assert cli.main(["convert-acemoney", str(xml), str(out), "--force"]) == 0
    year = out / "history" / "2030.beancount"
    year.write_text(year.read_text().replace("20.50", "20.51"))
    assert cli.main(["verify-acemoney", str(xml), str(main)]) == 1


def test_paystub_reports_bad_files_and_keeps_going(tmp_path, capsys):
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
    bad, good = payslip(tmp_path / "bad.xlsx", stop=4), payslip(tmp_path / "good.xlsx")
    assert cli.main(["paystub", "--config", str(config), str(bad), str(good)]) == 1
    got = capsys.readouterr()
    assert '2030-01-15 * "Acme"' in got.out and "incomplete Workday export" in got.err


@pytest.mark.parametrize("bad_page, problem", [
    (WorkdayPage(ZERO_CURRENT), "date row"),
    (WorkdayPage(DATES), "Current"),
    (WorkdayPage(DATES, "Current 0.00 . 0.00 0.00 0.00"), "Current"),
    (WorkdayPage(DATES, "Current . 0.00 0.00 0.00 0.00"), "Current"),
    (WorkdayPage(DATES, "Current 0.00 100.00 0.00 0.00 0.00"), "net"),
], ids=["undated", "missing", "malformed-deduction", "malformed-gross", "unbalanced"])
def test_paystub_rejects_incomplete_workday_pdf_and_prints_only_valid_file(monkeypatch, capsys, bad_page, problem):
    config = Path(__file__).parent.parent / "examples" / "paystubs.toml"
    workday_pdfs(monkeypatch, {
        "bad.pdf": [bad_page],
        "good.pdf": [WorkdayPage(DATES, "Current 1,000.00 100.00 0.00 0.00 900.00",
                                 "Earnings", "Description Amount YTD", "Current 1,000.00 1,000.00",
                                 "Pre Tax Deductions", "Description Amount YTD", "401k 100.00 100.00",
                                 "Payment Information", "****1111 900.00 USD")],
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
