"""All data here is made up."""

from contextlib import nullcontext
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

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


def payslip(path, taxes=(("Federal", 200, 200),), stop=None, net=700, *, repeat_section=None, omit_rows=(),
            after_benefits_headings=None):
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
    if after_benefits_headings is not None:
        rows.insert(rows.index(["Employer Paid Benefits"]) + 2, list(after_benefits_headings))
    if repeat_section is not None:
        # Repeat only the first data row so the second benefits table omits the 401k match.
        start = rows.index([repeat_section])
        rows.extend(rows[start:start + 3])
    wb = openpyxl.Workbook()
    for r in rows[:stop]:
        if r[0] not in omit_rows:
            wb.active.append(r)
    wb.save(path)
    return path


@pytest.mark.parametrize("omit_rows", [(), ("Old Plan",)], ids=["ytd-only", "empty-post-tax"])
def test_paycheck(tmp_path, omit_rows):
    (stub,) = read(payslip(tmp_path / "a.xlsx", omit_rows=omit_rows))
    got = [(a, v) for a, v, _ in legs(stub, CONFIG)]
    assert got == [("Assets:Bank:Main", D(600)), ("Assets:Bank:Side", D(100)), ("Income:Wages", D(-1000)),
                   ("Expenses:Tax", D(200)), ("Assets:K401", D(100)), ("Assets:K401", D(30)), ("Income:Match", D(-30))]
    assert entry(stub, CONFIG).startswith('2030-01-15 * "Acme"')


@pytest.mark.parametrize("section", [
    "Employer Paid Benefits", "Company Information", "Payslip Information", "Current and YTD Totals", "Payment Information",
    "Earnings", "Employee Taxes", "Pre Tax Deductions", "Post Tax Deductions",
])
def test_workday_xlsx_rejects_duplicate_section(tmp_path, section):
    path = payslip(tmp_path / "duplicate.xlsx", repeat_section=section)
    with pytest.raises(StubError, match=rf"duplicate\.xlsx.*duplicate.*{section}"):
        read(path)


def test_workday_xlsx_rejects_duplicate_benefits_after_empty_deductions(tmp_path):
    path = payslip(tmp_path / "empty.xlsx", omit_rows=("Old Plan",), repeat_section="Employer Paid Benefits")
    with pytest.raises(StubError, match=r"empty\.xlsx.*duplicate.*Employer Paid Benefits"):
        read(path)


def test_workday_xlsx_rejects_duplicate_empty_section(tmp_path):
    taxes = (("Employee Taxes",), ("Description", "Amount", "YTD"), ("Federal", 200, 200))
    with pytest.raises(StubError, match=r"empty\.xlsx.*duplicate.*Employee Taxes"):
        read(payslip(tmp_path / "empty.xlsx", taxes=taxes))


def test_workday_xlsx_rejects_repeated_title_before_column_headers(tmp_path):
    taxes = (("Taxable Wages",), ("Taxable Wages",), ("Description", "Amount", "YTD"))
    with pytest.raises(StubError, match=r"titles\.xlsx.*duplicate.*Taxable Wages"):
        read(payslip(tmp_path / "titles.xlsx", taxes=taxes))


# A stray title straight after the benefits headings makes the 401k match look like the next table's headings.
MISPLACED_TITLE = {"omit_rows": ("Employer Dental",), "after_benefits_headings": ("Taxable Wages",)}


@pytest.mark.parametrize("options, section", [
    (MISPLACED_TITLE, "Taxable Wages"),
    ({"taxes": (("Taxable Wages",), ("Something Else",), ("Description", "Amount", "YTD"))}, "Taxable Wages"),
    ({"taxes": (("Taxable Wages",), ("Federal", 200, 200))}, "Taxable Wages"),
])
def test_workday_xlsx_requires_column_headings(tmp_path, options, section):
    with pytest.raises(StubError, match=rf"stray\.xlsx.*no column headings.*{section}"):
        read(payslip(tmp_path / "stray.xlsx", **options))


MISSING_WORKDAY_ROWS = [
    ({"omit_rows": ("Acme, LLC",)}, "Company Information"),
    ({"omit_rows": ("Someone",)}, "Payslip Information"),
    ({"omit_rows": ("Current", "YTD")}, "Current and YTD Totals"),
    ({"omit_rows": ("Current",)}, "Current and YTD Totals"),
]


@pytest.mark.parametrize("options, section", MISSING_WORKDAY_ROWS)
def test_workday_xlsx_requires_information_and_current_rows(tmp_path, options, section):
    path = payslip(tmp_path / "missing.xlsx", **options)
    with pytest.raises(StubError, match=rf"missing\.xlsx.*{section}"):
        read(path)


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


