# Advance Tax - Usage Guide

The **Advance Tax** screen is at **GnuCash > ITR > Advance Tax**. It works out
the tax estimate for one financial year part-way through the year, and builds an
Excel workbook you can read and keep. The screen is titled **Advance Tax
Estimator**.

For one entity and one financial year it gives you:

- the estimated tax liability under the **old and new regime side by side**
  (both are always computed);
- the **instalment schedule** (15 Jun, 15 Sep, 15 Dec, 15 Mar) with what was
  required, what you have paid and the shortfall at each date;
- the **s.234C interest** that has accrued so far on any shortfall;
- **the next instalment**: its due date, what is due so far, what you have paid and
  what is left to pay;
- **flags** for capital gains that have no sale date.

Manual entry works on its own. You do not need a GnuCash book or a mapping file.
The figures in this guide are round, made-up examples.

---

## 1. The fields, top to bottom

### Saved estimate

| On screen | What it does |
|-----------|--------------|
| **Saved estimate** | Drop-down of estimates you saved earlier. **(new estimate)** starts blank. |
| **Refresh** | Re-reads the list of saved estimates. |
| **Load** | Fills the whole form from the estimate picked in **Saved estimate**, and shows the shared advance tax paid list for that entity and year (it does not change the list). |

### Who and when

| On screen | What to enter |
|-----------|---------------|
| **Entity** | Required, and the first box on the form. Pick one of the entities defined on the **Entities** tab (GnuCash > Entities); you cannot type a name. The **refresh** button next to it re-reads the list. If there are no entities, the form says so and points you to **Entities**. The entity is used in the workbook file name and as the entity for **Start from book**. |
| **Financial year (YYYY-YY)** | Required. A drop-down of the current financial year, the 3 before it and the 2 after it; it opens on the current one. Pick **Other (type a year)** to type another as `YYYY-YY` with consecutive years, for example `2027-28`. Compute and Save estimate refuse a box still on Other. Load keeps the year of an older saved estimate; a saved year that is not in `YYYY-YY` form leaves the box on Other with a note. |
| **Display regime default** | `old` or `new`. Both regimes are always computed whichever you pick. |
| **Status** | `Individual` or `HUF`. Picking an entity fills it from that entity's record; you can still change it for this estimate. If the record has no status, it stays at `Individual` and a note says so. |
| **Date of birth (YYYY-MM-DD, optional)** | Optional. Picking an entity fills it from that entity's record; you can still change it for this estimate. If the record has no date of birth, the box is left empty and a note says so. Picking another entity always replaces both Status and Date of birth with that entity's own. |
| **Residency (optional)** | Optional. |
| **As of (YYYY-MM-DD)** | The date your "actual to date" figures run up to. It starts as today's date. The next-instalment working and the rest-of-year working both use it. |

### Recurring heads and TDS: actual to date, one-off and change

There are four income heads and TDS, each with three boxes:

- **Salary**
- **Remuneration + interest on capital (PGBP)**
- **House property (net)**
- **Other-sources interest**
- **TDS credited**

For each one:

- **... -- actual to date** is what has been earned (or, for TDS, credited) up to the
  **As of** date.
- **... -- one-off** is the part of the actual that will not repeat in the rest of
  the year. It starts at 0.
- **... -- change** is added to the rest of the year (or taken off, if it is a minus
  figure). It starts at 0.

The rest of the year is worked out like this:

`rest of year = (actual to date - one-off) x days remaining / days elapsed + change`

and the **full year** is the actual to date plus the rest of the year. The days are
counted up to the **As of** date, as before. With both extra boxes left at 0, a head
simply carries on at the pace it has run so far. Nothing is left blank and nothing is
flagged for being blank.

The full-year TDS is what is taken off the tax liability to give the tax due, so the
credit covers the whole year, the same as the tax does.

### Other amounts

| On screen | What to enter |
|-----------|---------------|
| **Other sources (dividend etc., actual to date only)** | Actual to date. This one is never projected. |
| **Chapter VI-A deductions (old regime only)** | Total deductions. They are applied in the old regime computation only. |

### Advance tax paid

Advance tax paid is **one list for each entity and financial year**. Every estimate
for that entity and year reads the same list, so you enter a payment once. It is
kept in `Data/advance_tax/paid/`, and it is not part of a saved estimate.

