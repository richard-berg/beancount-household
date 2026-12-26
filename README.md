# beancount-household

Tools for running a household's finances in [Beancount](https://github.com/beancount/beancount).

| Command | What it does |
|---|---|
| `paystub --config paystubs.toml FILE...` | Prints a full entry for each Workday (PDF, XLSX) or Gusto (PDF) pay stub |
| `check main.beancount` | Finds duplicate imports, card payments booked as spending, uncategorized entries and accounts with no owner |
| `business add` | Records a purchase and its purpose in the ledger |
| `business report YEAR` | Lists income, expenses, profit and missing details for each business |
| `due` | Shows what needs doing next, from one dated list of money owed, credits, offers and deadlines |
| `scan` | Finds secrets and source documents in the files git would commit |
| `convert-acemoney EXPORT.xml FOLDER` | Turns an AceMoney XML export into a ledger, then compares balances, share counts and category totals |
| `verify-acemoney EXPORT.xml main.beancount` | Repeats that comparison without writing |

Run them as `uv run beancount-household COMMAND`. Add `--help` for options.

There is also a plugin that gives every posting an `owner`, for mine / hers / joint reports:

    plugin "beancount_household.plugins.owner"

## Pay stubs

Copy `examples/paystubs.toml` next to your ledger and fill in your accounts. A stub that doesn't add up, or has a line
you haven't mapped, is rejected with a message. The entry is printed, not saved.

## Checks

`check --limits checks.toml` tolerates a known number of problems while you clean up. It fails if a count goes up.

    uncategorized = 120
    accounts_without_owner = 4

## Business purchases

Try the [made-up ledger](examples/business/main.beancount) with its [hand-entered purchase](examples/business/by-hand.beancount).

    uv run beancount-household business report 2030 --ledger examples/business/main.beancount

The example shows $300 of income and $135 of expenses after a refund, leaving $165 of profit. The report calls out
a late label and a parking charge that still needs confirmation.

### Set up the ledger

Both commands use `main.beancount` in the current folder unless you give `--ledger PATH`. Everything lives in the
ledger. Include the file for hand-entered purchases and declare each business once with its key, name and owner.

```beancount
include "by-hand.beancount"

2030-01-01 custom "business" "music" "Music"
  owner: "Sam"

2030-01-01 open Liabilities:Cards:Example5 USD
2030-01-01 open Expenses:Parking USD
  tax_line: "Parking and tolls"
```

Use lowercase words joined by hyphens for the key. `none` is reserved. Purchases can predate the declaration.
Keep your usual household categories. A `tax_line` on an account applies to its children too. The closest line wins.

### Record a purchase

Run `uv run beancount-household business add` to answer the prompts, or give the details in one command.

    uv run beancount-household business add 2030-05-20 25 "Acme Parking" --from Liabilities:Cards:Example5 --category Expenses:Parking --business music --purpose "Parking for a rehearsal" --receipt "email 2030-05-20"

Use a positive USD amount and a date through today. Both accounts must be open on that date. Pay from an `Assets:`
or `Liabilities:` account and choose an `Expenses:` category. Keep each field on one line. Only `--receipt` is optional
among the purchase details. For tests, `--today 2030-05-20` sets today's date.

The command appends a transaction to `by-hand.beancount` beside the main ledger, creating the included file if needed.
It checks the ledger before and after the change and rolls back a purchase that causes Beancount errors. It uses the
purpose as the narration and puts the labels on the expense posting. The `!` flag means the bank has yet to confirm it.
**Check for duplicates when importing.** There is no automatic matching yet.

### Labels and annual reports

Put labels on a transaction or on individual postings. Each posting label overrides the corresponding transaction
label. For a mixed purchase, put `business: "none"` on the personal category posting. Only `Expenses:` and `Income:`
postings count. Leave the payment posting unlabelled.

| Label | Example | Meaning |
|---|---|---|
| `business` | `"music"` | The declared key |
| `purpose` | `"Parking for a rehearsal"` | Why the business needed it |
| `receipt` | `"email 2030-05-20"` | Where to find the receipt. The command never opens it |
| `added` | `2030-05-20` or `"2030-05-20"` | When you added the label. The command sets this to today |
| `client` | `"Acme Choir"` | Who paid the business |

    uv run beancount-household business report 2030
    uv run beancount-household business report 2030 --business music

The read-only report uses the transaction year. Income is grouped by client with the posting sign reversed. Expenses
are grouped by tax form line, with refunds reducing the total. Profit is income less expenses.

