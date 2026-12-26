"""Read the businesses and label definitions beside a household's ledger."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Business:
    name: str
    owner: str


@dataclass(frozen=True)
class Label:
    on: tuple[str, ...]
    type: str


@dataclass(frozen=True)
class Household:
    businesses: dict[str, Business]
    labels: dict[str, Label]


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
    "ace_id": Label(("transaction",), "text"),
    "paystub": Label(("transaction",), "text"),
    "bank_id": Label(("transaction",), "text"),
    "renews": Label(("account",), "date"),
    "annual_fee": Label(("account",), "amount"),
    "tax_line": Label(("account",), "text"),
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


def _parse(settings: dict) -> Household:
    for section in settings:
        if section not in ("businesses", "labels"):
            raise ValueError(f"unknown section {section!r}")
    businesses = _table(settings.get("businesses", {}), "businesses")
    labels = _table(settings.get("labels", {}), "labels")
    return Household(
        {key: _business(key, value) for key, value in businesses.items()},
        BUILTIN_LABELS | {key: _label(key, value) for key, value in labels.items()},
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
