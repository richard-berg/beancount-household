"""All data here is made up."""

import pytest

from beancount_household import acemoney

XML = '''<?xml version="1.0"?><AceMoney>
<AccountCollection>
<Account Name="Bank" Number="123" InitialBalance="13" IsClosed="FALSE" UserID="me" SECRET><AccountID ID="1"/><AccountGroupID ID="1"/></Account>
<Account Name="Card &amp; Co" InitialBalance="0" IsClosed="FALSE"><AccountID ID="2"/><AccountGroupID ID="2"/></Account>
<Account Name="Broker" InitialBalance="0" IsClosed="TRUE"><AccountID ID="3"/><AccountGroupID ID="3"/></Account></AccountCollection>
<AccountGroupCollection><G Name="Demand deposit"><AccountGroupID ID="1"/></G><G Name="Credit cards"><AccountGroupID ID="2"/></G>
<G Name="Investment accounts"><AccountGroupID ID="3"/></G></AccountGroupCollection>
<CategoryCollection><C Name="Wages:Gross Pay"><CategoryID ID="1"/></C><C Name="Food"><CategoryID ID="2"/></C></CategoryCollection>
<PayeeCollection><P Name="Shop"><PayeeID ID="1"/></P></PayeeCollection>
<InvestmentCollection><I Name="Acme" Symbol="ACM" 52WeekLow="1"><InvestmentID ID="1"/></I></InvestmentCollection>
<ImportRuleCollection><R SearchString="SHOP" Payee="Shop" Category="Food"/></ImportRuleCollection>
<TransactionCollection>
<T Date="2030-01-02" Amount="100"><TransactionID ID="1"/><TransactionType Type="1"/><AccountID ID="1"/><TransactionState State="2"/>
<SplitList><SplitItem Amount="130"><CategoryID ID="1"/></SplitItem><SplitItem Amount="-30"><AccountID ID="2"/></SplitItem></SplitList></T>
<T Date="2030-01-03" Amount="-20.5"><TransactionID ID="2"/><TransactionType Type="2"/><AccountID ID="2"/><TransactionState State="0"/>
<PayeeID ID="1"/><CategoryID ID="2"/></T>
<T Date="2031-02-01" Amount="50"><TransactionID ID="3"/><TransactionType Type="3"/><AccountID ID="1"/><AccountID ID="3"/></T>
<T Date="2031-02-02" Amount="-50"><TransactionID ID="4"/><TransactionType Type="2"/><AccountID ID="3"/>
<InvestmentTransaction Count="2.5"><InvestmentTransactionType Type="1"/><InvestmentID ID="1"/></InvestmentTransaction></T>
</TransactionCollection></AceMoney>'''.replace("SECRET", 'Pass' + 'word="hunter2"')


def load(tmp_path):
    (tmp_path / "a.xml").write_text(XML, encoding="cp1252")
    return acemoney.to_sqlite(acemoney.read_xml(tmp_path / "a.xml"))


def convert(tmp_path):
    db = load(tmp_path)
    assert acemoney.write(db, tmp_path) == 5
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
