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
- **flags** that tell you which figures were not typed by you.

Manual entry works on its own. You do not need a GnuCash book or a mapping file.
The figures in this guide are round, made-up examples.

---

## 1. The fields, top to bottom

### Saved estimate

| On screen | What it does |
|-----------|--------------|
| **Saved estimate** | Drop-down of estimates you saved earlier. **(new estimate)** starts blank. |
| **Refresh** | Re-reads the list of saved estimates. |
| **Load** | Fills the whole form from the estimate picked in **Saved estimate**. |

### Who and when

| On screen | What to enter |
|-----------|---------------|
| **Entity name** | Required. Used in the workbook file name and as the entity for **Start from book**. |
| **Financial year (YYYY-YY)** | Required, for example `2025-26`. |
| **Display regime default** | `old` or `new`. Both regimes are always computed whichever you pick. |
| **Status** | `Individual` or `HUF`. |
| **Date of birth (YYYY-MM-DD, optional)** | Optional. |
| **Residency (optional)** | Optional. |
| **As of (YYYY-MM-DD)** | The date your "actual to date" figures run up to. It starts as today's date. The next-instalment working and the straight-line fill both use it. |

### Recurring heads: actual to date and projected remainder

There are four heads, each with a pair of boxes:

- **Salary**
- **Remuneration + interest on capital (PGBP)**
- **House property (net)**
- **Other-sources interest**

For each head:

- **... -- actual to date** is what has been earned up to the **As of** date.
- **... -- projected remainder (blank = not projected)** is what you expect for the
  rest of the year. It starts **empty** (the box shows "not projected").

The full-year figure for a head is actual to date plus projected remainder.

**Blank means not projected, and a typed 0 is a figure.** A box you leave empty is
"not projected". A box where you typed `0` is "I expect nothing more". These are
treated differently, as the next section explains.

### Blank remainders

The **Blank remainders** switch says what **Compute + build workbook** does with
the remainder boxes you left empty. It is saved with each estimate.

| Choice | What happens to an empty remainder box |
|--------|----------------------------------------|
| **Leave blank and flag** (the default) | The head is treated as **not estimated** (its remainder counts as nothing) and is listed as an unprojected head in the result and in the workbook. |
| **Fill straight-line** | Compute fills the empty remainder as `actual to date x days remaining / days elapsed` up to the **As of** date, and marks the figure as an estimate. |

What does not change with either choice:

- **A figure you typed is never replaced, including a typed 0.** Straight-line
  fills only the boxes still empty.
- **The boxes on screen stay exactly as you typed them.** The straight-line figure
  appears only in the result and the workbook, never in the boxes.
- An estimate saved before this switch existed loads as **Leave blank and flag**.
- **Start from book** never changes the switch.

### Other amounts

| On screen | What to enter |
|-----------|---------------|
| **Other sources (dividend etc., actual to date only)** | Actual to date. This one is never projected. |
| **Chapter VI-A deductions (old regime only)** | Total deductions. They are applied in the old regime computation only. |
| **TDS credited to date** | TDS credited so far. It is deducted from the tax liability to give the tax due. |

### Advance tax paid

**Advance tax paid (one 'YYYY-MM-DD = amount' per line)**: one payment per line.
For example:

```
2025-06-14 = 20000
2025-09-10 = 25000
```

- A payment counts towards an instalment if its date is **on or before** that
  instalment's due date. So a payment made on 10 Sep counts for 15 Sep and for the
  later instalments too.
- Blank lines and lines starting with `#` are ignored.
- A line without `=`, a bad date or a bad amount stops Compute and Save with an
  error naming the line.
- Advance tax paid is always typed by you. It is never read from a book.

### Capital gains

**Capital gains -- actuals only, never projected** takes one item per line:
`amount, gain_type, sale_date, note`.

- `gain_type` must be one of `STCG_111A`, `LTCG_112A` or `OTHER`.
- `sale_date` and `note` are optional.
- Example: `150000, LTCG_112A, 2025-11-02, example sale`.
- Capital gains are actuals only. They are never projected, and the Blank
  remainders switch does not touch them.
- A gain **with a sale date** can be excluded from the instalments due before that
  date (the s.234C first proviso). A gain **without a sale date** gets no such
  relief, and is flagged (see section 3).

---

