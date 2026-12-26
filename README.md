# beancount-household

Tools for running a household's finances in [Beancount](https://github.com/beancount/beancount).

| Command | What it does |
|---|---|
| `paystub --config paystubs.toml FILE...` | Prints a full entry for each Workday (PDF, XLSX) or Gusto (PDF) pay stub |
| `check main.beancount` | Finds invalid labels, duplicate imports, card payments booked as spending, uncategorized entries and accounts with no owner |
| `business add` | Records a purchase and its purpose in `by-hand.beancount` |
| `business report YEAR` | Shows each business's income, expenses, profit and missing details |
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

`check main.beancount --limits checks.toml` tolerates a known number of problems while you clean up. It fails if a count goes up.

    uncategorized = 120
    accounts_without_owner = 4

### Labels

`check main.beancount` checks labels in the main ledger and every file it includes. It gives the file, line,
label and reason for each problem. Unknown labels, repeats, labels in the wrong place and empty or mistyped
values always fail, even with `--limits`. For example, if you write `anual_fee: 95 USD`, it suggests `annual_fee`.

| Built-in label | Where it goes | Type |
|---|---|---|
| `name` | account, commodity | text |
| `number` | account, transaction | text |
| `note`, `tax_line` | account | text |
| `memo` | posting | text |
| `owner` | account, transaction, posting | text |
| `ace_id`, `paystub`, `bank_id` | transaction | text |
| `renews` | account | date |
| `annual_fee` | account | amount |
| `business` | transaction, posting | business |
| `purpose`, `receipt`, `client`, `from` | transaction, posting | text |
| `added` | transaction, posting | date |

An account's labels go on its `open` entry. A transaction and each of its postings can have their own value
for the same label. The check leaves labels on other kinds of entry, such as `balance` and `note`, alone.

### Household settings

You can check a ledger without a settings file. To define businesses or add labels, put
[`household.toml`](examples/household.toml) beside the main ledger. To use a different file, run
`check main.beancount --settings PATH`.

```toml
[businesses.music]
name = "Music"
owner = "Sam"

[labels.vintage]
on = ["posting"]
type = "number"
```

Give each business a name and an owner. Its key must use lowercase words joined by hyphens, such as
`music` or `acme-music`. The key `none` is reserved. With the settings above, a posting can say
`business: "music"` and `vintage: 2030`.

Each household label needs a nonempty `on` list of places (account, commodity, transaction or posting)
and a `type` from the table below. The example file also defines `line` for postings printed by `paystub`.
Unknown sections, extra fields and attempts to replace built-in labels fail the check.

| Type | Accepted value |
|---|---|
| text | Quoted, nonblank text such as `"Acme"` |
| date | An unquoted date such as `2031-01-15` |
| amount | A number with a currency, such as `95 USD` |
| number | A number such as `2030` |
| yes/no | `TRUE` or `FALSE` |
| account | An account opened in the ledger, such as `Expenses:Music` or `"Expenses:Music"` |
| business | A business key such as `"music"`, or `"none"` even without settings |

## Business purchases

List each business in [household.toml](examples/household.toml) as above. In the main ledger, include
`by-hand.beancount` and open the accounts you use. Keep the same household expense categories you already
use for spending reports. Add a `tax_line` to a category's opening entry to group its expenses for tax time.

```beancount
include "by-hand.beancount"

2030-01-01 open Liabilities:Cards:Example5 USD
2030-01-01 open Expenses:Parking USD
2030-01-01 open Expenses:Music USD
  tax_line: "Supplies"
```

### Record a purchase

From the ledger folder, run `uv run beancount-household business add` to answer the questions one at a time.
Or enter everything in one command. This example uses `--today` to reproduce the purchase in the example ledger.

```sh
uv run beancount-household business add 2030-05-20 25 "Acme Parking" \
  --from Liabilities:Cards:Example5 --category Expenses:Parking \
  --business music --purpose "Parking for a rehearsal" --today 2030-05-20
```

Use a positive USD amount and a purchase date up to today. Both accounts must be open on that date. Pay from
`Assets:` or `Liabilities:` and choose a category under `Expenses:`. The purpose also becomes the narration.
Use single-line text. Optionally add `--receipt "email 2030-05-20"` to record where to find the receipt.

The command creates the included file if missing, keeps existing entries and comments, and appends a purchase
flagged `!` until the bank confirms it. It checks the ledger before and after saving and rolls back the purchase
if it introduces errors. Concurrent purchases take turns updating the file. **Check for duplicates when importing
bank records.** Automatic matching isn't available yet.

Both business commands use `main.beancount` in the current folder and `household.toml` beside that ledger.
Use `--ledger PATH` and `--settings PATH` to change them. The purchase file remains beside the main ledger.
Leave out `--today` for normal use so the command records the actual day you added the label.

### Labels

The command puts labels on the expense posting. You can also write them on a transaction. A posting overrides
each label separately, so a single purchase can include both business and personal spending.

| Label | Example | Meaning |
|---|---|---|
| `business` | `"music"` | Business key from the settings. Use `"none"` on a posting to leave it out |
| `purpose` | `"Scores for the spring concert"` | Why the purchase was for the business |
| `receipt` | `"email 2030-02-03"` | Where to find the receipt. The command never opens or checks it |
| `added` | `2030-02-03` | Day the label was added. The command uses today |
| `client` | `"Acme Choir"` | Who paid, for income |

Only `Income:` and `Expenses:` postings count, regardless of which account paid. A `business` label directly on
any other kind of posting is an error. A category inherits the closest `tax_line` on itself or its parents.

### Review a year

Run `uv run beancount-household business report 2030` for all businesses. Add `--business music` to see just
one. Try the [example ledger](examples/main.beancount) with its [hand-entered purchase](examples/by-hand.beancount).

    uv run beancount-household business report 2030 --ledger examples/main.beancount --business music

The report uses the transaction year and changes nothing. The example shows $300 income by client, $135
expenses by tax form line and $165 profit. Refunds reduce expenses. **To fix** lists missing clients, purposes,
receipts, tax form lines and added dates, labels added over 60 days after purchase, and unconfirmed expenses.
Refunds need no purpose, receipt or added date. Try 2031 to see a missing client and a split purchase.

These reminders don't change the exit code. Invalid business labels and non-USD business amounts go to standard
error and set exit code 1. The rest of the report still prints, excluding non-USD postings. Beancount errors
prevent a report altogether. The report doesn't decide what can be deducted.

## What's due

`due` keeps one list of things with dates: refunds, card credits, signup offers, premiums, tax deadlines. It's a JSON file,
`due.json`, kept beside your ledger. It needs no imports. You don't edit the file by hand; these commands do:

| Command | What it does |
|---|---|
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
