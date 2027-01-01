"""Read-only feed capture. No ledger, no production Plaid endpoint."""

import argparse
import base64
import ctypes as c
import getpass
import hashlib
import http.client
import json
import os
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BRIDGE = "https://bridge.simplefin.org"
SANDBOX = "https://sandbox.plaid.com"


class Problem(Exception):
    pass


class Credential(c.Structure):
    _fields_ = [
        ("flags", c.c_uint32),
        ("kind", c.c_uint32),
        ("target", c.c_wchar_p),
        ("comment", c.c_void_p),
        ("modified", c.c_uint32 * 2),
        ("size", c.c_uint32),
        ("blob", c.c_void_p),
        ("persist", c.c_uint32),
        ("count", c.c_uint32),
        ("attributes", c.c_void_p),
        ("alias", c.c_void_p),
        ("user", c.c_wchar_p),
    ]


def vault(key: str, value: str | None = None) -> str:
    if sys.platform != "win32":
        raise Problem("Live capture requires Windows Credential Manager")
    api = c.WinDLL("Advapi32", use_last_error=True)
    name = "beancount-household/" + key
    if value is not None:
        encoded = value.encode("utf-16-le")
        buf = c.create_string_buffer(encoded)
        item = Credential(kind=1, target=name, size=len(encoded), blob=c.addressof(buf), persist=2, user="feed")
        if not value or not api.CredWriteW(c.byref(item), 0):
            raise Problem("Credential Manager write failed")
        return value
    ptr = c.POINTER(Credential)()
    if not api.CredReadW(c.c_wchar_p(name), 1, 0, c.byref(ptr)):
        raise Problem("Missing credential. Complete setup first.")
    try:
        return c.string_at(ptr.contents.blob, ptr.contents.size).decode("utf-16-le")
    finally:
        api.CredFree(ptr)


def save(path: Path, raw: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def request(req: Request, retry: bool = False) -> bytes:
    for attempt in range(3 if retry else 1):
        try:
            with build_opener(NoRedirect).open(req, timeout=45) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code == 403 and req.host in {"bridge.simplefin.org", "beta-bridge.simplefin.org"}:
                if b"error code: 1010" in exc.read(128):
                    raise Problem("HTTP 403: Cloudflare rejected the client (1010). Check the request headers.") from None
                if req.get_method() == "POST":
                    raise Problem(
                        "HTTP 403: claim refused. Check for unexpected authorizations and generate a fresh setup token."
                    ) from None
                raise Problem("HTTP 403: check SimpleFIN access and reconnect if revoked.") from None
            if exc.code not in (502, 503, 504):
                raise Problem(f"Provider HTTP {exc.code}. Check access, product and rate limit.") from None
        except (URLError, TimeoutError):
            pass
        if retry and attempt < 2:
            time.sleep(2**attempt)
    raise Problem("Provider unavailable. Retry later.")


def bridge_url(url: str, claim: bool = False) -> Request:
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or u.hostname not in {"bridge.simplefin.org", "beta-bridge.simplefin.org"}
        or u.port not in (443, None)
        or u.query
        or u.fragment
        or "\\" in url
        or not u.path.startswith("/simplefin/")
        and u.path != "/simplefin"
    ):
        raise Problem("Expected a SimpleFIN Bridge URL")
    origin = f"https://{u.hostname}"
    headers = {"User-Agent": "BeancountHousehold/0.1 (+https://github.com/richard-berg/beancount-household)"}
    if claim:
        if not u.path.startswith("/simplefin/claim/") or u.username is not None:
            raise Problem("Invalid claim URL")
        return Request(origin + u.path, data=b"", headers=headers)
    if not u.username or not u.password:
        raise Problem("Invalid access URL")
    auth = base64.b64encode(f"{unquote(u.username)}:{unquote(u.password)}".encode()).decode()
    return Request(origin + u.path.rstrip("/") + "/accounts", headers={**headers, "Authorization": "Basic " + auth})


def report(raw: bytes, expected: set[str]) -> set[str]:
    body = json.loads(raw)
    accounts = body["accounts"]
    seen: set[str] = set()
    issues: set[str] = set()
    for index, a in enumerate(accounts, 1):
        if not isinstance(a, dict) or not isinstance(a.get("id"), str) or not a["id"]:
            print("account", index, "missing or invalid ID")
            issues.add("ID")
            continue
        key = hashlib.sha256(a["id"].encode()).hexdigest()
        problems = []
        if key in seen:
            problems.append("duplicate ID")
        seen.add(key)
        if not isinstance(a.get("currency"), str) or not a["currency"].strip():
            problems.append("missing currency")
        if not isinstance(a.get("balance"), str) or not a["balance"].strip():
            problems.append("invalid balance")
        stamp = a.get("balance-date")
        if type(stamp) is not int:
            problems.append("invalid balance-date")
            stamp = None
        rows = a.get("transactions", [])
        holdings = a.get("holdings", [])
        if not isinstance(rows, list):
            problems.append("invalid transactions")
        if not isinstance(holdings, list) or any(not isinstance(h, dict) for h in holdings):
            problems.append("invalid holdings")
        print(
            key[:12],
            "balance-date",
            stamp,
            "rows",
            len(rows) if isinstance(rows, list) else "?",
            "holdings",
            len(holdings) if isinstance(holdings, list) else "?",
            *problems,
        )
        issues.update(problems)
    if issues:
        raise Problem("Snapshot retained for review. Last complete capture unchanged. Check: " + ", ".join(sorted(issues)))
    for missing in sorted(expected - seen):
        print(missing[:12], "missing")
    if body.get("errors") or body.get("error-messages") or not seen or expected - seen:
        raise Problem("Incomplete response. Check provider connections. Last complete capture unchanged.")
    return seen