## 2. Saving, loading and Start from book

### Save estimate, Load, Delete (archive)

- Type a name in **Save as** and press **Save estimate**. The message shows where it
  was saved: a file under `Data/advance_tax/`. The name may use letters, digits,
  spaces, `.`, `_` and `-` only.
- The saved estimate holds every box on the screen, including the **Blank
  remainders** choice.
- To come back to it: press **Refresh**, pick the name in **Saved estimate**, then
  press **Load**.
- **Delete (archive)** does not delete. It moves the picked estimate into
  `Data/advance_tax/_archive/` with a time stamp, and the message says where.

### Start from book (optional)

Open the **Start from book (optional -- pre-fills the fields above)** section and
press **Prefill from book**. It fills the boxes above from a balance-sheet HTML
export (**Balance sheet HTML export**), and, if the entity has a registered
GnuCash book for that year, from the book as well.

- It needs the **Financial year** and the **Entity name** filled in first.
- **Foreign broker consolidated report (optional ...)** is only for an entity with
  foreign broker holdings.
- Every box stays editable afterwards. If prefill cannot run, it says why and
  leaves your boxes alone.
- Advance tax paid is not prefilled. Type it.
- It never changes the **Blank remainders** switch.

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
| **Flag -- unprojected heads (treated as NOT estimated)** (screen) and **UNPROJECTED HEADS (blank remainder-of-year, treated as NOT estimated -- fill in, or choose Fill straight-line)** (workbook) | The listed heads had an empty remainder and the switch was **Leave blank and flag**. Their remainder counts as nothing, so the estimate may be low. | Type a remainder (0 if you expect nothing more), or choose **Fill straight-line**. |
| **Straight-line estimates (not entered by you)** (screen), with each head shown as `remainder ... (estimate)`, and **STRAIGHT-LINE ESTIMATES (remainder NOT entered by you ...)** (workbook) | The switch was **Fill straight-line** and these heads had an empty remainder. The figure was calculated, not typed. | Replace it with your own figure if you have a better one. |
| **Flag -- N undated capital-gains item(s)** (screen) and **UNDATED CAPITAL GAINS ITEMS** (workbook) | Capital-gains lines with no sale date. They get no s.234C first-proviso relief. | Add the sale dates if you know them. |

Where a computation figure includes a straight-line remainder, the workbook marks
its label with **[includes straight-line estimate]** and colours the cell. A head
you typed a figure for, including 0, is never marked. If every head has a typed
remainder, nothing is marked. When there is nothing to flag, the Flags sheet says
**All recurring heads have a projected remainder.**

### Reading the instalment sheets

Each **Instalments** sheet starts with **Tax due on returned income (= Tax
liability - TDS to date)** and then one row per instalment, with these columns:

**Instalment**, **Due date**, **Required %**, **Excluded (s.234C 1st proviso)**,
**Required (cumulative)**, **Paid (cumulative)**, **Shortfall** and **Interest u/s
234C accrued**.

The instalments are due on 15 June, 15 September, 15 December and 15 March
(15 March falls in the following calendar year). **Shortfall** is the required
cumulative amount less the cumulative amount paid. The screen's result text does
not show the shortfall or the interest; read them in the workbook.

---

## 4. Each instalment round

Each time an instalment comes round:

1. Open **GnuCash > ITR > Advance Tax**, press **Refresh**, pick last time's
   estimate in **Saved estimate** and press **Load**.
2. Set **As of** to today's date.
3. Update every **actual to date** box, **TDS credited to date**, **Other sources**
   and the capital gains lines. Revisit each remainder: type a new figure, or leave
   it empty and use the **Blank remainders** switch.
4. Add the payment you have just made to **Advance tax paid**, as a new line
   `YYYY-MM-DD = amount`. Keep the earlier lines.
5. Press **Compute + build workbook**. Check the flag lines in the result.
6. Open the workbook's **Instalments** sheet for the regime you are following. On
   the row of the next instalment, **Shortfall** is the amount still needed to be
   paid by its **Due date**.
7. Press **Save estimate** with the same name in **Save as**, so that next round
   starts from these figures. Use a new name instead if you want to keep this
   round's version as well.

Saving again under the same name replaces the earlier file. If you want a record
of each round, save under a name that includes the round, for example
`Example Taxpayer 2025-26 Sep`.
