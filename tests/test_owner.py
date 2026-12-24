"""All data here is made up."""

from decimal import Decimal as D

from beancount import loader
from beancount.core import data


def test_owner_plugin():
    entries, errors, _ = loader.load_string('''
plugin "beancount_household.plugins.owner"
2030-01-01 open Assets:Joint
  owner: "joint"
2030-01-01 open Assets:Hers
  owner: "her"
2030-01-01 open Expenses:Food
2030-01-02 * "from hers"
  Assets:Hers  -5 USD
  Expenses:Food  5 USD
2030-01-03 * "joint, one line hers"
  Assets:Joint  -30 USD
  Expenses:Food  10 USD
  Expenses:Food  20 USD
    owner: "her"
''')
    assert not errors
    food = [(p.units.number, p.meta["owner"]) for e in entries if isinstance(e, data.Transaction)
            for p in e.postings if p.account == "Expenses:Food"]
    assert food == [(D(5), "her"), (D(10), "joint"), (D(20), "her")]