**To fix** lists income missing a client and expenses missing a purpose, receipt, tax form line or added date.
Refunds need no purpose, receipt or added date. Expenses labelled more than 60 days later and purchases still flagged
`!` also appear here. These reminders leave the exit code unchanged.

Beancount errors stop the report. Problems with business declarations, unknown keys, misplaced business labels,
invalid added dates or non-USD postings go to standard error and give exit code 1. The rest of the report still
prints. Non-USD postings are excluded. The report doesn't decide what can be deducted.

## What's due

`due` keeps one list of things with dates: refunds, card credits, signup offers, premiums, tax deadlines. It's a JSON file,
`due.json`, kept beside your ledger. It needs no imports. You don't edit the file by hand; these commands do:

| Command | What it does |
|---|---|
| `business add` | Records a purchase and its purpose in the ledger |
| `business report YEAR` | Lists income, expenses, profit and missing details for each business |
| `due` | Shows what's overdue, due in 14 days, due in 60 days, and waiting on others |
| `due add` | Asks for a new item, one part at a time |
| `due show ITEM` | Shows everything about one item, with step numbers |
| `due done ITEM STEP` | Marks a step done today, or `--on` another day |
| `due change ITEM [STEP]` | Changes an item, or one step, such as `due change acme 4 --date 2030-09-15` |
| `due step ITEM TYPE DATE TEXT` | Adds a step |
| `due progress ITEM AMOUNT` | Enters the total so far toward a target |
| `due skip ITEM [REASON]` | Skips this period of a repeating item, or every period already over with `--missed` |
| `due limit AMOUNT` | Sets how much a month you can put toward spending targets |
| `due calendar [FILE.ics]` | Writes a calendar file to import |
| `due give-up ITEM REASON` | Stops following an item |

ITEM is any part of its name that fits only one item. Add `--file` if the list isn't `due.json` in the current folder.

- Steps are `opens`, `do by`, `expires`, `expect by`, `hold until` or `check`. A step can wait for another. It stays quiet
  until that one is done, but the step in its way shows the deadline behind it.
- A date is a day, or a time after the step it waits for, such as `45d`, `6w` or `3m`. `expect by` and `hold until` also take
  a month, meaning its last day. End a date with `?` while it's unconfirmed.
- When the last step is done, the item counts as arrived. Once it has arrived, only its holds still show.

Items can repeat `monthly`, `quarterly`, `twice a year`, `yearly` or by `membership year`. Only one period shows at a time.
Marking its last step done, or skipping it, brings up the next one. If you finish early, the next stays quiet until the old
date passes. A period you miss stays overdue until you mark it done or skip it.

A `do by` or `expires` step can have a target that counts `spending`, a `credit` or a `deductible`. The list shows what's
left, what that means each week, and the date of the progress you entered. It warns when open spending targets need more in
the next 30 days than your limit, and adds up the money tied up in holds.

`due calendar` writes `due.ics` beside the list, with an all-day event for each step that isn't waiting for another. Import
it into your calendar app, and import a new one after changes. Events keep their IDs, so apps that match on them update the
event instead of adding another. A finished step stays, renamed "Done: ...", because an import can't remove events. Try it
in a separate calendar first, since apps differ.

Amounts are left out, even one typed in a name or step, if it's written like money or matches an amount in the item. The
command lists any titles that still have a number. The source is copied as you typed it.

Scripts can skip the questions. This is the start of the offer in `examples/due.json`:

    due add "Acme Bank bonus" check 2030-02-15 "ask if past customers qualify" --owner Sam --amount 400 --state unconfirmed
    due step acme do-by 2030-03-15 "open the account" --after 1
    due step acme do-by 45d "move in 5000" --after 2

To look around: `uv run beancount-household due --file examples/due.json show --today 2030-02-08`

## Moving from AceMoney

Create a folder with this `main.beancount`:

    option "operating_currency" "USD"
    include "accounts.beancount"
    include "commodities.beancount"
    include "history/*.beancount"

Then export your file from AceMoney as XML and run `convert-acemoney`. If it reports an unknown account group, see
`examples/acemoney.toml`. Limits: US dollars only, and tax lots, cost basis and capital gains are not converted.

The export contains your online banking passwords. The converter ignores them, but delete the export when you're done.

## Development

    uv sync
    git config core.hooksPath .githooks
    uv run pytest

All test data is made up. See `AGENTS.md` for the rules.

## License

MIT. Beancount, which most of these tools import, is GPL-2.0; keep that in mind if you distribute them together.
