"""All data here is made up."""

import gzip

import pytest
from test_acemoney import XML, convert

from beancount_household import acemoney, acemoney_sanitize, cli

SECRET = "hunter2"
EXTRA = XML.replace('UserID="me"', 'UserID="me" WebPIN="8642" BankURL="https://bank.example" Zebra="stripes"').replace(
    "</AceMoney>", '<OnlineCollection><Bank Login="me2" Key="k-123"/><BankPassword Value="opensesame"/></OnlineCollection></AceMoney>')


def export(tmp_path, xml=EXTRA):
    path = tmp_path / "export.xml"
    path.write_text(xml, encoding="cp1252", newline="\n")
    return path


def test_copy_has_no_logins_and_converts_to_the_same_data(tmp_path, capsys):
    raw, copy = export(tmp_path), tmp_path / "copy.xml.gz"
    assert cli.main(["sanitize-acemoney", str(raw), str(copy)]) == 0
    text = gzip.decompress(copy.read_bytes()).decode("cp1252")
    out = "".join(capsys.readouterr())
    for gone in (SECRET, "UserID", "8642", "bank.example", "stripes", "me2", "k-123", "opensesame"):
        assert gone not in text and (gone == "UserID" or gone not in out)
    assert 'Number="123"' in text and "Card &amp; Co" in text
    assert "Account Password 1" in out and "Account Zebra 1" in out and "OnlineCollection element 1" in out

    db, main = convert(tmp_path, EXTRA)
    assert acemoney.verify(db, main)[0] == []
    assert cli.main(["verify-acemoney", str(copy), str(main)]) == 0


def test_copy_is_repeatable_and_has_nothing_left_to_remove(tmp_path):
    raw, one, two = export(tmp_path), tmp_path / "one.xml.gz", tmp_path / "two.xml.gz"
    assert acemoney_sanitize.write(raw, one)
    assert not acemoney_sanitize.write(one, two)
    assert one.read_bytes() == two.read_bytes()


def test_keeps_prices_and_commissions(tmp_path):
    raw = export(tmp_path, EXTRA.replace('<InvestmentID ID="1"/></I>',
        '<InvestmentID ID="1"/><PriceList><InvestmentPrice Date="2030-01-05" Price="19.5" 52WeekLow="1"/></PriceList></I>')
        .replace('Count="2.5"', 'Count="2.5" Price="19.6" Commission="1"'))
    acemoney_sanitize.write(raw, tmp_path / "copy.xml")
    root = acemoney.read_xml(tmp_path / "copy.xml")
    assert root.find(".//InvestmentPrice").attrib == {"Date": "2030-01-05", "Price": "19.5"}
    assert root.find(".//InvestmentTransaction").attrib == {"Count": "2.5", "Price": "19.6", "Commission": "1"}


def test_unusual_characters_survive(tmp_path):
    raw = export(tmp_path, XML.replace('Name="Shop"', 'Name="Café – “A &amp; B” &lt;1&gt; &#10; &#9731;"'))
    copy = tmp_path / "copy.xml"
    acemoney_sanitize.write(raw, copy)
    names = [acemoney.read_xml(p).find("PayeeCollection")[0].get("Name") for p in (raw, copy)]
    assert names[0] == names[1] == "Café – “A & B” <1> \n ☃"


@pytest.mark.parametrize(("old", "new", "where"), [
    ('Date="2030-01-03"', 'Date="2030-01-03" Comment="my password is hunter2"', "TransactionID 2 2030-01-03: Comment looks"),
    ('SplitItem Amount="130"', 'SplitItem Amount="130" Comment="Login: me, hunter2"', "TransactionID 1 2030-01-02: Comment looks"),
    ('Number="123"', 'Number="123" Comment="Security answer: Rex"', "AccountID 1: Comment looks like it holds a login"),
    ('Number="123"', 'Number="123" Comment="PIN = 97531"', "AccountID 1: Comment looks like it holds a login"),
    ('Name="Shop"', 'Name="Shop pwd=hunter2"', "PayeeID 1: Name looks"),
])
def test_refuses_logins_in_kept_text_without_showing_them(tmp_path, capsys, old, new, where):
    raw, copy = export(tmp_path, EXTRA.replace(old, new)), tmp_path / "copy.xml.gz"
    assert cli.main(["sanitize-acemoney", str(raw), str(copy)]) == 1
    out = "".join(capsys.readouterr())
    assert where in out and not copy.exists()
    assert all(s not in out for s in (SECRET, "Rex", "97531"))


@pytest.mark.parametrize("invalid", ["2030-02-30", "Login: Acme"])
@pytest.mark.parametrize("force", [False, True])
def test_invalid_transaction_date_leaves_copy_untouched(tmp_path, capsys, invalid, force):
    raw = export(tmp_path, EXTRA.replace('Date="2030-01-03"', f'Date="{invalid}"'))
    copy = tmp_path / "copy.xml.gz"
    args = ["sanitize-acemoney", str(raw), str(copy)]
    if force:
        copy.write_bytes(b"Acme previous copy\r\n")
        args.append("--force")

    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    assert "PROBLEM" in err and "transaction 2" in err and "Date" in err
    assert invalid not in out + err
    if force:
        assert copy.read_bytes() == b"Acme previous copy\r\n"
    else:
        assert not copy.exists()


def test_invalid_date_in_a_later_collection_is_not_shown(tmp_path):
    # The sanitizer checks every collection for logins.
    xml = EXTRA.replace("<TransactionCollection>", "<TransactionCollection/><TransactionCollection>")
    raw = export(tmp_path, xml.replace('Date="2030-01-03"', 'Date="Login: Acme"'))
    with pytest.raises(acemoney_sanitize.SanitizeError) as exc:
        acemoney_sanitize.sanitize(raw)
    assert "Login: Acme" not in str(exc.value)
    assert "transaction 2" in str(exc.value) and "Date" in str(exc.value)


def test_ordinary_text_is_not_mistaken_for_a_login(tmp_path):
    raw = export(tmp_path, XML.replace('Name="Shop"', 'Name="Secret Garden, pin cushions, hunter22"'))
    acemoney_sanitize.write(raw, tmp_path / "copy.xml")


def test_never_replaces_the_export_or_an_existing_copy(tmp_path, capsys):
    raw, copy = export(tmp_path), tmp_path / "copy.xml"
    before = raw.read_bytes()
    assert cli.main(["sanitize-acemoney", str(raw), str(raw), "--force"]) == 1
    assert raw.read_bytes() == before
    copy.write_text("mine")
    assert cli.main(["sanitize-acemoney", str(raw), str(copy)]) == 1
    assert copy.read_text() == "mine" and "--force" in capsys.readouterr().err
    assert cli.main(["sanitize-acemoney", str(raw), str(copy), "--force"]) == 0
    assert copy.read_text(encoding="cp1252").startswith("<?xml")


def test_refuses_a_copy_that_would_convert_differently(tmp_path, monkeypatch):
    fields = {**acemoney_sanitize.KEEP, "PayeeCollection": ((), {})}
    monkeypatch.setattr(acemoney_sanitize, "KEEP", fields)
    with pytest.raises(acemoney_sanitize.SanitizeError, match="same data"):
        acemoney_sanitize.write(export(tmp_path), tmp_path / "copy.xml")
    assert not (tmp_path / "copy.xml").exists()