def simplefin(root: Path, run: Path) -> None:
    state = root / "last-complete.json"
    previous = json.loads(state.read_bytes()) if state.exists() else {}
    now = int(time.time())
    start = min(now - 30 * 86400, previous.get("time", now) - 7 * 86400)
    req = bridge_url(vault("simplefin"))
    req.full_url += f"?start-date={start}&pending=1"
    raw = request(req, True)
    save(run / "accounts.json", raw)
    keys = report(raw, set(previous.get("accounts", [])))
    save(state, json.dumps({"time": now, "start": start, "accounts": sorted(keys), "run": run.name}).encode())


def plaid(endpoint: str, **args: Any) -> bytes:
    payload = dict(client_id=vault("sandbox-client"), secret=vault("sandbox-secret"), **args)
    return request(
        Request(SANDBOX + endpoint, json.dumps(payload).encode(), {"Content-Type": "application/json"}), endpoint.endswith("/get")
    )


def investments(run: Path) -> None:
    token = vault("sandbox-item")
    raw = plaid("/investments/holdings/get", access_token=token)
    save(run / "holdings.json", raw)
    data = json.loads(raw)
    accounts = {a["account_id"] for a in data["accounts"] if a["type"] == "investment"}
    if not accounts or not isinstance(data["holdings"], list) or not isinstance(data["securities"], list):
        raise Problem("Missing investment holdings coverage")
    end = date.today()
    seen: set[str] = set()
    total = None
    while True:
        offset = len(seen)
        page = plaid(
            "/investments/transactions/get",
            access_token=token,
            start_date=str(end - timedelta(days=729)),
            end_date=str(end),
            options={"offset": offset, "count": 100},
        )
        save(run / f"activity-{offset}.json", page)
        result = json.loads(page)
        count = result["total_investment_transactions"]
        if type(count) is not int or (total is not None and total != count):
            raise Problem("History changed while paging. Retry.")
        total = count
        for row in result["investment_transactions"]:
            key = row["investment_transaction_id"]
            if not key or key in seen or row["account_id"] not in accounts:
                raise Problem("Overlapping page or unknown investment account")
            seen.add(key)
        if len(seen) == total:
            break
        if len(seen) > total or len(seen) == offset:
            raise Problem("Incomplete pagination")
    print(len(accounts), "investment accounts,", len(seen), "transactions. Provisional until history verified.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["claim", "simplefin", "sandbox-setup", "sandbox", "replay"])
    parser.add_argument("path", type=Path, nargs="?")
    args = parser.parse_args()
    try:
        if args.action == "replay":
            if not args.path:
                parser.error("Supply an accounts.json path")
            report(args.path.read_bytes(), set())
        elif args.action in ("claim", "sandbox-setup"):
            if not sys.stdin.isatty():
                raise Problem("Setup needs an interactive terminal")
            if args.action == "claim":
                url = base64.b64decode(getpass.getpass("SimpleFIN setup token: ").strip(), validate=True).decode()
                access = request(bridge_url(url, True)).decode().strip()
                bridge_url(access)
                vault("simplefin", access)
            else:
                vault("sandbox-client", getpass.getpass("Plaid client ID: ").strip())
                vault("sandbox-secret", getpass.getpass("Sandbox secret: ").strip())
                public = json.loads(plaid("/sandbox/public_token/create", institution_id="ins_109508", initial_products=["investments"]))[
                    "public_token"
                ]
                vault("sandbox-item", json.loads(plaid("/item/public_token/exchange", public_token=public))["access_token"])
        else:
            root = Path(os.environ["LOCALAPPDATA"]) / "BeancountHousehold" / args.action
            if any((p / ".git").exists() for p in (root.resolve(), *root.resolve().parents)):
                raise Problem("Capture directory must be outside Git")
            run = root / str(time.time_ns())
            run.mkdir(parents=True)
            if args.action == "simplefin":
                simplefin(root, run)
            else:
                investments(run)
            print(run)
    except Problem as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, OverflowError, http.client.HTTPException):
        print("Capture failed. Check local storage, credentials and provider response format.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
