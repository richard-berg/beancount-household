# Rules for this repo

- **Made-up data only.** No real names, employers, account numbers, amounts, balances or documents, in code, tests,
  commits, issues or pull requests. Use dates from 2030 on, "Acme", and account endings such as 1111.
- Settings that describe one household go in a TOML file kept with that household's ledger, with a made-up example in
  `examples/`.
- Money is `Decimal`. Never do arithmetic on a `float` amount.
- Reject what you don't understand. An importer that meets an unknown line, or numbers that don't add up, raises an
  error that says what to fix. It never guesses or drops a line.
- Only `convert-acemoney` writes to a ledger today. Other tools print entries. `due` writes only its own JSON file.
- This repo is MIT. Never copy or adapt code from GPL projects, including Beancount and beancount_reds_importers.
  Importing Beancount as a dependency is fine.
- Every bug fix comes with a test that fails without it.

Before finishing, run:

    uv run ruff check .
    uv run mypy
    uv run pytest -q
    uv run beancount-household scan
