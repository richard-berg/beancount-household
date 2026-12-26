"""Read Workday (PDF, XLSX) and Gusto (PDF) pay stubs into checked, structured paychecks.

Columns are found by position, because a lone number on a row may be either the
current amount or the year-to-date amount. A stub that fails its own arithmetic
raises StubError rather than producing a wrong entry.
"""
import re
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal as D
from pathlib import Path

import openpyxl
import pdfplumber

ZERO = D(0)
NUM = re.compile(r"^-?\$?\(?[\d,]+\.\d+\)?$")
WORKDAY_DATES = re.compile(r"\d\d/\d\d/\d{4} \d\d/\d\d/\d{4} (\d\d/\d\d/\d{4})")
WORKDAY_AMOUNT = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?|\.\d+")
SECTIONS = ("Earnings", "Employee Taxes", "Pre Tax Deductions", "Post Tax Deductions",
            "Employer Paid Benefits", "Taxable Wages")


class StubError(ValueError):
    pass


@dataclass
class Stub:
    source: str
    page: int
    kind: str
    check_date: date
    gross: D = ZERO
    net: D = ZERO
    current: dict = field(default_factory=dict)   # section -> {description: amount}
    ytd: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)    # section -> stated current total
    deposits: list = field(default_factory=list)  # (last four digits, amount)
    text: str = ""  # used to recognise the employer
    summary_totals: dict[str, D] = field(default_factory=dict)  # independent of PDF detail table totals

    def total(self, section):
        return sum(self.current.get(section, {}).values(), ZERO)

    def check(self):
        bad = []
        summary_source = "Gusto summary" if self.kind == "gusto" else "Workday Current summary"
        for source, totals in (("stated", self.totals), (summary_source, self.summary_totals)):
            for section, expected in totals.items():
                current = self.total(section)
                if current != expected:
                    bad.append(f"{section}: rows {current} != {source} {expected}")
        out = sum(self.total(s) for s in ("Employee Taxes", "Pre Tax Deductions", "Post Tax Deductions"))
        if self.gross - out != self.net:
            bad.append(f"gross {self.gross} - withheld {out} != net {self.net}")
        paid = sum((a for _, a in self.deposits), ZERO)
        if self.deposits and paid != self.net:
            bad.append(f"deposits {paid} != net {self.net}")
        if bad:
            raise StubError(f"{self.source} p{self.page}: " + "; ".join(bad))
        return self


def num(s):
    v = D(re.sub(r"[$,()]", "", s))
    return -v if s.startswith("(") else v


def lines(page):
    rows: list[list[dict]] = []
    for w in sorted(page.extract_words(keep_blank_chars=False, x_tolerance=1.5), key=lambda w: (w["top"], w["x0"])):
        if rows and abs(rows[-1][0]["top"] - w["top"]) < 3:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def text(ws):
    return " ".join(w["text"] for w in ws)


def add(d, k, v):
    if v is not None:
        d[k] = d.get(k, ZERO) + v


def table_boundary(row):
    """Return column starts for a new detail table, [] at its end, or None for other rows."""
    heads = [i for i, w in enumerate(row) if w["text"] == "Description"]
    if heads and any(w["text"] == "YTD" for w in row):
        return heads
    # A row with amounts is a detail, such as an earning called "Absences".
    heading = re.match(r"(Federal State|Withholding|Payment Information|Absences|Current and YTD Totals)", text(row))
    if heads or (heading and not any(NUM.match(w["text"]) for w in row)):
        return []
    return None


def tables(rows):
    """Return (section, description, amount, ytd) rows from Workday tables.

    Workday has two layouts. In the side-by-side one, numbers line up with the right
    edge of their heading. In the full-width one, headings are centred and numbers sit
    to the right of them, and long descriptions wrap onto the next line.
    """
    found: list[list] = []
    active: list[tuple] = []
    titles: list[dict] = []
    for r in rows:
        heads = table_boundary(r)
        if heads:
            active = []
            wide = len(heads) == 1
            for n, i in enumerate(heads):
                last = n + 1 == len(heads)
                seg = r[i:None if last else heads[n + 1]]
                x0 = 0 if wide else seg[0]["x0"] - 3
                x1 = 1e9 if last else r[heads[n + 1]]["x0"] - 3
                name = text([w for w in titles if x0 <= w["x0"] < x1])
                sec = next((s for s in SECTIONS if name.startswith(s)), None)
                col = {w["text"]: w["x1"] for w in seg}
                active.append((sec, x0, x1, col.get("Amount"), col["YTD"], wide))
            continue
        titles = r
        if heads is not None:
            active = []
            continue
        for sec, x0, x1, xa, xy, wide in active:
            seg = [w for w in r if x0 <= w["x0"] < x1]
            if not sec or not seg:
                continue
            a = y = first = None
            for w in seg:
                if not NUM.match(w["text"]):
                    continue
                first = first or w
                if wide:
                    # bold totals end a point or two left of their heading
                    if w["x1"] >= xy - 4: y = num(w["text"])
                    elif xa and w["x1"] >= xa - 4: a = num(w["text"])
                elif abs(w["x1"] - xy) < 6: y = num(w["text"])
                elif xa and abs(w["x1"] - xa) < 6: a = num(w["text"])
            label = text([w for w in seg if not first or w["x1"] < first["x0"]])
            label = re.sub(r"\s*\d\d/\d\d/\d{4}.*$", "", label).strip(" -")
            label = re.sub(r"(\s+[\d.]+)+$", "", label)
            if first is None:
                if wide and label and found and found[-1][0] == sec and found[-1][1] not in ("Total:", *SECTIONS) and label not in SECTIONS:
                    found[-1][1] += " " + label
            elif a is not None or y is not None:
                found.append([sec, label, a, y])
    return found


