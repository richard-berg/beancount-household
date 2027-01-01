import json
import secrets

import pytest
from test_bank_import import Home, qfx

from beancount_household import feeds, inbox


def test_capture_keeps_last_good_and_raw(tmp_path, monkeypatch, capsys):
    password = secrets.token_hex(8)
    monkeypatch.setattr(feeds, "vault", lambda k: feeds.BRIDGE.replace("//", f"//acme:{password}@") + "/simplefin")
    response = {
        "accounts": [
            {"id": "acme", "currency": "USD", "balance": "0", "balance-date": 1, "transactions": []},
            {"id": "card", "currency": "USD", "balance": "0", "balance-date": 2},
        ]
    }

    def fake(req, retry):
        assert retry and "start-date=" in req.full_url and password not in req.full_url
        assert req.get_header("Authorization").startswith("Basic ")
        return json.dumps(response).encode()

    monkeypatch.setattr(feeds, "request", fake)
    for name in ("first", "partial", "error"):
        (tmp_path / name).mkdir()
    feeds.simplefin(tmp_path, tmp_path / "first")
    checkpoint = tmp_path / "last-complete.json"
    original = checkpoint.read_bytes()
    response["accounts"].pop()
    with pytest.raises(feeds.Problem):
        feeds.simplefin(tmp_path, tmp_path / "partial")
    assert json.loads((tmp_path / "partial/accounts.json").read_bytes()) == response
    response["errors"] = ["private"]
    with pytest.raises(feeds.Problem):
        feeds.simplefin(tmp_path, tmp_path / "error")
    assert checkpoint.read_bytes() == original
    output = capsys.readouterr().out
    assert "missing" in output and password not in output and "private" not in output


@pytest.mark.parametrize(
    "url",
    [
        "http://bridge.simplefin.org/simplefin/claim/demo",
        "https://example.org/simplefin/claim/demo",
        "https://bridge.simplefin.org@acme.invalid/simplefin/claim/demo",
    ],
)
def test_reject_foreign_claim(url):
    with pytest.raises(feeds.Problem):
        feeds.bridge_url(url, True)


def test_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "vault", lambda k: "private")
    duplicate = False

    def fake(endpoint, **args):
        if endpoint.endswith("holdings/get"):
            return b'{"accounts":[{"account_id":"a","type":"investment"}],"holdings":[],"securities":[]}'
        offset = args["options"]["offset"]
        return json.dumps(
            {
                "total_investment_transactions": 2,
                "investment_transactions": [{"investment_transaction_id": str(0 if duplicate else offset), "account_id": "a"}],
            }
        ).encode()

    monkeypatch.setattr(feeds, "plaid", fake)
    feeds.investments(tmp_path)
    assert len(list(tmp_path.glob("activity*"))) == 2
    duplicate = True
    with pytest.raises(feeds.Problem, match="Overlapping"):
        feeds.investments(tmp_path)


def test_inbox(tmp_path):
    home = Home(tmp_path)
    home.config(("Assets:Bank:Checking", "*.qfx"))
    path = tmp_path / "import.toml"
    assert inbox.scan(path)
    body = qfx([("20300101", "-1", "a", "Acme")])
    home.file("one.qfx", body)
    assert not inbox.scan(path)
    assert not inbox.scan(path)
    assert home.text() == ""
    home.file("duplicate.qfx", body)
    home.file("unknown.csv", "unknown")
    home.file("two.part", "")
    problems = inbox.scan(path)
    assert len(problems) == 3
    assert home.text() == ""


def test_read_retry_bounded_but_claim_once(monkeypatch):
    attempts = []

    class Offline:
        def open(self, req, timeout):
            attempts.append(timeout)
            raise feeds.URLError("unavailable")

    monkeypatch.setattr(feeds, "build_opener", lambda handler: Offline())
    monkeypatch.setattr(feeds.time, "sleep", lambda delay: None)
    req = feeds.bridge_url(feeds.BRIDGE + "/simplefin/claim/demo", True)
    with pytest.raises(feeds.Problem):
        feeds.request(req)
    assert len(attempts) == 1
    with pytest.raises(feeds.Problem):
        feeds.request(feeds.Request(feeds.BRIDGE), True)
    assert len(attempts) == 4


def test_partial_page_never_completes(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "vault", lambda key: "demo")
    pages = iter(
        [
            b'{"accounts":[{"type":"investment","account_id":"a"}],"holdings":[],"securities":[]}',
            b'{"total_investment_transactions":1,"investment_transactions":[]}',
        ]
    )
    monkeypatch.setattr(feeds, "plaid", lambda *args, **kwargs: next(pages))
    with pytest.raises(feeds.Problem, match="Incomplete"):
        feeds.investments(tmp_path)
    assert (tmp_path / "activity-0.json").exists()


def test_beta_bridge_keeps_provider_host():
    origin = "https://beta-bridge.simplefin.org"
    claim = feeds.bridge_url(origin + "/simplefin/claim/demo", True)
    assert claim.full_url == origin + "/simplefin/claim/demo"
    assert claim.get_method() == "POST"
    password = secrets.token_hex(8)
    req = feeds.bridge_url(origin.replace("//", f"//acme:{password}@") + "/simplefin")
    assert req.full_url == origin + "/simplefin/accounts"
    assert req.get_header("Authorization").startswith("Basic ")
    with pytest.raises(feeds.Problem):
        feeds.bridge_url(origin + ".invalid/simplefin/claim/demo", True)


def test_identify_client_on_claim_and_capture():
    for req in (
        feeds.bridge_url(feeds.BRIDGE + "/simplefin/claim/demo", True),
        feeds.bridge_url(feeds.BRIDGE.replace("//", f"//acme:{secrets.token_hex(8)}@") + "/simplefin"),
    ):
        assert req.get_header("User-agent").startswith("BeancountHousehold/")


@pytest.mark.parametrize(("body", "message"), [(b"error code: 1010", "Cloudflare"), (b"denied", "fresh setup token")])
def test_claim_refusal(monkeypatch, body, message):
    from io import BytesIO

    class Denied:
        def open(self, req, timeout):
            raise feeds.HTTPError(req.full_url, 403, "Forbidden", {}, BytesIO(body))

    monkeypatch.setattr(feeds, "build_opener", lambda handler: Denied())
    with pytest.raises(feeds.Problem, match=message) as failure:
        feeds.request(feeds.bridge_url(feeds.BRIDGE + "/simplefin/claim/demo", True))
    assert "demo" not in str(failure.value)


def test_missing_currency_reports_other_accounts_without_advancing(tmp_path, monkeypatch, capsys):
    accounts = [
        {
            "id": "acme",
            "currency": "",
            "balance": "0",
            "balance-date": 1,
            "transactions": [{}],
            "holdings": [{"currency": "", "symbol": ""}],
        },
        {"id": "other", "currency": "USD", "balance": "0", "balance-date": 2, "transactions": []},
    ]
    raw = json.dumps({"accounts": accounts}).encode()
    monkeypatch.setattr(feeds, "vault", lambda key: feeds.BRIDGE.replace("//", f"//acme:{secrets.token_hex(8)}@") + "/simplefin")
    monkeypatch.setattr(feeds, "request", lambda *args: raw)
    with pytest.raises(feeds.Problem, match="currency"):
        feeds.simplefin(tmp_path, tmp_path)
    assert (tmp_path / "accounts.json").read_bytes() == raw
    assert not (tmp_path / "last-complete.json").exists()
    out = capsys.readouterr().out
    assert "balance-date 2" in out and "holdings 1" in out and "missing currency" in out
    assert "acme" not in out
