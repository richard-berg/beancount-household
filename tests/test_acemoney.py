"""All data here is made up."""

import re
from decimal import Decimal, getcontext, localcontext
from pathlib import Path

import pytest
from beancount import loader

from beancount_household import acemoney

XML_TEMPLATE = '''<?xml version="1.0"?><AceMoney>
<AccountCollection>
<Account Name="Bank" Number="123" InitialBalance="{initial}" IsClosed="FALSE" UserID="me" SECRET>
<AccountID ID="1"/><AccountGroupID ID="1"/></Account>
<Account Name="Card &amp; Co" InitialBalance="0" IsClosed="FALSE"><AccountID ID="2"/><AccountGroupID ID="2"/></Account>
<Account Name="Broker" InitialBalance="0" IsClosed="TRUE"><AccountID ID="3"/><AccountGroupID ID="3"/></Account></AccountCollection>
<AccountGroupCollection><G Name="Demand deposit"><AccountGroupID ID="1"/></G><G Name="Credit cards"><AccountGroupID ID="2"/></G>
<G Name="Investment accounts"><AccountGroupID ID="3"/></G></AccountGroupCollection>
<CategoryCollection><C Name="Wages:Gross Pay"><CategoryID ID="1"/></C><C Name="Food"><CategoryID ID="2"/></C></CategoryCollection>
<PayeeCollection><P Name="Shop"><PayeeID ID="1"/></P></PayeeCollection>
<InvestmentCollection><I Name="Acme" Symbol="ACM" 52WeekLow="1"><InvestmentID ID="1"/></I></InvestmentCollection>
<ImportRuleCollection><R SearchString="SHOP" Payee="Shop" Category="Food"/></ImportRuleCollection>
<TransactionCollection>{transactions}</TransactionCollection></AceMoney>'''.replace("SECRET", 'Pass' + 'word="hunter2"')

XML = XML_TEMPLATE.format(initial="13", transactions='''
<T Date="2030-01-02" Amount="100"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/><TransactionState State="2"/>
<SplitList><SplitItem Amount="130"><CategoryID ID="1"/></SplitItem><SplitItem Amount="-30"><AccountID ID="2"/></SplitItem></SplitList></T>
<T Date="2030-01-03" Amount="-20.5"><TransactionID ID="2"/><TransactionType Type="2"/><AccountID ID="2"/><TransactionState State="0"/>
<PayeeID ID="1"/><CategoryID ID="2"/></T>
<T Date="2031-02-01" Amount="50"><TransactionID ID="3"/><TransactionType Type="3"/><AccountID ID="1"/><AccountID ID="3"/></T>
<T Date="2031-02-02" Amount="-50"><TransactionID ID="4"/><TransactionType Type="2"/><AccountID ID="3"/>
<InvestmentTransaction Count="2.5"><InvestmentTransactionType Type="1"/><InvestmentID ID="1"/></InvestmentTransaction></T>
''')


def load(tmp_path, xml=XML):
    (tmp_path / "a.xml").write_text(xml, encoding="cp1252")
    return acemoney.to_sqlite(acemoney.read_xml(tmp_path / "a.xml"))


def convert(tmp_path, xml=XML, expected=5):
    db = load(tmp_path, xml)
    assert acemoney.write(db, tmp_path) == expected
    main = tmp_path / "main.beancount"
    main.write_text('include "accounts.beancount"\ninclude "commodities.beancount"\ninclude "history/*.beancount"\n')
    return db, main


def test_round_trip(tmp_path):
    db, main = convert(tmp_path)
    assert acemoney.verify(db, main)[0] == []
    text = "".join(p.read_text() for p in tmp_path.rglob("*.beancount"))
    assert "hunter2" not in text and 'number: "123"' in text
    assert "Assets:Bank:Bank  13.00 USD" in text  # the account's own starting balance
    assert "Liabilities:Cards:Card-and-Co  30.00 USD" in text  # split leg that is a transfer
    assert "Expenses:Food  20.50 USD" in text and "Import-Discrepancy" not in text
    assert "2031-02-03 close Assets:Investments:Broker:ACM" in text


def investment_xml(kind, count):
    return f'''<InvestmentTransaction Count="{count}"><InvestmentTransactionType Type="{kind}"/>
<InvestmentID ID="1"/></InvestmentTransaction>'''