The list is shown under **Advance tax paid (shared list for this entity and year)**.
The saved list changes only when you press **Save manual payments** or **Fill from
book**; **Load**, **Save estimate** and **Compute + build workbook** never change it.
What is on the screen can be reloaded without changing the saved list: **Show paid
list** does it, so does **Load** (for the loaded entity and year), and so does leaving
the **Entity** (when you pick one) or picking a **Financial year**. If the box
already holds that entity and year, leaving the box does not touch your unsaved edits.
If the entity or year is blank or cannot be used, the view and the box are cleared.

- **Show paid list** shows the list for the entity and year in the boxes above, and
  fills the box below it with the manual lines. **Save manual payments** saves only
  into the list the box was loaded for; if you have typed another entity or year
  since, it saves nothing and tells you to show that list first.
- **Manual payments (one 'YYYY-MM-DD = amount' per line ...)** holds the lines you
  type, for example:

```
2025-06-14 = 20000
2025-09-10 = 25000
```

  Press **Save manual payments** to keep them. This replaces your manual lines and
  leaves the lines filled from the book as they are.
- A minus amount is a refund or a reversal. It takes the total down; it is never
  counted as a payment.
- A payment counts towards an instalment if its date is **on or before** that
  instalment's due date. So a payment made on 10 Sep counts for 15 Sep and for the
  later instalments too.
- Blank lines and lines starting with `#` are ignored.
- A line without `=`, a bad date or a bad amount stops **Save manual payments** with
  an error naming the line.
- The list is kept under the entity's key from **Entities**. Capital letters do not
  matter: `Example Taxpayer` and `example taxpayer` would be the same list. An entity
  whose key cannot be saved as a file name (it must start with a letter or digit and
  use letters, digits, spaces, `.`, `_` and `-` only) is refused with a message.
  The year must be written like `2025-26`.
- **Fill from book** (in the **Start from book** section) fills the list from the
  dated advance-tax entries in the entity's registered book. It needs the **Balance
  sheet HTML export** picked, and the **Entity** and **Financial year** filled
  in; without the export or the year it says so and fills nothing. It replaces only the
  lines it filled earlier, never your manual lines. If a book entry has the same date
  and amount as one of your manual lines, it is left out and the message says so.
  Only a book registered for that exact year is used; if there is none, nothing is
  filled and the message says so. **Prefill from book** also uses only a book
  registered for that exact year; with none, it still prefills from the balance-sheet
  export and says that the book figures were not prefilled.
  Each entry counts with its own sign: a credit shows as a minus line. The year-end
  closing entry (dated 31 March, moving the account to Equity) is not listed; a
  payment made on 31 March from a bank account still is.

### Capital gains

**Capital gains -- actuals only, never projected** takes one item per line:
`amount, gain_type, sale_date, note`.

- `gain_type` must be one of `STCG_111A`, `LTCG_112A` or `OTHER`.
- `sale_date` and `note` are optional.
- Example: `150000, LTCG_112A, 2025-11-02, example sale`.
- Capital gains are actuals only. They are never projected.
- A gain **with a sale date** can be excluded from the instalments due before that
  date (the s.234C first proviso). A gain **without a sale date** gets no such
  relief, and is flagged (see section 3).

---

## 2. Saving, loading and Start from book

### Save estimate, Load, Delete (archive)

- Type a name in **Save as** and press **Save estimate**. The message shows where it
  was saved: a file under `Data/advance_tax/`. The name may use letters, digits,
  spaces, `.`, `_` and `-` only.
- The saved estimate holds every box on the screen except the advance tax paid, which
  is in the shared list. An estimate saved by an older version of the app cannot be
  opened: **Load** says so, fills nothing and leaves the file as it is. Enter it
  again. If the estimate's entity is no longer in the Entities list, **Load** fills the
  rest, leaves **Entity** empty and says which entity was stored: pick one from the list
  before saving.
- To come back to it: press **Refresh**, pick the name in **Saved estimate**, then
  press **Load**.
- **Delete (archive)** does not delete. It moves the picked estimate into
  `Data/advance_tax/_archive/` with a time stamp, and the message says where.

### Start from book (optional)

