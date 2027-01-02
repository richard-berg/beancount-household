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


def test_account_coverage_after_partial_refresh(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    accounts = [
        {"id": key, "currency": "USD", "balance": "0", "balance-date": 10, "transactions": [{"posted": 3}]} for key in ("a", "b", "c")
    ]
    (first / "accounts.json").write_text(json.dumps({"accounts": accounts}))
    feeds.index_capture(tmp_path, first, 11, 1)
    accounts.pop()
    accounts[0]["transactions"] = []
    accounts[1]["currency"] = ""
    (second / "accounts.json").write_text(json.dumps({"accounts": accounts}))
    with pytest.raises(feeds.Problem):
        feeds.index_capture(tmp_path, second, 12, 2)
    values = json.loads((tmp_path / "coverage.json").read_bytes())["accounts"].values()
    assert sorted(row["last_capture"] for row in values) == [11, 11, 12]
    assert all(row["last_activity"] == 3 for row in values)
    assert sorted(row["issues"] for row in values) == [[], ["missing"], ["missing currency"]]
    assert json.loads((tmp_path / "last-complete.json").read_bytes())["time"] == 11


def test_request_budget_survives_interruption(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "vault", lambda k: feeds.BRIDGE.replace("//", f"//acme:{secrets.token_hex(8)}@") + "/simplefin")

    def interrupt(*args):
        raise TimeoutError

    monkeypatch.setattr(feeds, "request", interrupt)
    for i in range(9):
        run = tmp_path / str(i)
        run.mkdir()
        with pytest.raises(TimeoutError if i < 8 else feeds.Problem):
            feeds.simplefin(tmp_path, run)
    assert not (tmp_path / "last-complete.json").exists()


def test_bridge_errlist_does_not_advance_accounts(tmp_path):
    raw = {"accounts": [{"id": "a", "balance-date": 1, "balance": "0", "currency": "USD"}], "errlist": ["private"]}
    (tmp_path / "accounts.json").write_text(json.dumps(raw))
    with pytest.raises(feeds.Problem, match="Incomplete"):
        feeds.index_capture(tmp_path, tmp_path, 10, 1)
    stats = json.loads((tmp_path / "coverage.json").read_bytes())
    assert stats["provider_error"]
    assert all("last_capture" not in row for row in stats["accounts"].values())
    assert "private" not in json.dumps(stats)


def test_expired_access_get_keeps_credentials_private(monkeypatch):
    from io import BytesIO

    class Revoked:
        def open(self, req, timeout):
            raise feeds.HTTPError(req.full_url, 403, "Forbidden", {}, BytesIO(b"private"))

    monkeypatch.setattr(feeds, "build_opener", lambda handler: Revoked())
    req = feeds.bridge_url(feeds.BRIDGE.replace("//", f"//acme:{secrets.token_hex(8)}@") + "/simplefin")
    with pytest.raises(feeds.Problem, match="revoked") as failure:
        feeds.request(req, True)
    assert "private" not in str(failure.value)


def test_cash_preview_deduplicates_replay_and_holds_pending(tmp_path):
    from beancount_household.feed_preview import collect, digest, preview
    from beancount_household.ledger_edit import Ledger

    home = Home(tmp_path)
    key = digest("acme")
    config = tmp_path / "route.toml"
    config.write_text(f'[[source]]\nkey="{key}"\naccount="Assets:Bank:Checking"\nrole="preview"\n')
    row = {"id": "1", "amount": "1.00", "description": "Acme", "posted": 1893542400}
    tx = [row, dict(row, id="2"), dict(row, id="3", pending=True)]
    path = tmp_path / "capture.json"
    body = {"accounts": [{"id": "acme", "currency": "USD", "transactions": tx}]}
    path.write_text(json.dumps(body))
    assert preview(config, Ledger(tmp_path / "main.beancount"), [path, path]) == {"pending": 1, "unmatched": 2}
    assert home.text() == ""
    later = tmp_path / "later.json"
    tx[-1]["pending"] = False
    later.write_text(json.dumps(body))
    rows, pending = collect([path, later], {key: "Acme"})
    assert (len(rows), pending) == (3, 0)
    row["amount"] = "3"
    later.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="changed"):
        collect([path, later], {key: "Acme"})


def test_two_investment_accounts_missing_security(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "vault", lambda k: "test")
    holdings = {
        "accounts": [{"account_id": k, "type": "investment"} for k in ("a", "b")],
        "holdings": [{"account_id": "a", "security_id": "fund"}],
        "securities": [],
    }
    monkeypatch.setattr(feeds, "plaid", lambda *args, **kw: json.dumps(holdings).encode())
    with pytest.raises(feeds.Problem, match="security"):
        feeds.investments(tmp_path)
    assert (tmp_path / "holdings.json").exists()
    assert not (tmp_path / "activity-0.json").exists()