DATES = "01/01/2030 01/14/2030 01/15/2030"
ZERO_CURRENT = "Current 0.00 0.00 0.00 0.00 0.00"
EARNINGS = ("Earnings", "Description Units Hours Rate Amount YTD")


class PdfPage:
    def __init__(self, *rows):
        self.rows = rows

    def extract_text(self):
        return "\n".join(self.rows)

    def extract_words(self, **kwargs):
        return [{"text": word, "top": i * 10, "x0": j * 80, "x1": j * 80 + 60}
                for i, row in enumerate(self.rows) for j, word in enumerate(row.split())]


class WorkdayPage(PdfPage):
    def __init__(self, *rows):
        super().__init__("Acme", "Pay Period Begin Pay Period End Check Date", "Post Tax Deductions", *rows)


def mock_pdfs(monkeypatch, files):
    def open_pdf(path):
        return nullcontext(SimpleNamespace(pages=files[path]))

    monkeypatch.setattr("beancount_household.paystubs.pdfplumber.open", open_pdf)


def test_workday_pdf_requires_dates(monkeypatch):
    mock_pdfs(monkeypatch, {"undated.pdf": [WorkdayPage(ZERO_CURRENT)]})
    with pytest.raises(StubError, match=r"undated\.pdf.*date"):
        read("undated.pdf")


@pytest.mark.parametrize("summary", [
    "YTD 0.00 0.00 0.00 0.00 0.00",
    "Current 0.00",
    "Current . 0.00 0.00 0.00 0.00",
    "Current 0.00 . 0.00 0.00 0.00",
    "Current 0.00 0.00 0..00 0.00 0.00",
    "Current 0.00 0.00 0.00 , 0.00",
    "Current 0.00 0.00 0.00 0.00 .",
])
def test_workday_pdf_requires_current_for_each_paycheck(monkeypatch, summary):
    mock_pdfs(monkeypatch, {"partial.pdf": [
        WorkdayPage(DATES, ZERO_CURRENT),
        WorkdayPage("01/15/2030 01/30/2030 01/31/2030"),
        WorkdayPage(summary),
    ]})
    with pytest.raises(StubError, match=r"partial\.pdf p2.*Current"):
        read("partial.pdf")


def test_workday_pdf_current_after_detail_table(monkeypatch):
    page = WorkdayPage(DATES, "Earnings", "Description Amount YTD", "Current 10.00 10.00",
                       "Payment Information", "****1111 10.00 USD", "Current 10.00 0.00 0.00 0.00 10.00")
    mock_pdfs(monkeypatch, {"balanced.pdf": [page]})
    (stub,) = read("balanced.pdf")
    assert stub.current["Earnings"] == {"Current": D("10.00")}
    assert "Income:Wages  -10.00 USD" in entry(stub, CONFIG)


def test_workday_pdf_earnings_cannot_replace_summary(monkeypatch):
    page = WorkdayPage(DATES, "Earnings", "Description Units Hours Rate Amount YTD", ZERO_CURRENT)
    mock_pdfs(monkeypatch, {"missing.pdf": [page]})
    with pytest.raises(StubError, match=r"missing\.pdf p1.*Current"):
        read("missing.pdf")


def test_workday_pdf_detail_row_does_not_end_the_table(monkeypatch):
    page = WorkdayPage(DATES, *EARNINGS, "Absences 1.00 1.00 10.00 10.00 10.00", ZERO_CURRENT)
    mock_pdfs(monkeypatch, {"missing.pdf": [page]})
    with pytest.raises(StubError, match=r"missing\.pdf p1.*missing Workday Current"):
        read("missing.pdf")


@pytest.mark.parametrize("pages", [
    [WorkdayPage(DATES, "Current 10.00 0.00 0.00 0.00 10.00", ZERO_CURRENT)],
    [WorkdayPage(DATES, "Current 10.00 0.00 0.00 0.00 10.00"), WorkdayPage(ZERO_CURRENT)],
])
def test_workday_pdf_rejects_conflicting_summaries(monkeypatch, pages):
    mock_pdfs(monkeypatch, {"conflict.pdf": pages})
    with pytest.raises(StubError, match=r"conflict\.pdf p1.*two different"):
        read("conflict.pdf")


def test_workday_pdf_accepts_a_repeated_summary(monkeypatch):
    mock_pdfs(monkeypatch, {"zero.pdf": [WorkdayPage(DATES, ZERO_CURRENT), WorkdayPage(ZERO_CURRENT)]})
    (stub,) = read("zero.pdf")
    assert stub.gross == stub.net == D("0.00")


