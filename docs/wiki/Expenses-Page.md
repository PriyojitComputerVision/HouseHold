# Expenses page

The **Expenses** page lists every expense in the household, one month at a time or across all dates.

## Choosing what to see

- **‹ Previous / Next ›** move a month at a time; **This month** jumps back to today's month.
- **All dates** shows every expense, newest or oldest first depending on the sort.
- **🔍 Search & filters** narrows the list by words in the item, notes or code, by category, payment
  method, who paid, or an amount range.
- Click a column heading (Date, Item, Category, Paid with, Amount) to sort; click again to reverse.

## Group by

The **Group by** box under the month buttons puts expenses into groups, each starting with a header
row that shows its name, how many entries it has and its total.

| Choice | Groups | Header example |
| --- | --- | --- |
| Person (paid by) | The person in **Paid by**, A to Z | 👤 Papa |
| Date (default) | One group per day | 04 Nov 2026 |
| Week | Monday to Sunday | 🗓 Week 02 Nov 2026 – 08 Nov 2026 |
| Month | Calendar months (most useful with **All dates**) | 📅 November 2026 |
| Year | Calendar years (most useful with **All dates**) | 📆 2026 |
| No grouping | One plain list | — |

- **Totals are complete.** A group's count and total include every expense that matches the filters,
  even those on other pages. If a group carries on to the next page, its header says how many of its
  entries are on this page.
- **Groups stay together.** Expenses are ordered by group first, so a group never splits up and then
  reappears later.
- **Sorting works inside each group.** Dates, weeks and months run newest first, or oldest first when
  the list is sorted by Date ascending. Sorting by Amount puts the largest spend first *within each
  group*. For one list ordered by amount, choose **No grouping**.
- The choice is kept in the page address, so a bookmark or a refresh opens with the same grouping.

## On the dashboard

The home page has a **Spending grouped by** card with the same choices. It follows the dashboard's
month and category boxes and shows a bar chart, with **Show as a table** for exact figures (entries,
amount and share of the total).

- **Person, Date, Week:** the chosen month.
- **Month:** the 12 months up to and including the chosen month.
- **Year:** every year up to the end of the chosen month.

**See the entries** opens the Expenses page with the same grouping. The dashboard remembers your choice
on this device. Its totals come from the same place as the Expenses page, so they always match.

## Adding up

Tick expenses to see their sum, count, average, smallest, largest and share of the month in the bar at
the bottom. With nothing ticked, the bar covers everything shown. **Delete selected** removes the ticked
expenses you added yourself.

## Monthly summary

In month view, the card above the list shows the month's total and the change from last month, the
average and median entry, weekly totals, and (under **Totals by category, person and payment**) the
breakdowns.

## Import and export

- **⬇ My expenses (CSV)** downloads what you added; admins also get **⬇ Whole household (CSV)**.
- **⬆ Import CSV** adds many expenses at once (columns: date, description, amount, category,
  payment_method, paid_by), skipping likely duplicates.
- **More reports** has Excel and PDF versions.

## For developers

The page calls `GET /api/v1/expenses` with `group_by` set to `contributor` (person), `date`, `week`, `month`
or `year`.
The response then also has `group_by` and `groups`: a list of `{key, label, count, amount}` in display
order, with totals over every matching row. `key` is the day, the Monday of the week, the 1st of the month
or 1 January (`YYYY-MM-DD`), or the payer's user ID. Without `group_by`, the response is unchanged.
