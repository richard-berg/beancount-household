# beancount-household

Tools for running a household's finances in [Beancount](https://github.com/beancount/beancount).

| Command | What it does |
|---|---|
| `paystub --config paystubs.toml FILE...` | Prints a full entry for each Workday (PDF, XLSX) or Gusto (PDF) pay stub, or puts it in the ledger |
| `check main.beancount` | Finds invalid labels, duplicate imports, card payments booked as spending, uncategorized entries and accounts with no owner |
| `incomplete main.beancount` | Lists entries that still need a category, details or a clear payee |
| `business add` | Adds a business purchase to the ledger when it happens, with its purpose |
| `business report YEAR` | Shows income, expenses, profit and missing details for each business |
| `bank STEP import.toml` | Brings downloaded bank files into a ledger, joins transfers, and proves balances |
| `due` | Shows what needs doing next, from one dated list of money owed, credits, offers and deadlines |
| `scan` | Finds secrets and source documents in the files git would commit |
| `convert-acemoney EXPORT.xml FOLDER` | Turns an AceMoney XML export into a ledger, then compares balances, share counts and category totals |
| `verify-acemoney EXPORT.xml main.beancount` | Repeats that comparison without writing |
| `sanitize-acemoney EXPORT.xml COPY.xml.gz` | Copies the export without its online banking logins, so you can keep it |

Run them as `uv run beancount-household COMMAND`. Add `--help` for options.

There is also a plugin that gives every posting an `owner`, for mine / hers / joint reports:

    plugin "beancount_household.plugins.owner"

## Pay stubs

Copy `examples/paystubs.toml` next to your ledger and fill in your accounts. A stub that doesn't add up, or has a line
you haven't mapped, is rejected with a message. The entry is printed, not saved.

To put stubs in your ledger, set `waiting` in `paystubs.toml` and add `--ledger`. It shows what would change; add
`--write` to do it.

    paystub --config paystubs.toml --ledger main.beancount stubs.pdf

- The deposits a stub explains, up to 6 days either side, become one entry with its pay, taxes and deductions. Each keeps
  its own bank ID, date and text.
- If you've already split a stub by hand, it's compared with the stub, gets a `paystub` label, and gains any employer
  contributions it lacks.
- Entering a stub twice changes nothing.
- Each line of the stub is kept in a `line` label. Define that label in `household.toml`, as the example does.
- A deposit your bank never showed goes under `[[deposit]]`. See [`examples/paystubs.toml`](examples/paystubs.toml).
- If anything doesn't fit, nothing is changed.

For Gusto, supply each earnings statement as a separate single-page PDF. You can pass several files to one `paystub` command.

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
| `paystub`, `accepted`, `estimated` | transaction | text |
| `ace_id`, `bank_id` | transaction, posting | text |
| `bank_text` | posting | text |
| `bank_date` | posting | date |
| `renews` | account | date |
| `annual_fee`, `loan_payment` | account | amount |
| `loan_rate` | account | number |
| `loan_waiting`, `loan_interest`, `loan_escrow` | account | account |
| `business` | transaction, posting | business |
| `purpose`, `receipt`, `client`, `from` | transaction, posting | text |
| `added` | transaction, posting | date |

An account's labels go on its `open` entry. A transaction and each of its postings can have their own value
for the same label. The check leaves labels on other kinds of entry, such as `balance` and `note`, alone.

### Reconciled and complete

These are separate questions, and an entry can be one without the other.

**Reconciled (`*`)** means the numbers balance and cross-check. Each account it uses adds up to a balance the bank reported
on that day or later, and a transfer is matched to both banks' records. To have `check` test this, list the accounts that
get statements in `household.toml`:

    statements = ["Assets:Bank", "Assets:Investments", "Liabilities"]

It then fails on any `*` entry whose proof is missing, as `reconciled_without_proof`. Entries reconciled in AceMoney aren't
tested again.

If you had to work out an amount or date because no record exists, add `estimated: "how"` to the entry. It stays `!` even
when the account adds up.

**Complete** means nothing is left to say about it. This is worked out each time, never stored. `incomplete` lists entries
that are:

| Kind | Meaning |
|---|---|
| uncategorized | In an `Uncategorized` account |
| waiting | In an account under it that says what's missing, such as `Income:Uncategorized:Paycheck` |
| guessed | The category's own line starts with `!` |
| missing parts | Lacks something its type needs, from `[parts]` in `household.toml`. A paycheck might need gross pay, taxes and a pay stub |
| unclear payee | The payee is blank or raw bank text, such as `SQ *SHOP 0042` |

