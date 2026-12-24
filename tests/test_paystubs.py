"""All data here is made up."""

from decimal import Decimal as D

import openpyxl
import pytest

from beancount_household.entries import entry, legs
from beancount_household.paystubs import StubError, read

CONFIG = {
    "banks": {"1111": "Assets:Bank:Main", "2222": "Assets:Bank:Side"},
    "employer": [{
        "match": "Acme", "payee": "Acme", "gross": "Income:Wages", "employer_match": "Income:Match",
        "noncash_earnings": ["Imputed Income"], "ignored_benefits": ["Employer Dental"],
        "lines": {"Federal": "Expenses:Tax", "401k": "Assets:K401", "401k Match": "Assets:K401"},
    }],
}


def payslip(path, taxes=(("Federal", 200, 200),), stop=None, net=700):
    rows = [["Payslip: Someone"], ["Company Information"], ["Name", "Address"], ["Acme, LLC", "1 Road"],
            ["Payslip Information"], ["Name", "Check Date"], ["Someone", "01/15/2030"],
            ["Current and YTD Totals"],
            ["Balance Period", "Gross Pay", "Pre Tax Deductions", "Employee Taxes", "Post Tax Deductions", "Net Pay"],
            ["Current", 1000, 100, 200, 0, net], ["YTD", 1000, 100, 200, 0, net],
            ["Earnings"], ["Description", "Hours", "Amount", "YTD"], ["Regular", 80, 1000, 1000], ["Imputed Income", 0, 5, 5],
            ["Employee Taxes"], ["Description", "Amount", "YTD"], *map(list, taxes),
            ["Pre Tax Deductions"], ["Description", "Amount", "YTD"], ["401k", 100, 100],
            ["Post Tax Deductions"], ["Description", "YTD"], ["Old Plan", 50],
            ["Employer Paid Benefits"], ["Description", "Amount", "YTD"], ["Employer Dental", 9, 9], ["401k Match", 30, 30],
            ["Payment Information"], ["Bank", "Account Number", "Amount in Pay Group Currency"],
            ["A", "******1111", 600], ["B", "******2222", 100]]
    wb = openpyxl.Workbook()
    for r in rows[:stop]:
        wb.active.append(r)
    wb.save(path)
    return path


def test_paycheck(tmp_path):
    (stub,) = read(payslip(tmp_path / "a.xlsx"))
    got = [(a, v) for a, v, _ in legs(stub, CONFIG)]
    assert got == [("Assets:Bank:Main", D(600)), ("Assets:Bank:Side", D(100)), ("Income:Wages", D(-1000)),
                   ("Expenses:Tax", D(200)), ("Assets:K401", D(100)), ("Assets:K401", D(30)), ("Income:Match", D(-30))]
    assert entry(stub, CONFIG).startswith('2030-01-15 * "Acme"')


def test_truncated_export(tmp_path):
    with pytest.raises(StubError, match="incomplete Workday export"):
        read(payslip(tmp_path / "a.xlsx", stop=4))


@pytest.mark.parametrize("kw, message", [
    ({"taxes": (("Federal", 199, 199),)}, "Employee Taxes"),
    ({"taxes": (("Federal", 150, 150), ("New Tax", 50, 50))}, "no account configured"),
    ({"net": 701}, "net"),
])
def test_bad_stub_rejected(tmp_path, kw, message):
    (stub,) = read(payslip(tmp_path / "a.xlsx", **kw))
    with pytest.raises(StubError, match=message):
        legs(stub, CONFIG)