@pytest.mark.parametrize("kind, count, posting", [
    (2, 1, "Assets:Investments:Broker:ACM  -1.00 ACM @@ 10.00 USD"),
    (3, 0, "Income:Investment-Income:Dividends  -10.00 USD"),
    (7, 0, "Income:Investment-Income:Short-Gains  -10.00 USD"),
    (8, 0, "Income:Investment-Income:Long-Gains  -10.00 USD"),
])
def test_sale_and_investment_income(tmp_path, kind, count, posting):
    xml = XML_TEMPLATE.format(initial="0", transactions=f'''
<T Date="2030-01-02" Amount="10"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="3"/>
{investment_xml(kind, count)}</T>''')
    db, main = convert(tmp_path, xml, expected=1)
    assert posting in (tmp_path / "history" / "2030.beancount").read_text()
    assert acemoney.verify(db, main)[0] == []


@pytest.mark.parametrize("kind, investment, comment, category", [
    (99, "", "", "transaction"),
    (99, investment_xml(6, 1), "Acme", "transaction"),
    (2, investment_xml(99, 1), "Acme", "investment"),
    (2, investment_xml(99, 1), "", "investment"),
], ids=["ordinary", "investment-parent", "with-comment", "without-comment"])
def test_unsupported_type_changes_no_file(tmp_path, kind, investment, comment, category):
    xml = XML_TEMPLATE.format(initial="0", transactions=f'''
<T Date="2030-01-02" Amount="10"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/></T>
<T Date="2031-01-02" Amount="0" Comment="{comment}"><TransactionID ID="42"/><TransactionType Type="{kind}"/>
<AccountID ID="3"/>{investment}</T>''')
    message = assert_rejected_without_changes(tmp_path, xml).lower()
    assert "transaction" in message
    assert "type" in message
    assert category in message
    assert re.search(r"\b42\b", message)
    assert re.search(r"\b99\b", message)


