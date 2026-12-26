# beancount-household

Tools for running a household's finances in [Beancount](https://github.com/beancount/beancount).

| Command | What it does |
|---|---|
| `paystub --config paystubs.toml FILE...` | Prints a full entry for each Workday (PDF, XLSX) or Gusto (PDF) pay stub |
| `check main.beancount` | Finds duplicate imports, card payments booked as spending, uncategorized entries and accounts with no owner |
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
| `due share ITEM AMOUNT NAME [NAME ...]` | Sets each named person's share, or removes it with `none` |
| `due paid ITEM AMOUNT [--from NAME] [--on DATE]` | Records a payment, dated today by default |
| `due paid ITEM --undo` | Removes the last payment entered |
| `due statement GROUP` | Shows what the group owes, including fully paid items with `--all` |
| `due ledger PATH` | Remembers a ledger relative to the list, or forgets it with `none` |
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
command lists any titles that still have a number. Keep private details out of the source, which also appears in the event.
Shares and payments are hidden there too. Calendar export hides standalone numbers on linked items even when the ledger
is unavailable. New item IDs omit standalone numbers and money-like text because those IDs become permanent calendar IDs.
If an older ID would expose a private amount from the name, export stops before replacing the calendar file. Changing a
permanent ID would create a second event in calendars that have already imported it.

Scripts can skip the questions. This is the start of the offer in `examples/due.json`:

    due add "Acme Bank bonus" check 2030-02-15 "ask if past customers qualify" --owner Sam --amount 400 --state unconfirmed
    due step acme do-by 2030-03-15 "open the account" --after 1
    due step acme do-by 45d "move in 5000" --after 2

To look around: `uv run beancount-household due --file examples/due.json show --today 2030-02-08`

### Sharing a cost and recording payments

For a $120 dinner where two people owe $40 each, enter the full cost first. Your own $40 needs no entry.

    due add Dinner expect-by 2030-02-15 "collect the rest" --owner Sam --amount 120
    due share dinner 40 Pat Kim
    due change dinner --group Friends
    due paid dinner 25 --from Pat --on 2030-02-06
    due statement friends

Pat has $15 left and Kim has $40 left. The statement shows just this group's costs, shares, dated payments and balances.
It leaves out items given up. Use `due statement friends --all` to include items paid in full. Check it before sharing.
Use `due change dinner --group none` to take the dinner out of the group.

Names and groups ignore case. Run `share` again to change a share. `due share dinner none Kim` removes Kim's share
if she hasn't paid. Shares together can't exceed the full cost. Without shares, one party owes the whole amount and you
leave off `--from`. With shares, you can leave it off when just one person still owes money. `due paid dinner --undo`
undoes the last payment you typed, even if you entered it out of date order. Once paid in full, mark the step done yourself.
A repeating item keeps its shares and moves payments to history on completion or skip. `due change ITEM STEP --not-done`
brings the previous period's payments back if you haven't started recording the new period.

### Reading figures from a ledger

The list works on its own. To use a Beancount ledger beside the list, set the path and tell the list which figures to read.

    due ledger dinner.beancount
    due change dinner --link acme-dinner --account Assets:Owed
    due add "Example Card #5" do-by 2030-04-19 "spend on the card" --owner Sam --target 3000
    due change example-card-5 1 --counts-account Liabilities:Cards:Example5 --counts-from 2030-01-15

For a ready-made example, try the following with `examples/dinner.json` and `examples/dinner.beancount`.

    uv run beancount-household due --file examples/dinner.json show --today 2030-02-08
    uv run beancount-household due --file examples/dinner.json statement friends --today 2030-02-08

The dinner has $55 left to collect. The card has $290 of spending as of February 7, including the return. The card payment
makes the figure current through that day without increasing spending.

- A negative posting on the account or a subaccount with the transaction link counts as a payment. Enter the link without
  its `^`. Each link belongs to one item and can't be used on a repeating item. Put `from: "Pat"` on the posting or,
  as a default, on its transaction. A single share needs no name. An unmatched payment counts toward the overall total.
  For each person and for the whole cost independently, the larger of typed and ledger payments wins. The view shows
  differences so you can reconcile them.
- For a target, both the start and deadline count. Spending is the net amount charged on transactions touching expenses
  or income. A deductible uses the sum of postings. A credit counts only negative postings, as positive amounts.
  Subaccounts count too. Tag excluded transactions `#not-counted`. Progress bottoms out at zero.
- The last posting of any kind tells how current the account is. If it predates the start, keep the typed figure.
  Otherwise the newer figure wins, with ties going to the ledger. A repeating counted target needs a fixed deadline.
  Its next period starts the following day.
- Use `--today 2030-02-08` to change the cutoff for ledger transactions or `--no-ledger` to use typed figures once.
  Clear either field of a pair with `none` to clear both, or run `due ledger none` to forget the path.
  The ledger is read only. Calculated figures stay out of the JSON file.
- A missing or invalid ledger gives a warning and leaves typed figures in use. Only US dollars count. Another currency on
  a counted posting makes that item fall back to typed figures. The reader supports includes and the household owner
  plugin. It falls back to typed figures if a ledger asks to run other plugins.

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