def test_workday_pdf_totals_heading_ends_a_table_from_the_page_before(monkeypatch):
    mock_pdfs(monkeypatch, {"zero.pdf": [
        WorkdayPage(DATES, "Earnings", "Description Amount YTD", "Total: 0.00 0.00"),
        WorkdayPage("Current and YTD Totals", ZERO_CURRENT),
    ]})
    (stub,) = read("zero.pdf")
    assert stub.current == {} and stub.gross == stub.net == D("0.00")
    stub.check()


@pytest.mark.parametrize("deductions", ["100.00 0.00 0.00", "0.00 100.00 0.00", "0.00 0.00 100.00"])
def test_workday_pdf_rejects_unbalanced_summary(monkeypatch, deductions):
    mock_pdfs(monkeypatch, {"unbalanced.pdf": [WorkdayPage(DATES, f"Current 0.00 {deductions} 0.00")]})
    with pytest.raises(StubError, match=r"unbalanced\.pdf p1.*Current.*net"):
        read("unbalanced.pdf")


@pytest.mark.parametrize("deductions, missing", [
    ("0.00 100.00 0.00", "Employee Taxes"),
    ("0.00 0.00 100.00", "Post Tax Deductions"),
])
def test_workday_pdf_rejects_misclassified_withholding(monkeypatch, deductions, missing):
    mock_pdfs(monkeypatch, {"mixed.pdf": [
        WorkdayPage(DATES, ZERO_CURRENT),
        WorkdayPage("01/15/2030 01/30/2030 01/31/2030", f"Current 1,000.00 {deductions} 900.00",
                    "Pre Tax Deductions", "Description Amount YTD", "401k 100.00 300.00", "Total: 100.00 300.00"),
    ]})
    with pytest.raises(StubError, match=rf"mixed\.pdf p2.*{missing}") as error:
        read("mixed.pdf")[1].check()
    assert "Pre Tax Deductions" in str(error.value)


def workday_withholding_page(deductions, post_total="25.00"):
    return WorkdayPage(DATES, f"Current 1,000.00 {deductions} 675.00",
                       "Pre Tax Deductions", "Description Amount YTD", "401k 100.00 300.00",
                       "Employee Taxes", "Description Amount YTD", "Federal 150.00 450.00", "State 50.00 150.00",
                       "Post Tax Deductions", "Description Amount YTD", "Plan 25.00 75.00", f"Total: {post_total} 75.00")


def test_workday_pdf_checks_current_rows_even_with_table_totals(monkeypatch):
    mock_pdfs(monkeypatch, {
        "valid.pdf": [workday_withholding_page("100.00 200.00 25.00")],
        "swapped.pdf": [workday_withholding_page("100.00 25.00 200.00")],
        "total.pdf": [workday_withholding_page("100.00 200.00 25.00", post_total="20.00")],
    })
    read("valid.pdf")[0].check()
    with pytest.raises(StubError, match=r"swapped\.pdf p1.*Post Tax Deductions"):
        read("swapped.pdf")[0].check()
    with pytest.raises(StubError, match=r"total\.pdf p1.*Post Tax Deductions"):
        read("total.pdf")[0].check()


def test_workday_pdf_checks_later_summary_before_details(monkeypatch):
    page = WorkdayPage(DATES, ZERO_CURRENT, "Current 0.00 100.00 0.00 0.00 0.00")
    mock_pdfs(monkeypatch, {"unbalanced.pdf": [page]})
    with pytest.raises(StubError, match=r"unbalanced\.pdf p1.*Current.*net"):
        read("unbalanced.pdf")


def test_workday_pdf_accepts_explicit_zero_on_continuation(monkeypatch):
    mock_pdfs(monkeypatch, {"zero.pdf": [WorkdayPage(DATES, "Current and YTD Totals"), WorkdayPage(ZERO_CURRENT)]})
    (stub,) = read("zero.pdf")
    assert stub.page == 1
    assert stub.gross == stub.net == D("0.00")
    stub.check()
    assert "Income:Wages  0.00 USD" in entry(stub, CONFIG)


def gusto_page(pay_day, paycheck_number, *, tax_total=None, deduction_total=None, summary_withholding=(200, 100, 0)):
    def row(label, amount):
        current = D(amount)
        return f"{label} ${current:,.2f} ${current * paycheck_number:,.2f}"

    def total(amount):
        return () if amount is None else (row("Totals", amount),)

    taxes, pre_tax, post_tax = summary_withholding
    return PdfPage(
        "Acme Earnings Statement", f"Pay Day: {pay_day}", "Direct Deposit (. . . 1111): $700.00",
        "Employee Gross Earnings", row("Regular", 1000), row("Totals", 1000),
        "Employee Taxes Withheld", row("Federal Withholding", 200), *total(tax_total),
        "Employee Deductions", row("401k", 100), *total(deduction_total),
        "Summary", row("Gross Earnings", 1000), row("Taxes", taxes),
        row("Pre-Tax Deductions/Contributions", pre_tax), row("Post-Tax Deductions/Contributions", post_tax),
        row("Net Pay", 700),
    )