If you'll never finish an entry, add `accepted: "reason"`, and it leaves the list. To make `check` fail when a count goes
up, set a limit for `waiting_for_details`, `guessed_categories` or `missing_parts`.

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

`owed_account = "Assets:Owed"`, above any section, is where [`due shared`](#money-in-the-ledger) keeps what others owe.

## Business costs

List each business in [household.toml](examples/household.toml). A purchase is an ordinary entry with labels.

### Enter a purchase

    uv run beancount-household business add 2030-05-20 25 "Acme Parking" --from Liabilities:Cards:Example5 \
      --category Expenses:Parking --business music --purpose "Parking for a rehearsal"

Leave everything out and it asks for each part. Add `--receipt "email 2030-05-20"` to say where the receipt is.

- The entry goes in its year's file, such as `history/2030.beancount`, in date order. Every other line stays as it was. If the
  ledger would have errors, the file is put back.
- It's marked `!` until the bank's record arrives. `bank rows` then puts the bank's ID on it, if the amount is the same and the
  dates are up to 6 days apart, and keeps the labels. Otherwise the purchase would be in the ledger twice.
- It prints a note if the ledger already has a similar payment, in case the bank's record came first.

### Report a year

`business report` adds up a year for each business. It only reads the ledger. Try it on the example:

    uv run beancount-household business report 2030 --ledger examples/main.beancount

`--business music` shows just one. Without `--ledger`, it reads `main.beancount` in this folder.

| Label | Example | Meaning |
|---|---|---|
| `business` | `"music"` | A key from the settings. `"none"` takes a posting out of its transaction's label |
| `purpose` | `"Scores for the spring concert"` | Why it was for the business |
| `receipt` | `"email 2030-02-03"` | Where the receipt is. It isn't opened or checked |
| `added` | `2030-02-03` | The day the label was added |
| `client` | `"Acme Choir"` | Who paid, on income |

- Put labels on a transaction, or on one posting to override it. Only `Income:` and `Expenses:` postings count, whichever
  account paid. Categories stay as they are, so spending reports don't change.
- Expenses are grouped by the `tax_line` on the category's `open` entry, or on the closest account above it.
- **To fix** lists missing details, labels added over 60 days after the purchase, and expenses still marked `!`. These don't
  change the exit code. Refunds need no purpose, receipt or added date.
- Wrong labels and other currencies are problems, with exit code 1. The rest still prints. A ledger with errors gets no report.
- It doesn't decide what can be deducted.

## Bank files

`bank` brings files you downloaded into the ledger, in four steps. Each prints what it would change. Add `--write` to do it.

    bank rows import.toml         # add what's missing; put the bank's ID on what's already there
    bank transfers import.toml    # join the two halves of each transfer
    bank loans import.toml        # split loan payments into principal, interest and escrow
    bank reconcile import.toml    # add bank balances, then mark the entries that are proven

List your accounts and files in `import.toml`; see [`examples/import.toml`](examples/import.toml). It reads OFX and QFX
files, and Fidelity's account history CSV. Keep one ledger file for each year, such as `history/2030.beancount`.

- Loading a file twice, or files that overlap, adds nothing twice. Identical purchases on one day stay separate.
- A row matches an entry with the same amount, up to 6 days apart. Entries the bank's file doesn't have are listed.
- Two halves join only when they're within 7 days, both read like a payment or transfer, a card payment names the card's
  bank, and there's only one possible partner. Otherwise it asks. Settle one by adding both bank IDs to `pairs`.
- A joined entry takes the earlier date. The other side keeps its bank's date and text in `bank_date` and `bank_text`.
- `reconcile` stops if an account is off by even a cent. A balance that contradicts its own file isn't used.
- `reconcile` also takes a balance with no files, for a lender that only sends statements. See the example.
- Every other line in the ledger stays as it was. If the result has errors, all the files are put back.

### Loan payments

Put a loan's terms on its `open` entry, and `bank loans` splits each monthly payment:

    2030-01-15 open Liabilities:Loans:Home
      loan_rate: 6                 ; percent a year
      loan_payment: 1000.00 USD    ; principal and interest, without escrow
      loan_waiting: "Expenses:Uncategorized:Mortgage"
      loan_interest: "Expenses:Interest"
      loan_escrow: "Assets:Escrow"

Add a `[[place]]` in `import.toml` that sends the payments to the `loan_waiting` account. Each loan needs its own. Leave out
`loan_escrow` if there isn't any.

- Interest is what's owed times the monthly rate, rounded to nine decimals and then to the cent. Anything paid beyond
  `loan_payment` is escrow, so a new escrow amount needs no setting. It prints a note when escrow changes.
- It asks, and leaves that payment and later ones alone, when payments aren't 20 to 45 days apart, when one is short or the
  last, or when escrow changes by over 10% of the regular payment. That could be extra principal. Split that one by hand
  and run it again.
- A split is a calculation, so it stays `!` until the lender reports a balance for the loan and its escrow. Add them to
  `import.toml` when a statement comes. A wrong split or a missed payment would make them fail.
- Interest earned and bills paid inside the escrow account aren't in your bank's files. Enter those from the lender's papers.

## What's due

`due` keeps one list of things with dates: refunds, card credits, signup offers, premiums, tax deadlines. It's a JSON file,
`due.json`, kept beside your ledger. It holds plans, never money that has moved. You don't edit the file by hand; these
commands do:

| Command | What it does |
|---|---|
| `due` | Shows what's overdue, due in 14 days, due in 60 days, and waiting on others |
| `due add` | Asks for a new item, one part at a time |
| `due show ITEM` | Shows everything about one item, with step numbers |
| `due done ITEM STEP` | Marks a step done today, or `--on` another day |
| `due change ITEM [STEP]` | Changes an item, or one step, such as `due change acme 4 --date 2030-09-15` |
| `due step ITEM TYPE DATE TEXT` | Adds a step |
| `due progress ITEM AMOUNT` | Enters the total so far toward a target |
| `due shared DATE AMOUNT PAYEE DESCRIPTION` | Records a cost others owe part of, [in the ledger](#money-in-the-ledger) and the list |
| `due paid ITEM AMOUNT --by NAME --to ACCOUNT` | Records what someone paid back, in the ledger |
| `due statement GROUP` | Prints what one group owes, to send them |
| `due ledger PATH` | Remembers which ledger goes with the list |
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

### Money in the ledger

The list can show who still owes you, and how far along a target is, from the ledger. It's worked out each time and never
saved in `due.json`. First say which ledger, and where to keep what others owe:

    due ledger main.beancount       # kept relative to the list; none forgets it

Put `owed_account = "Assets:Owed"` at the top of `household.toml`, above any `[section]`,
and open that account in the ledger.

**Shared costs.** Give the full cost and each person's share. The rest is your part, and goes to the category:

    due shared 2030-02-01 120 "Acme Diner" "Dinner for three" --paid-from Liabilities:Cards:Example5 \
      --category Expenses:Dining --share Pat 40 --share Kim 40 --owner Sam --by 2030-03-01 --group Friends
    due paid dinner 25 --by Pat --to Assets:Checking --on 2030-02-06
    due statement friends

- `shared` and `paid` each add one entry to its year's file, marked `!` until the bank's record arrives. They never change
  another entry. `shared` also adds an item to the list. If either file can't be written, both stay as they were.
- The entry and the item share a link, such as `^dinner-for-three`. To follow a cost that's already in the ledger, give its
  entry a link and each share a `from: "Pat"`, then run `due change ITEM --link dinner --account Assets:Owed`.
- `paid` refuses more than the person has left. If the ledger already shows more paid than owed, the list says "overpaid".
- When nothing is left, the list says to mark it done. It never does that itself.
- A statement has only names, costs, shares, payments and what's left, for items with money left. `--all` adds those paid in
  full. Warnings are printed separately, as errors are. `due change ITEM --group NAME` puts an item in a group.

**Targets.** Name the account to add up, and the first day that counts:

    due change card 1 --counts-account Liabilities:Cards:Example5 --counts-from 2030-01-15

| Kind | What counts, through the step's date |
|---|---|
| `spending` | Purchases, less returns. Card payments and transfers don't count |
| `deductible` | Everything added to the account, less what was taken back |
| `credit` | Only what came out of the account, such as `Income:Credits` |

- Tag an entry `#not-counted` to leave it out, such as a fee that an offer excludes.
- The progress is dated by the account's last entry. If you typed a newer figure with `due progress`, that one is used. The
  list says which it is.
- When an item repeats, counting starts again the day after the old date.

Entries dated after today, and amounts not in US dollars, aren't counted. If the ledger is missing or has errors, the list
still shows, with a warning. `--no-ledger` skips reading it once. An account the ledger doesn't open is a problem, with exit
code 1, and `check` reports it too.

### Calendar

`due calendar` writes `due.ics` beside the list, with an all-day event for each step that isn't waiting for another. Import
it into your calendar app, and import a new one after changes. Events keep their IDs, so apps that match on them update the
event instead of adding another. A finished step stays, renamed "Done: ...", because an import can't remove events. Try it
in a separate calendar first, since apps differ.

Amounts are left out, even one typed in a name or step, if it's written like money or matches an amount in the item. The
command lists any titles that still have a number. The source is copied as you typed it. Nothing is read from the ledger.

### From a script

Scripts can skip the questions. This is the start of the offer in `examples/due.json`:

    due add "Acme Bank bonus" check 2030-02-15 "ask if past customers qualify" --owner Sam --amount 400 --state unconfirmed
    due step acme do-by 2030-03-15 "open the account" --after 1
    due step acme do-by 45d "move in 5000" --after 2

To look around: `uv run beancount-household due --file examples/due.json show --today 2030-02-08`. It goes with the small
ledger in `examples/shared`.

## Moving from AceMoney

Create a folder with this `main.beancount`:

    option "operating_currency" "USD"
    include "accounts.beancount"
    include "commodities.beancount"
    include "history/*.beancount"

Then export your file from AceMoney as XML and run `convert-acemoney`. If it reports an unknown account group, see
`examples/acemoney.toml`. Limits: US dollars only, and tax lots, cost basis and capital gains are not converted.

The export holds your online banking user names and passwords. To keep a copy, run `sanitize-acemoney`, then delete the
export. The copy has only the fields the converter reads, plus share prices and commissions. The other two commands
accept it in place of the export. If a comment, payee or other kept text looks like a login, such as "password: ...", it
says where and writes nothing. It can't recognize a password without a label like that. The copy still has account numbers
and every transaction, so keep it private.

## Development

    uv sync
    git config core.hooksPath .githooks
    uv run pytest

All test data is made up. See `AGENTS.md` for the rules.

## License

MIT. Beancount, which most of these tools import, is GPL-2.0; keep that in mind if you distribute them together.

### Collecting data before import

On Windows, run these commands in a private interactive terminal as the user who will collect the data.
Use a separate Windows profile for each household. Setup saves one credential set per provider in Windows
Credential Manager. Running setup again replaces existing credentials. Never paste credentials into a shell command.

1. Connect institutions in SimpleFIN Bridge and generate a setup token. Run
   `uv run python -m beancount_household.feeds claim` and enter the token at the hidden prompt.
2. Run `uv run python -m beancount_household.feeds simplefin` daily. It requests 30 days including pending
   transactions and extends the window after a long interruption. Check the first response against the expected
   accounts. Subsequent missing accounts or provider errors cause a nonzero exit and preserve the last complete
   checkpoint. A successful fetch alone cannot establish freshness or completeness.
3. For a synthetic Plaid Item use `uv run python -m beancount_household.feeds sandbox-setup` with a client ID
   and Sandbox secret, then `uv run python -m beancount_household.feeds sandbox`. This bypasses Link in Sandbox.
   Repeat capture after history becomes available. Treat all pages as provisional.

Raw responses are sensitive. Keep the printed folders under `%LOCALAPPDATA%\BeancountHousehold` private.
For offline inspection use `uv run python -m beancount_household.feeds replay PATH_TO_ACCOUNTS_JSON`.
No command installs a schedule or changes the ledger.

For a dedicated downloads folder use `uv run python -m beancount_household.inbox import.toml`
with the existing bank settings. Configure one file pattern per route and move completed files only into
the folder. Check account identifiers, especially CSV files that rely on filenames. The command fingerprints
and previews rows. Activity gaps can include idle periods. Verify coverage against statements before using
the existing bank write commands.

### Account refresh and overlap review

Each SimpleFIN run records an anonymized coverage.json beside the response. The copy at the capture root
tracks last capture, provider balance timestamp and latest observed posted activity separately.
A missing account or invalid account currency holds that account back. Provider-wide errors hold all accounts
back. A partial run exits with a failure and leaves the last complete checkpoint unchanged. Use one scheduler
per credential. Each run reserves three attempts, with eight runs per rolling day. A long interruption beyond
the supported window saves the recent response and requires a separate historical backfill.

For a read-only comparison run
`uv run python -m beancount_household.feed_preview routes.toml main.beancount FIRST_JSON SECOND_JSON`.
Use the full SHA-256 hex digest of each provider account ID as the key. Only explicitly mapped USD cash accounts
with role `preview` enter the comparison. Other roles are `review`, `positions` and `unmatched`.
Dates are UTC for screening. A possible overlap means the ledger has an equal amount within six days.
Neither a possible overlap nor an unmatched row authorizes a write. Pending IDs count separately.

```toml
[[source]]
key = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
account = "Assets:Bank:Acme"
role = "preview"
```