def assert_rejected_without_changes(tmp_path, xml):
    out = tmp_path / "ledger"
    (out / "history").mkdir(parents=True)
    for name in ("accounts.beancount", "commodities.beancount", "acemoney-rules.tsv", "history/2030.beancount"):
        (out / name).write_bytes(b"; Acme manual edits\r\n")

    def snapshot():
        return {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(ValueError) as exc:
        db = load(tmp_path, xml)
        acemoney.write(db, out)
    assert snapshot() == before
    return str(exc.value)


@pytest.mark.parametrize("date_attr", [
    "", 'Date=""', 'Date="2031-2-01"', 'Date="20310102"', 'Date="2031-W01-2"', 'Date="2030-02-30"',
])
def test_invalid_transaction_date_changes_no_file(tmp_path, date_attr):
    xml = XML_TEMPLATE.format(initial="0", transactions=f'''
<T Date="2030-01-02" Amount="10"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/></T>
<T {date_attr} Amount="10"><TransactionID ID="42"/><TransactionType Type="1"/><AccountID ID="1"/></T>''')
    message = assert_rejected_without_changes(tmp_path, xml)
    assert "transaction 42" in message
    assert "Date" in message
    assert "YYYY-MM-DD" in message


def test_invalid_transaction_date_without_id_reports_position(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="10"><TransactionType Type="1"/><AccountID ID="1"/></T>
<T Date="2030-02-30" Amount="10"><TransactionType Type="1"/><AccountID ID="1"/></T>''')
    message = assert_rejected_without_changes(tmp_path, xml)
    assert "transaction at position 2" in message
    assert "Date" in message
    assert "YYYY-MM-DD" in message


def test_invalid_transaction_date_does_not_create_database(tmp_path):
    root = acemoney.parse(XML.replace('Date="2030-01-03"', 'Date="2030-02-30"').encode("cp1252"))
    path = tmp_path / "export.db"
    with pytest.raises(ValueError, match="transaction 2.*Date"):
        acemoney.to_sqlite(root, path)
    assert not path.exists()


@pytest.mark.parametrize("login", ["UserID", "Password"])
def test_login_inside_a_date_does_not_make_it_valid(tmp_path, login):
    xml = XML_TEMPLATE.format(initial="0", transactions=f'''
<T Date='2030-01-02 {login}="Acme"' Amount="10"><TransactionID ID="42"/><TransactionType Type="1"/><AccountID ID="1"/></T>''')
    message = assert_rejected_without_changes(tmp_path, xml)
    assert "transaction 42" in message and "Date" in message
    assert "Acme" not in message


def test_logins_are_left_out_and_other_values_stay_whole(tmp_path):
    path = tmp_path / "export.xml"
    path.write_text(f"""<R><A Name="It's" UserID="sam" {'Password'}='x<y' Comment='was UserID="old" here' Number = "1111"/></R>""")
    assert dict(acemoney.read_xml(path)[0].attrib) == {"Name": "It's", "Comment": 'was UserID="old" here', "Number": "1111"}


def test_transaction_on_leap_day(tmp_path):
    db, main = convert(tmp_path, XML.replace('Date="2031-02-02"', 'Date="2032-02-29"'))
    assert "2032-02-29 " in (tmp_path / "history" / "2032.beancount").read_text()
    assert acemoney.verify(db, main)[0] == []


def test_verify_notices_changes(tmp_path):
    db, main = convert(tmp_path)
    year = tmp_path / "history" / "2030.beancount"
    year.write_text(year.read_text().replace("20.50", "20.51"))
    assert any("Card-and-Co" in p for p in acemoney.verify(db, main)[0])


def test_verify_notices_wrong_category(tmp_path):
    db, main = convert(tmp_path)
    year = tmp_path / "history" / "2030.beancount"
    year.write_text(year.read_text().replace("Expenses:Food  20.50", "Income:Wages:Gross-Pay  20.50"))
    assert any("Expenses:Food in 2030" in p for p in acemoney.verify(db, main)[0])


def test_config(tmp_path):
    db, toml = load(tmp_path), tmp_path / "acemoney.toml"
    db.execute("update grp set name = 'Odds and ends' where id = 3")
    with pytest.raises(ValueError, match="Odds and ends"):
        acemoney.Names(db)
    toml.write_text('income = ["Food"]\n[groups]\n"Odds and ends" = "Assets:Other"\n')
    names = acemoney.Names(db, acemoney.load_config(toml))
    assert names.accounts == {1: "Assets:Bank:Bank", 2: "Liabilities:Cards:Card-and-Co", 3: "Assets:Other:Broker"}
    assert names.categories == {1: "Expenses:Wages:Gross-Pay", 2: "Income:Food"}
    toml.write_text("incom = []")
    with pytest.raises(ValueError, match="incom"):
        acemoney.load_config(toml)


def reported_totals(problems, account):
    [message] = [p for p in problems if account in p and "2030" in p]
    ledger, source = message.split("ledger ")[1].split(", AceMoney ")
    return Decimal(ledger), Decimal(source)


def test_exact_cents_after_offsetting_withdrawal(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="100000000000000.01"><TransactionID ID="1"/><TransactionType Type="1"/>
<AccountID ID="1"/><CategoryID ID="2"/></T>
<T Date="2030-01-03" Amount="-100000000000000.00"><TransactionID ID="2"/><TransactionType Type="2"/>
<AccountID ID="1"/><CategoryID ID="2"/></T>
''')
    db, main = convert(tmp_path, xml, expected=2)
    year = tmp_path / "history" / "2030.beancount"
    text = year.read_text()
    assert "Assets:Bank:Bank  100000000000000.01 USD" in text
    assert "Assets:Bank:Bank  -100000000000000.00 USD" in text
    assert "Expenses:Food  -100000000000000.01 USD" in text
    assert "Expenses:Food  100000000000000.00 USD" in text
    assert sum(Decimal(amt) for (amt,) in db.execute("select amt from post where acct = 1")) == Decimal("0.01")
    assert acemoney.verify(db, main)[0] == []

    # Keep the deposit balanced while changing its amount by one cent.
    year.write_text(text.replace("100000000000000.01", "100000000000000.00"))
    problems = acemoney.verify(db, main)[0]
    assert reported_totals(problems, "Assets:Bank:Bank") == (Decimal("0.00"), Decimal("0.01"))
    assert reported_totals(problems, "Expenses:Food") == (Decimal("0.00"), Decimal("-0.01"))


def test_one_cent_change_when_total_gains_a_digit(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="99999999999999999999999999.99"><TransactionID ID="1"/><TransactionType Type="1"/>
<AccountID ID="1"/><CategoryID ID="2"/></T>
<T Date="2030-01-03" Amount="0.02"><TransactionID ID="2"/><TransactionType Type="1"/>
<AccountID ID="1"/><CategoryID ID="2"/></T>
''')
    db, main = convert(tmp_path, xml, expected=2)
    year = tmp_path / "history" / "2030.beancount"
    text = year.read_text()
    assert "Assets:Bank:Bank  99999999999999999999999999.99 USD" in text
    assert acemoney.verify(db, main)[0] == []
    assert text.count("0.02 USD") == 2
    year.write_text(text.replace("0.02 USD", "0.01 USD"))
    problems = acemoney.verify(db, main)[0]
    assert reported_totals(problems, "Assets:Bank:Bank") == (
        Decimal("100000000000000000000000000.00"), Decimal("100000000000000000000000000.01"))
    assert reported_totals(problems, "Expenses:Food") == (
        Decimal("-100000000000000000000000000.00"), Decimal("-100000000000000000000000000.01"))


def test_split_remainder_when_intermediate_total_gains_a_digit(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="99999999999999999999999999.99"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/>
<SplitList>
<SplitItem Amount="-0.02"><CategoryID ID="2"/></SplitItem>
<SplitItem Amount="99999999999999999999999999.99"><CategoryID ID="1"/></SplitItem>
</SplitList></T>
''')
    db, main = convert(tmp_path, xml, expected=1)
    text = (tmp_path / "history" / "2030.beancount").read_text()
    assert "Equity:Import-Discrepancy  -0.02 USD" in text
    assert acemoney.verify(db, main)[0] == []


def test_exact_transfers_and_splits(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="100000000000000.01" TransferAmount="100000000000000.00">
<TransactionID ID="1"/><TransactionType Type="3"/><AccountID ID="1"/><AccountID ID="2"/></T>
<T Date="2030-01-03" Amount="-200000000000000.02"><TransactionID ID="2"/><TransactionType Type="2"/><AccountID ID="2"/>
<SplitList>
<SplitItem Amount="-100000000000000.00" TransferAmount="-100000000000000.01"><AccountID ID="3"/></SplitItem>
<SplitItem Amount="-100000000000000.01"><CategoryID ID="2"/></SplitItem>
</SplitList></T>
<T Date="2030-01-04" Amount="-1.00"><TransactionID ID="3"/><TransactionType Type="2"/><AccountID ID="1"/></T>
''')
    db, main = convert(tmp_path, xml, expected=3)
    text = (tmp_path / "history" / "2030.beancount").read_text()
    assert "Assets:Bank:Bank  -100000000000000.01 USD" in text
    assert "Assets:Investments:Broker  100000000000000.01 USD" in text
    assert "Equity:Import-Discrepancy  0.01 USD" in text
    assert text.count("Equity:Import-Discrepancy") == 1
    assert "Expenses:Food  100000000000000.01 USD" in text
    assert "Expenses:Uncategorized  1.00 USD" in text
    assert acemoney.verify(db, main)[0] == []


def test_exact_initial_balance_dividend_and_shares(tmp_path):
    xml = XML_TEMPLATE.format(initial="-100000000000000.01", transactions='''
<T Date="2030-01-02" Amount="100000000000000.00"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/>
<InvestmentTransaction Count="3" Dividend="100000000000000.01">
<InvestmentTransactionType Type="4"/><InvestmentID ID="1"/></InvestmentTransaction></T>
<T Date="2030-01-03" Amount="0"><TransactionID ID="2"/><TransactionType Type="1"/><AccountID ID="3"/>
<InvestmentTransaction Count="100000000000000.001"><InvestmentTransactionType Type="5"/><InvestmentID ID="1"/></InvestmentTransaction></T>
<T Date="2030-01-04" Amount="0"><TransactionID ID="3"/><TransactionType Type="2"/><AccountID ID="3"/>
<InvestmentTransaction Count="100000000000000"><InvestmentTransactionType Type="6"/><InvestmentID ID="1"/></InvestmentTransaction></T>
''')
    # A repeating per-share price needs bounded division, even with a small caller context.
    with localcontext(prec=6) as ctx:
        ctx.clear_flags()
        db, main = convert(tmp_path, xml, expected=4)
        text = (tmp_path / "history" / "2030.beancount").read_text()
        assert "Assets:Bank:Bank  -100000000000000.01 USD" in text
        assert "3.00 ACM @@ 0.01 USD" in text
        assert "Income:Investment-Income:Dividends  -100000000000000.01 USD" in text
        assert "Assets:Investments:Broker:ACM  100000000000000.001 ACM" in text
        assert acemoney.verify(db, main)[0] == []
        assert getcontext() is ctx and ctx.prec == 6
        assert not any(ctx.flags.values())


def test_transfer_with_more_than_28_digits(tmp_path):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="100000000000000000000000000.01"><TransactionID ID="1"/><TransactionType Type="3"/>
<AccountID ID="1"/><AccountID ID="2"/></T>
''')
    db, main = convert(tmp_path, xml, expected=1)
    text = (tmp_path / "history" / "2030.beancount").read_text()
    assert "Assets:Bank:Bank  -100000000000000000000000000.01 USD" in text
    assert "Liabilities:Cards:Card-and-Co  100000000000000000000000000.01 USD" in text
    assert "Import-Discrepancy" not in text
    assert acemoney.verify(db, main)[0] == []


@pytest.mark.parametrize("whole", ["100000000000000000000000000", "1" + "0" * 251], ids=["29-digits", "lexer-limit"])
def test_balanced_edit_with_wider_amounts_than_xml(tmp_path, whole):
    xml = XML_TEMPLATE.format(initial="0", transactions='''
<T Date="2030-01-02" Amount="1.00"><TransactionID ID="1"/><TransactionType Type="3"/>
<AccountID ID="1"/><AccountID ID="2"/></T>
''')
    db, main = convert(tmp_path, xml, expected=1)
    assert acemoney.verify(db, main)[0] == []

    # Append to the original transfer, preserving its ace_id and overall balance.
    year = tmp_path / "history" / "2030.beancount"
    with year.open("a") as ledger:
        ledger.write(f"""  Assets:Bank:Bank  -{whole}.01 USD
  Assets:Bank:Bank   {whole}.00 USD
  Liabilities:Cards:Card-and-Co  -{whole}.09 USD
  Liabilities:Cards:Card-and-Co   {whole}.10 USD
""")
    problems, _, count = acemoney.verify(db, main)
    assert count == 1

    def check(problems):
        assert len(problems) == 2
        assert reported_totals(problems, "Assets:Bank:Bank") == (Decimal("-1.01"), Decimal("-1.00"))
        assert reported_totals(problems, "Liabilities:Cards:Card-and-Co") == (Decimal("1.01"), Decimal("1.00"))

    check(problems)

    # Another reader may have cached the same file at default precision.
    # Force the cache even for this small fixture.
    cache_file = loader.get_cache_filename(loader.PICKLE_CACHE_FILENAME, str(main))
    cached_load = loader.pickle_cache_function(lambda _: cache_file, 0, loader.load_file)
    with localcontext(prec=28):
        cached_load(str(main))
    assert Path(cache_file).is_file()
    check(acemoney.verify(db, main)[0])


@pytest.mark.parametrize("invalid", ["not-a-number", "NaN", "Infinity", "1__0", "1e1000000", "1e-1000000"])
def test_invalid_amount_rejected_at_import(tmp_path, invalid):
    with pytest.raises(ValueError, match="Amount"):
        load(tmp_path, XML.replace('Amount="100"', f'Amount="{invalid}"'))


LONGEST = "1" + "0" * 251 + ".01"  # 255 characters
DEPOSIT = '''
<T Date="2030-01-02" Amount="{}"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/>{}</T>
'''
REMAINDER = '''<SplitList><SplitItem Amount="0.{}1"><CategoryID ID="2"/></SplitItem></SplitList>'''.format("0" * 200)


@pytest.mark.parametrize("transactions", [DEPOSIT.format("1e300", ""), DEPOSIT.format(LONGEST, REMAINDER)], ids=["amount", "split-remainder"])
def test_amount_too_long_for_beancount_changes_no_file(tmp_path, transactions):
    db, _ = convert(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.*") if p.is_file() and p.suffix != ".xml"}
    db = load(tmp_path, XML_TEMPLATE.format(initial="0", transactions=transactions))
    with pytest.raises(ValueError, match="255 characters"):
        acemoney.write(db, tmp_path)
    assert before == {p: p.read_bytes() for p in before}


def test_longest_amount_beancount_reads(tmp_path):
    db, main = convert(tmp_path, XML_TEMPLATE.format(initial="0", transactions=DEPOSIT.format(LONGEST, "")), expected=1)
    assert f"  {LONGEST} USD" in (tmp_path / "history" / "2030.beancount").read_text()
    assert acemoney.verify(db, main)[0] == []


@pytest.mark.parametrize(("exported", "entered"), [
    ("-9.369999999999999", "-9.37"), ("74.59999999999999", "74.60"), ("8.630000000000001", "8.63"), ("0.1000000000000000", "0.10"),
    ("12.34567891", "12.34567891"), ("1.23456789012345", "1.23456789012345"),  # real fractions
    ("90071992547409.91", "90071992547409.91"), ("99999999999999999999.999", "99999999999999999999.999"),  # a float would lose these
])
def test_floating_point_noise_is_removed(tmp_path, exported, entered):
    xml = XML_TEMPLATE.format(initial="0", transactions=f'''<T Date="2030-01-02" Amount="{exported}"><TransactionID ID="1"/>
<TransactionType Type="1"/><AccountID ID="1"/><CategoryID ID="1"/></T>''')
    db, main = convert(tmp_path, xml, expected=1)
    assert f"Assets:Bank:Bank  {entered} USD" in (tmp_path / "history" / "2030.beancount").read_text()
    assert acemoney.verify(db, main)[0] == []