Open the **Start from book (optional -- pre-fills the fields above)** section and
press **Prefill from book**. It fills the boxes above from a balance-sheet HTML
export (**Balance sheet HTML export**), and, if the entity has a registered
GnuCash book for that year, from the book as well.

- It needs the **Balance sheet HTML export** picked and the **Financial year**
  filled in first. The **Entity** is needed only to find the mapping file and
  the registered book; without it the balance-sheet export alone is used.
- **Foreign broker consolidated report (optional ...)** is only for an entity with
  foreign broker holdings.
- Every box stays editable afterwards. If prefill cannot run, it says why and
  leaves your boxes alone.
- **Prefill from book** does not change the advance tax paid list. Use **Fill from
  book** for that; it takes the same balance-sheet export and the same registered book.

---

## 3. Compute + build workbook

Press **Compute + build workbook**. The result area shows:

- **New regime tax liability** and **Old regime tax liability**;
- **Saved to:**, the workbook's full path. **Download workbook** downloads the same
  file and **Open output folder** opens the folder (`Data/advance_tax/`).

The workbook is named `<date>-<time>-<entity>-advance-tax.xlsx`. Its sheets are
**Computation (New)**, **Computation (Old)**, **Instalments (New)**,
**Instalments (Old)** and **Flags**.

### What the workbook's flag line means

Under the result, and on the **Flags** sheet, Compute tells you about anything that
is not a figure you typed:

| Line | Meaning | What to do |
|------|---------|------------|
| **Flag -- N undated capital-gains item(s)** (screen) and **UNDATED CAPITAL GAINS ITEMS** (workbook) | Capital-gains lines with no sale date. They get no s.234C first-proviso relief. | Add the sale dates if you know them. |

The result also shows the full-year TDS that was taken off, the advance tax paid so
far from the shared list (with the entity, year and number of lines it read), and a **Next instalment** line for each regime: the
instalment, its due date, **due so far**, **paid so far** and **to pay**. After 15
March it says that no instalment is left. If the entries up to an instalment add up
to a credit, **paid so far** shows 0 (never a minus figure), and a warning under the paid
line names the window; a later payment still counts against that credit.

Compute always uses the **saved** list. If the box under **Manual payments** holds
changes you have not saved, the result says: "The paid box has changes that are not
saved; this estimate used the saved list." Press **Save manual payments** and compute
again if you want them counted. If nothing is recorded for the entity and year, the
result says so in words rather than showing 0.00.

On the computation sheets each head shows its full year, actual to date, one-off,
change and rest of year.

### Reading the instalment sheets

Each **Instalments** sheet starts with **Tax due on returned income (= Tax
liability - full-year TDS)** and then one row per instalment, with these columns:

**Instalment**, **Due date**, **Required %**, **Excluded (s.234C 1st proviso)**,
**Required (cumulative)**, **Paid (cumulative)**, **Shortfall** and **Interest u/s
234C accrued**.

The instalments are due on 15 June, 15 September, 15 December and 15 March
(15 March falls in the following calendar year). **Shortfall** is the required
cumulative amount less the cumulative amount paid. The screen's result text shows the next instalment but not
the shortfall or the interest of each one; read them in the workbook, which also has a
**Next instalment** block under the table.

---

## 4. Each instalment round

Each time an instalment comes round:

1. Open **GnuCash > ITR > Advance Tax**, press **Refresh**, pick last time's
   estimate in **Saved estimate** and press **Load**.
2. Set **As of** to today's date.
3. Update every **actual to date** box (including **TDS credited**), **Other
   sources** and the capital gains lines. Revisit the **one-off** and **change** boxes.
4. Add the payment you have just made to the shared advance tax paid list: as a new
   manual line `YYYY-MM-DD = amount` and **Save manual payments**, or press **Fill
   from book**. Keep the earlier lines.
5. Press **Compute + build workbook**. Check the flag lines and the **Next
   instalment** line in the result.
6. The **to pay** figure in the **Next instalment** line is the amount still needed
   to be paid by its due date. The workbook's **Instalments** sheet shows the same
   figure in its **Next instalment** block.
7. Press **Save estimate** with the same name in **Save as**, so that next round
   starts from these figures. Use a new name instead if you want to keep this
   round's version as well.

Saving again under the same name replaces the earlier file. If you want a record
of each round, save under a name that includes the round, for example
`Example Taxpayer 2025-26 Sep`.