def test_gusto_pdf_reconciles_single_statement(monkeypatch):
    mock_pdfs(monkeypatch, {"single.pdf": [gusto_page("Jan 31, 2030", 2)]})
    (stub,) = read("single.pdf")
    assert stub.kind == "gusto" and stub.check_date == date(2030, 1, 31)
    assert stub.gross == D("1000.00") and stub.net == D("700.00")
    assert stub.current["Earnings"] == {"Regular": D("1000.00")}
    assert stub.ytd["Earnings"] == {"Regular": D("2000.00")}
    assert stub.deposits == [("1111", D("700.00"))]
    stub.check()


@pytest.mark.parametrize("tax_total, deduction_total, problem", [
    (199, 100, "Employee Taxes: rows 200.00 != stated 199.00"),
    (200, 99, "Pre Tax Deductions: rows 100.00 != stated 99.00"),
])
def test_gusto_pdf_rejects_conflicting_detail_total(monkeypatch, tax_total, deduction_total, problem):
    page = gusto_page("Jan 31, 2030", 2, tax_total=tax_total, deduction_total=deduction_total)
    mock_pdfs(monkeypatch, {"conflict.pdf": [page]})
    (stub,) = read("conflict.pdf")
    with pytest.raises(StubError, match=r"conflict\.pdf p1") as error:
        stub.check()
    assert problem in str(error.value)


def test_gusto_pdf_checks_summary_even_with_matching_detail_totals(monkeypatch):
    mock_pdfs(monkeypatch, {
        "valid.pdf": [gusto_page("Jan 31, 2030", 2, tax_total=200, deduction_total=100, summary_withholding=(200, 75, 25))],
        "swapped.pdf": [gusto_page("Jan 31, 2030", 2, tax_total=200, deduction_total=100, summary_withholding=(100, 175, 25))],
    })
    read("valid.pdf")[0].check()
    with pytest.raises(StubError, match=r"swapped\.pdf p1.*Employee Taxes.*Gusto summary") as error:
        read("swapped.pdf")[0].check()
    assert "Pre Tax Deductions" in str(error.value)


def test_gusto_pdf_rejects_multiple_statements(monkeypatch):
    mock_pdfs(monkeypatch, {"combined.pdf": [gusto_page("Jan 15, 2030", 1), gusto_page("Jan 31, 2030", 2)]})
    with pytest.raises(StubError, match=r"combined\.pdf.*Gusto.*separate single-page PDF"):
        read("combined.pdf")


class ShiftedTotals(WorkdayPage):
    """Bold totals end slightly left of the numbers above them."""

    def extract_words(self, **kwargs):
        words = super().extract_words(**kwargs)
        shifted = {w["top"] for w in words if w["text"] == "Pre" and w["x0"] == 0}
        return [{**w, "x1": w["x1"] - 1.6} if w["top"] in shifted else w for w in words]


def test_workday_pdf_reads_totals_that_sit_left_of_their_heading(monkeypatch):
    page = ShiftedTotals(DATES, "Current 200.00 100.00 0.00 0.00 100.00", *EARNINGS, "Regular 1.00 1.00 1.00 200.00 200.00",
                         "Pre Tax Deductions", "Description a b Amount YTD", "401k a b 100.00 300.00", "Pre Tax Deductions 100.00 300.00",
                         "x x x x Employer Paid Benefits Taxable Wages", "Payment Information", "****1111 100.00 USD")
    mock_pdfs(monkeypatch, {"a.pdf": [page]})
    (stub,) = read("a.pdf")
    assert stub.current["Pre Tax Deductions"] == {"401k a b": D(100)}
    assert stub.totals["Pre Tax Deductions"] == D(100)
    stub.check()


def test_earnings_that_are_not_pay(tmp_path):
    (stub,) = read(payslip(tmp_path / "a.xlsx"))
    stub.current["Earnings"] = {"Regular": D(980), "Prior Payroll Funds": D(20)}
    config = CONFIG | {"employer": [CONFIG["employer"][0] | {"earnings": {"Prior Payroll Funds": "Assets:Owed"}}]}
    got = {a: v for a, v, _ in legs(stub, config)}
    assert got["Income:Wages"] == D(-980) and got["Assets:Owed"] == D(-20)
