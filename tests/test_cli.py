"""All data here is made up."""

import pytest
from test_acemoney import XML
from test_paystubs import payslip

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


@pytest.mark.parametrize("value", ["nan", "inf", "true", "-1", "1.5", '"1"'])
def test_check_rejects_invalid_limit(tmp_path, capsys, value):
    ledger, limits = tmp_path / "main.beancount", tmp_path / "checks.toml"
    ledger.write_text("2030-01-01 open Assets:Bank\n")
    limits.write_text(f"accounts_without_owner = {value}")
    assert cli.main(["check", str(ledger), "--limits", str(limits)]) == 1
    got = capsys.readouterr()
    assert got.err == f"PROBLEM {limits}: accounts_without_owner must be a nonnegative integer\n"
    assert "note:" not in got.out