def workday_summary(rows, path, page):
    summary = None
    in_table = False
    for r in rows:
        # In the detail tables, "Current" can be an earnings description.
        heads = table_boundary(r)
        if heads is not None:
            in_table = bool(heads)
            continue
        if in_table or not re.match(r"Current [\d,.]", text(r)):
            continue
        amounts = text(r).split()[1:]
        if len(amounts) != 5 or not all(WORKDAY_AMOUNT.fullmatch(a) for a in amounts):
            raise StubError(f"{path} p{page}: invalid Workday Current summary (expected five amounts)")
        gross, pre_tax, taxes, post_tax, net = map(num, amounts)
        withheld = pre_tax + taxes + post_tax
        if gross - withheld != net:
            raise StubError(f"{path} p{page}: Workday Current summary: gross {gross} - withheld {withheld} != net {net}")
        if summary and summary != amounts:
            raise StubError(f"{path} p{page}: two different Workday Current summaries, {' '.join(summary)} and {' '.join(amounts)}")
        summary = amounts
    if summary is None:
        raise StubError(f"{path} p{page}: missing Workday Current summary")
    return gross, net, {
        "Pre Tax Deductions": pre_tax,
        "Employee Taxes": taxes,
        "Post Tax Deductions": post_tax,
    }


def workday(path):
    out = []
    with pdfplumber.open(path) as pdf:
        pages = [lines(p) for p in pdf.pages]
    groups = []
    for n, rows in enumerate(pages, 1):
        for i, r in enumerate(rows):
            m = WORKDAY_DATES.search(text(r))
            if m:
                groups.append((n, rows, i, m[1]))
                break
        else:
            if groups:
                groups[-1][1].extend(rows)
    if not groups:
        raise StubError(f"{path}: no Workday paycheck date row found (pay period begin, end and check date)")
    for n, rows, date_row, check_date in groups:
        header = "\n".join(text(r) for r in rows[:15])
        s = Stub(path, n, "workday", datetime.strptime(check_date, "%m/%d/%Y").date(), text=header)
        s.gross, s.net, s.summary_totals = workday_summary(rows[date_row + 1:], path, n)
        for r in rows[date_row:]:
            m = re.search(r"\*{4,}(\d{4}) (?:([\d,]+\.\d\d) USD|([\d,]+\.\d\d))", text(r))
            if m:
                s.deposits.append((m[1], num(m[2] or m[3])))
        for sec, label, a, y in tables(rows):
            if label in ("Total:",) + SECTIONS:
                if a is not None:
                    s.totals[sec] = a
                continue
            add(s.current.setdefault(sec, {}), label, a)
            add(s.ytd.setdefault(sec, {}), label, y)
        out.append(s)
    return out


