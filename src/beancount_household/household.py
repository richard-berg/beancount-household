"""Read the businesses and label definitions beside a household's ledger."""

import dataclasses
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from beancount.core import account


@dataclass(frozen=True)
class Business:
    name: str
    owner: str


@dataclass(frozen=True)
class Label:
    on: tuple[str, ...]
    type: str


@dataclass(frozen=True)
class Parts:
    """What an entry of one type, such as a paycheck, must have before it counts as complete."""

    when: tuple[str, ...]  # applies to entries that use one of these accounts, or an account under one
    payee: re.Pattern | None  # and whose payee matches this
    accounts: tuple[str, ...]  # needs each of these accounts, or an account under it
    label: str | None  # and this label, unless the entry was split by hand in AceMoney


@dataclass(frozen=True)
class Household:
    businesses: dict[str, Business]
    labels: dict[str, Label]
    parts: dict[str, Parts] = dataclasses.field(default_factory=dict)
    statements: tuple[str, ...] = ()  # accounts whose provider reports a balance; empty turns the proof check off
    owed_account: str | None = None  # where `due shared` puts what others owe


class SettingsError(ValueError):
    """A problem reading or validating a household settings file."""


PLACES = ("account", "commodity", "transaction", "posting")
TYPES = ("text", "date", "amount", "number", "yes/no", "account", "business")
BUILTIN_LABELS = {
    "name": Label(("account", "commodity"), "text"),
    "number": Label(("account", "transaction"), "text"),
    "note": Label(("account",), "text"),
    "memo": Label(("posting",), "text"),
    "owner": Label(("account", "transaction", "posting"), "text"),
    "ace_id": Label(("transaction", "posting"), "text"),
    "paystub": Label(("transaction",), "text"),
    "bank_id": Label(("transaction", "posting"), "text"),
    "bank_date": Label(("posting",), "date"),
    "bank_text": Label(("posting",), "text"),
    "accepted": Label(("transaction",), "text"),
    "estimated": Label(("transaction",), "text"),
    "renews": Label(("account",), "date"),
    "annual_fee": Label(("account",), "amount"),
    "tax_line": Label(("account",), "text"),
    "loan_rate": Label(("account",), "number"),
    "loan_payment": Label(("account",), "amount"),
    "loan_waiting": Label(("account",), "account"),
    "loan_interest": Label(("account",), "account"),
    "loan_escrow": Label(("account",), "account"),
    "business": Label(("transaction", "posting"), "business"),
    "purpose": Label(("transaction", "posting"), "text"),
    "receipt": Label(("transaction", "posting"), "text"),
    "client": Label(("transaction", "posting"), "text"),
    "added": Label(("transaction", "posting"), "date"),
    "from": Label(("transaction", "posting"), "text"),
}


def reserved(key: str) -> bool:
    return key in ("filename", "lineno") or key.startswith("__")


def _table(value, section: str, fields: tuple[str, ...] | None = None) -> dict:
    if not isinstance(value, dict):
        raise TypeError(f"{section} must be a table")
    if fields is not None:
        for key in value:
            if key not in fields:
                raise ValueError(f"{section}: unknown field {key!r}")
        for key in fields:
            if key not in value:
                raise ValueError(f"{section}: missing {key!r}")
    return value


def _business(key: str, value) -> Business:
    section = f"businesses.{key}"
    if key == "none" or not re.fullmatch("[a-z]+(?:-[a-z]+)*", key):
        raise ValueError(f"{section}: use lowercase words joined by hyphens ('none' is reserved)")
    fields = _table(value, section, ("name", "owner"))
    for field, text in fields.items():
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{section}.{field} must be nonblank text")
    return Business(fields["name"], fields["owner"])


def _label(key: str, value) -> Label:
    section = f"labels.{key}"
    if key in BUILTIN_LABELS:
        raise ValueError(f"{section}: cannot replace a built-in label")
    if reserved(key) or not re.fullmatch("[a-z][A-Za-z0-9_-]+", key):
        raise ValueError(f"{section}: use a valid, non-reserved Beancount label")
    fields = _table(value, section, ("on", "type"))
    on, kind = fields["on"], fields["type"]
    if not isinstance(on, list) or not on or any(place not in PLACES for place in on):
        raise ValueError(f"{section}.on must be a nonempty list of places from {', '.join(PLACES)}")
    if kind not in TYPES:
        raise ValueError(f"{section}.type must be one of {', '.join(TYPES)}")
    return Label(tuple(on), kind)


def _texts(value, section: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or any(not isinstance(v, str) or not v.strip() for v in value):
        raise ValueError(f"{section} must be a nonempty list of text")
    return tuple(value)


def _parts(key: str, value, labels: dict[str, Label]) -> Parts:
    section = f"parts.{key}"
    fields = _table(value, section)
    for name in fields:
        if name not in ("when", "payee", "accounts", "label"):
            raise ValueError(f"{section}: unknown field {name!r}")
    if not {"when", "payee"} & set(fields):
        raise ValueError(f"{section}: needs 'when' or 'payee', to say which entries it covers")
    pattern, label = fields.get("payee"), fields.get("label")
    if pattern is not None:
        try:
            pattern = re.compile(pattern, re.IGNORECASE)
        except (re.error, TypeError) as error:
            raise ValueError(f"{section}.payee isn't a valid pattern: {error}") from error
    if label is not None and label not in labels:
        raise ValueError(f"{section}.label: unknown label {label!r}")
    return Parts(_texts(fields["when"], f"{section}.when") if "when" in fields else (), pattern,
                 _texts(fields["accounts"], f"{section}.accounts") if "accounts" in fields else (), label)


def _parse(settings: dict) -> Household:
    for section in settings:
        if section not in ("businesses", "labels", "parts", "statements", "owed_account"):
            raise ValueError(f"unknown section {section!r}")
    owed = settings.get("owed_account")
    if owed is not None and not (isinstance(owed, str) and owed.startswith("Assets:") and account.is_valid(owed)):
        raise ValueError("owed_account must be an account under Assets:, such as \"Assets:Owed\"")
    businesses = _table(settings.get("businesses", {}), "businesses")
    labels = _table(settings.get("labels", {}), "labels")
    known = BUILTIN_LABELS | {key: _label(key, value) for key, value in labels.items()}
    return Household(
        {key: _business(key, value) for key, value in businesses.items()},
        known,
        {key: _parts(key, value, known) for key, value in _table(settings.get("parts", {}), "parts").items()},
        _texts(settings["statements"], "statements") if "statements" in settings else (),
        owed,
    )


def load(ledger: str | Path, settings_file: str | Path | None = None) -> Household:
    """Only the implicit household.toml beside the main ledger may be absent."""
    path = Path(settings_file) if settings_file is not None else Path(ledger).with_name("household.toml")
    try:
        with path.open("rb") as config:
            return _parse(tomllib.load(config))
    except FileNotFoundError as error:
        if settings_file is None:
            return _parse({})
        raise SettingsError(f"{path}: settings file not found") from error
    except (OSError, ValueError, TypeError) as error:
        raise SettingsError(f"{path}: {error}") from error