def gusto(path):
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) != 1:
            raise StubError(f"{path}: Gusto PDF has {len(pdf.pages)} pages. Supply each statement as a separate single-page PDF.")
        page = pdf.pages[0]
        rows, full = lines(page), page.extract_text()
    day = re.search(r"Pay Day: (\w+ \d+, \d{4})", full)
    if not day:
        raise StubError(f"{path}: no pay day found")
    s = Stub(path, 1, "gusto", datetime.strptime(day[1], "%b %d, %Y").date(), text=full[:600])
    sec, right = None, 1e9
    names = {"Employee Gross Earnings": "Earnings", "Employee Taxes Withheld": "Employee Taxes",
             "Employee Deductions": "Pre Tax Deductions", "Employer Contributions": None, "Summary": "Summary", "Sick Policy": None}
    summary = {}
    for r in rows:
        t = text(r)
        hit = next((k for k in names if t.startswith(k)), None)
        if hit:
            sec = names[hit]
            right = next((w["x0"] - 3 for w in r if w["text"] == "Employer" and w["x0"] > 100), 1e9) if hit == "Employee Taxes Withheld" else 1e9
            continue
        if not sec:
            continue
        seg = [w for w in r if w["x0"] < right]
        vals = [w for w in seg if re.match(r"^\$[\d,]+\.\d\d$", w["text"])]
        if len(vals) < 2:
            continue
        cur, ytd = num(vals[-2]["text"]), num(vals[-1]["text"])
        label = re.sub(r"\s+\d[\d.]*$", "", text([w for w in seg if w["x1"] < vals[0]["x0"]])).strip()
        if sec == "Summary":
            summary[label] = cur
        elif label.startswith("Totals"):
            s.totals[sec] = cur
        else:
            add(s.current.setdefault(sec, {}), label, cur)
            add(s.ytd.setdefault(sec, {}), label, ytd)
    s.gross, s.net = summary["Gross Earnings"], summary["Net Pay"]
    s.summary_totals = {
        "Employee Taxes": summary["Taxes"],
        # Gusto lists both kinds of deductions in one detail table.
        "Pre Tax Deductions": summary["Pre-Tax Deductions/Contributions"] + summary["Post-Tax Deductions/Contributions"],
    }
    flat = re.sub(r"\s+", " ", full.split("Employee Gross Earnings")[0])
    s.deposits = [(a, num(b)) for a, b in re.findall(r"\( ?\. \. \. (\d{4}) ?\): ?.{0,60}?(\$[\d,]+\.\d\d)", flat)]
    return s


def workday_xlsx(path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sheet = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    required = {"Company Information", "Payslip Information", "Current and YTD Totals", "Earnings", "Payment Information"}
    recognized = required.union(SECTIONS)
    seen: set[str] = set()
    found: dict = {}
    title, header = None, None
    for row in sheet.iter_rows(values_only=True):
        cells = list(row)
        while cells and cells[-1] in (None, ""):
            cells.pop()
        if not cells:
            continue
        name = cells[0] if len(cells) == 1 and isinstance(cells[0], str) else None
        # A known title starts a section even if the previous table has no data rows.
        if name is not None and (name in recognized or header is None or title is None or found[title]):
            if name in recognized and name in seen:
                raise StubError(f"{path}: duplicate Workday section {name}")
            if name not in recognized and header is None and title in SECTIONS:
                raise StubError(f"{path}: no column headings under Workday section {title}; download it again")
            seen.add(name)
            title, header = name, None
        elif header is None:
            if title in SECTIONS and not ("Description" in cells and {"Amount", "YTD"}.intersection(cells)):
                raise StubError(f"{path}: no column headings under Workday section {title}; download it again")
            header = cells
            found[title] = []
        else:
            found[title].append(dict(zip(header, cells, strict=False)))
    missing = required - found.keys()
    if missing:
        raise StubError(f"{path}: incomplete Workday export, no {', '.join(sorted(missing))}; download it again")

    for section in ("Company Information", "Payslip Information"):
        if not found[section]:
            raise StubError(f"{path}: incomplete Workday export, no data row in {section}; download it again")
    now = next((r for r in found["Current and YTD Totals"] if r.get("Balance Period") == "Current"), None)
    if now is None:
        raise StubError(f"{path}: incomplete Workday export, no Current row in Current and YTD Totals; download it again")

    def amt(v):
        return None if v in (None, "") else D(str(v)).quantize(D("0.01"))

    when = datetime.strptime(found["Payslip Information"][0]["Check Date"], "%m/%d/%Y").date()
    s = Stub(str(path), 1, "workday", when, text=str(found["Company Information"][0]["Name"]))
    s.gross, s.net = amt(now["Gross Pay"]), amt(now["Net Pay"])
    for sec in ("Pre Tax Deductions", "Employee Taxes", "Post Tax Deductions"):
        s.totals[sec] = amt(now[sec])
    for sec in SECTIONS:
        for r in found.get(sec, []):
            add(s.current.setdefault(sec, {}), r["Description"], amt(r.get("Amount")))
            add(s.ytd.setdefault(sec, {}), r["Description"], amt(r.get("YTD")))
    for r in found["Payment Information"]:
        s.deposits.append((r["Account Number"][-4:], amt(r["Amount in Pay Group Currency"])))
    return [s]


def read(path):
    """Return every pay stub in a file."""
    path = str(path)
    if Path(path).suffix.lower() == ".xlsx":
        return workday_xlsx(path)
    with pdfplumber.open(path) as pdf:
        t = pdf.pages[0].extract_text() or ""
    if "Earnings Statement" in t and "Pay Day:" in t:
        return [gusto(path)]
    if "Pay Period Begin" in t and "Post Tax Deductions" in t:
        return workday(path)
    raise StubError(f"{path}: not a Workday or Gusto stub")
