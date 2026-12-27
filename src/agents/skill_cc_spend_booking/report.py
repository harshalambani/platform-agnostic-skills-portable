"""The run result text and the Excel workbook for the card-spend booking skill.

Block order in the text (decision: payments without a statement first;
  a stopped AI pass, with its Suspense count, comes before all of them):
  0. RED FLAG (CC-40): a CRED payment email names a different card than the payment is routed to (held)
  1. RED FLAG: bank payments to Credit Card Payment that match no statement
  2. fees booked
  3. large spends (possible assets)
  4. statements refused / not settled / partly settled
  5. EMI rows: not booked, awaiting decision
  6. issues, then the headline, the CCP tie-out and the counts
The headline never says "completed successfully" while anything above is open.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from agents import fin_year, safe_cells
from . import journal as J
from .matcher import CLOSED_STATUSES, S_CSV_PRIOR, BookPayment


def csv_label(st) -> str:
    return f"CSV export {st.card} {st.label}"


def money(v) -> str:
    return f"{v:,.2f}"


@dataclass
class RunReport:
    label: str = ""
    threshold: float = 0.0
    threshold_source: str = ""                                  # CC-14: which value applied
    cred_max: float = 0.0                                       # CC-31: the CRED tolerance of this run (rupees)
    cred_max_source: str = ""                                   # CC-31: "default" or "entities.yaml"
    unpaid_why: dict = field(default_factory=dict)              # CC-32: id(Statement) -> why the next statement paid nothing
    ccp_path: str = ""
    entity: str = ""
    journals: list = field(default_factory=list)
    settlements: list = field(default_factory=list)
    pairings: list = field(default_factory=list)
    unmatched_payments: list = field(default_factory=list)      # [(BookPayment, reason)]
    ambiguous: list = field(default_factory=list)
    lines_unmatched: list = field(default_factory=list)
    refused: list = field(default_factory=list)                 # [(Statement, TieOut)]
    tie_results: dict = field(default_factory=dict)             # id(Statement) -> its real tie-out result
    awaiting: list = field(default_factory=list)                # Statements not yet paid (no later statement)
    unpaid: list = field(default_factory=list)                  # Statements with a later statement but no payment
    partly_booked: list = field(default_factory=list)           # [(Statement, reason)]
    untied: list = field(default_factory=list)                  # CC-26: [(Statement, TieOut)] imported although the tie-out did not pass
    view_statements: list = field(default_factory=list)         # CC-23: PDF statements read in the range
    view_per_statement: dict = field(default_factory=dict)      # CC-23: id(statement) -> journals (read-only view input)
    cred_email: object = None                           # CC-40: EmailResult, None when no folder was given
    cred_email_held: list = field(default_factory=list) # CC-40: payments held (not booked) after a card clash
    view_pool: list = field(default_factory=list)               # CC-23: bank payments considered (BookPayment)
    view_range: tuple = ()                                      # CC-23: (start, end) of the run
    csv_pairings: list = field(default_factory=list)            # CC-27: Pairings of CSV payment rows with bank payments
    csv_lines_unmatched: list = field(default_factory=list)     # CC-27: CSV payment rows with no bank payment
    csv_ties: list = field(default_factory=list)                # CC-24: [(Statement, TieOut)] CSV exports read whole
    csv_refused: list = field(default_factory=list)             # CC-24: [(file name, reason)] CSV exports that book nothing
    held: list = field(default_factory=list)                    # CC-30: [(file name, card, reason)] statements whose period was not read (ranged run)
    emi: dict = field(default_factory=dict)
    emi_interest_reason: str = ""
    issues: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    statements_read: int = 0
    statements_reused: int = 0      # CC-37: kept read results reused this run
    statements_fresh: int = 0       # CC-37: statements read from the PDF this run
    tie: dict = field(default_factory=dict)
    output_csv: str = ""
    output_xlsx: str = ""
    errors: list = field(default_factory=list)
    ai_stop: str = ""                    # CC-11: why the mapper's AI pass stopped ("" = it did not)
    ai_stop_suspense: int = 0            # rows that went to Suspense because it stopped
    splits: list = field(default_factory=list)          # CC-39: one record per statement booked to a card sub-account
    split_refused: list = field(default_factory=list)   # CC-39: [(Settlement, sub-account, why)] books nothing
    pool_failure: str = ""                              # CC-39: the pool tie-out did not tie; no import file is written
    prepayments: list = field(default_factory=list)     # CC-29: [(BookPayment, Journal)] marked this run
    prepaid_earlier: list = field(default_factory=list) # CC-29: payments whose prepayment row is already in the book
    unmatched_codes: dict = field(default_factory=dict) # CC-29: payment guid -> the code that marks it

    @property
    def ready(self) -> list:
        return [j for j in self.journals if j.status in J.WRITTEN]

    @property
    def flagged(self) -> list:
        """IMP-15 4b: written to the import file, but a look-alike is already in the book."""
        return [j for j in self.journals if j.status == J.ST_POSSIBLY]

    @property
    def withheld(self) -> list:
        return [j for j in self.journals if j.status not in (J.WRITTEN + (J.ST_BOOKED,))]

    @property
    def unmatched_total(self) -> float:
        return round(sum(p.amount for p, _r in self.unmatched_payments), 2)

    @property
    def nothing_new(self) -> bool:
        """UI-63: True only when no journal is ready BECAUSE the book already holds them all. Anything
        that keeps the run open (held back, unmatched, withheld, tie-out off ...) makes this False, and
        so does a run that found nothing booked at all."""
        if self.ready or self.open_items:
            return False
        return (any(j.status == J.ST_BOOKED for j in self.journals)
                or bool(self.prepaid_earlier and (self.statements_read or self.csv_ties)))

    @property
    def open_items(self) -> bool:
        """True while anything stops the run from being called a success."""
        return bool(self.ai_stop or self.pool_failure or self.split_refused or self.issues or self.unmatched_payments or self.lines_unmatched or self.ambiguous
                    or self.cred_email_held or (self.cred_email is not None and self.cred_email.open_count) or self.refused or self.untied or self.csv_refused or self.held or self.csv_lines_unmatched or self.unpaid or self.partly_booked or self.withheld or self.flagged
                    or (self.emi and self.emi.get("rows"))
                    or any(s.status not in CLOSED_STATUSES for s in self.settlements)
                    or abs(self.tie.get("other", 0.0)) > self.tie.get("tol", 0.5))


def _covers_a_financial_year(start, end) -> bool:
    for y in range(start.year - 1, end.year + 1):
        first, last = fin_year.bounds(y)
        if start <= first and end >= last:
            return True
    return False


def payment_statement_view(rep: RunReport):
    """CC-23: a read-only view built from data the run already holds. Returns (range_line, rows, unknown).
    rows: one dict per statement; unknown: bank payments no statement line took, by month. Books nothing."""
    if not rep.view_range:
        return "", [], []
    start, end = rep.view_range
    range_line = ""
    if not _covers_a_financial_year(start, end):
        range_line = (f"This view covers {start:%d %b %Y} to {end:%d %b %Y} only, "
                      f"not the whole financial year.")
    by_target = {}
    for s in rep.settlements:
        if s.target is not None and s.pairings:
            by_target[id(s.target)] = s
    bad_lines = {}
    for ln in list(rep.lines_unmatched) + list(rep.csv_lines_unmatched):
        bad_lines.setdefault(id(ln.stmt), []).append(ln)
    for a in rep.ambiguous:
        ln = a.get("line") if isinstance(a, dict) else None
        if ln is not None:
            bad_lines.setdefault(id(ln.stmt), []).append(ln)
    csv_pay = {}
    for pr in rep.csv_pairings:
        csv_pay.setdefault(id(pr.line.stmt), []).extend(pr.payments)
    awaiting = {id(s) for s in rep.awaiting}
    entries = [(st, "PDF") for st in rep.view_statements] + [(st, "CSV export") for st, _t in rep.csv_ties]
    rows = []
    for st, src in entries:
        if st.period is None:
            continue
        s0, e0 = st.period
        if e0 < start or s0 > end:
            continue
        js = rep.view_per_statement.get(id(st))
        if js is None:
            book = "not assessed (statement not settled in this run)"
        elif not js:
            book = "nothing to book"
        elif all(j.status == J.ST_BOOKED for j in js):
            book = "all rows"
        elif any(j.status == J.ST_BOOKED for j in js):
            book = "some rows"
        else:
            book = "none"
        printed = [r for r in st.parsed.rows if r.kind == "payment" and r.direction == "Cr"]
        if src == "PDF":
            s = by_target.get(id(st))
            paid = list(s.payments) if s else []
            due = s.due if s else None
        else:
            s, paid, due = None, list(csv_pay.get(id(st), [])), None
        gaps = []
        if src == "PDF" and not paid:
            gaps.append("statement with no payment" + (" (latest statement, payment may not be due yet)"
                                                      if id(st) in awaiting else ""))
        if src != "PDF" and not printed:
            gaps.append("statement with no payment")
        if id(st) in bad_lines:
            gaps.append("payment line with no bank payment")
        rows.append({"card": st.card, "month": f"{e0:%b %Y}", "label": st.label, "source": src, "book": book,
                     "due": due, "printed": [(r.date, r.amount) for r in printed],
                     "paid": [(p.date, p.amount) for p in paid], "gap": "; ".join(gaps) or "none",
                     "_k": (st.card, s0)})
    rows.sort(key=lambda r: r["_k"])
    taken = {p.guid for s in rep.settlements for p in s.payments}
    taken |= {p.guid for pr in rep.csv_pairings for p in pr.payments}
    taken |= {p.guid for pr in rep.pairings for p in pr.payments}
    unknown = sorted(((p.date, p.amount) for p in rep.view_pool
                      if p.in_range and start <= p.date <= end and p.guid not in taken))
    return range_line, rows, unknown


def _ds(pairs) -> str:
    return ", ".join(f"{d:%d %b %Y} {money(a)}" for d, a in pairs) or "-"


def payment_statement_block(rep: RunReport) -> str:
    range_line, rows, unknown = payment_statement_view(rep)
    if not rows and not unknown:
        return ""
    out = ["Payments and statements by card:"]
    if range_line:
        out.append(f"  {range_line}")
    cur = None
    for r in rows:
        if r["card"] != cur:
            cur = r["card"]
            out.append(f"  {cur}")
        out.append(f"    {r['month']} | {r['source']} | in the book: {r['book']} | payment lines: {_ds(r['printed'])}"
                   f" | bank payments matched: {_ds(r['paid'])} | gap: {r['gap']}")
    if unknown:
        out.append("  Card not known (bank payments no statement line took; never assigned to a card by guessing)")
        by_month = {}
        for d, a in unknown:
            by_month.setdefault(f"{d:%b %Y}", []).append((d, a))
        for m, pairs in by_month.items():
            out.append(f"    {m} | {_ds(pairs)}")
    return "\n".join(out)


def email_clash_block(rep: RunReport) -> str:
    """CC-40: first thing the reader sees. The payment is held: nothing is booked for it."""
    res = rep.cred_email
    if res is None or not res.held:
        return ""
    out = []
    for t in res.held:
        p, em = t.payment, t.email
        out.append(f"RED FLAG: the {p.date:%d %b %Y} bank payment of {money(p.amount)} was NOT booked (held). "
                   f"The CRED payment email {em.name} names card {t.card}, but the payment is routed to "
                   f"{', '.join(t.routed)}. Check which card was paid, then fix the card list or the narration.")
    return "\n".join(out)


def email_block(rep: RunReport) -> str:
    """CC-40: evidence summary. Emails confirm a routing; they never create or change a booking."""
    res = rep.cred_email
    if res is None:
        return ""
    out = [f"CRED PAYMENT EMAILS (evidence only; nothing is booked from them): "
           f"{len(res.confirmed)} of {res.n_debits} bank payments confirmed by email; "
           f"{res.n_emails} readable email(s), {len(res.skipped)} file(s) skipped"]
    for name, why in res.skipped:
        out.append(f"  skipped: {name} ({why})")
    for name, why in res.unreadable:
        out.append(f"  UNREADABLE: {name} ({why})")
    for em, why in res.unmatched_emails:
        out.append(f"  email not matched: {em.name} | {money(em.amount)} paid {em.pay_date:%d %b %Y} | {why}")
    for ems, pays in res.ambiguous:
        out.append("  AMBIGUOUS, none tied: emails " + ", ".join(f"{e.name} ({money(e.amount)})" for e in ems)
                   + " and debits " + ", ".join(f"{p.date:%d %b %Y} {money(p.amount)}" for p in pays))
    for p in res.unmatched_debits:
        out.append(f"  debit with no email: {p.date:%d %b %Y} | {money(p.amount)} | basis: {res.basis.get(p.guid, '')}")
    for t in res.confirmed:
        out.append(f"  confirmed: {t.payment.date:%d %b %Y} | {money(t.payment.amount)} | {t.card} | basis: email-confirmed")
    for t in res.ties:
        if t.status == "unrouted":
            out.append(f"  email names {t.card} for the {t.payment.date:%d %b %Y} payment of {money(t.payment.amount)}, "
                       f"which no statement line or narration routes to a card; nothing changed")
    return "\n".join(out)


def pool_block(rep: RunReport) -> str:
    """CC-39: the first thing the reader sees when the pool does not tie or a card's sub-account was refused."""
    out = []
    if rep.pool_failure:
        out.append("RED FLAG: the Credit Card Payment pool does not tie, so NO import file was written. "
                   f"{rep.pool_failure}. Nothing is booked until this is explained.")
    for s, sub, why in rep.split_refused:
        out.append(f"RED FLAG: {s.target.card} {s.target.label} was NOT booked: its card sub-account {sub} "
                   f"cannot be used ({why}). Fix the account on the Cards screen or in the book; the statement "
                   f"is not booked against {rep.ccp_path} instead.")
    return "\n".join(out)


def red_flag_block(rep: RunReport) -> str:
    if not rep.unmatched_payments:
        return ""
    lines = [f"RED FLAG: {len(rep.unmatched_payments)} bank payment(s) to {rep.ccp_path} match no statement "
             f"(total {money(rep.unmatched_total)}). Money left the bank for a card and no spend is booked "
             f"against it. Nothing here was matched to the nearest statement."]
    for p, reason in sorted(rep.unmatched_payments, key=lambda x: (x[0].date, x[0].amount)):
        code = rep.unmatched_codes.get(p.guid)
        lines.append(f"  {p.date:%d %b %Y} | {p.bank_account or 'bank account not found'} | {money(p.amount)} | "
                     f"{'CRED' if p.cred else 'direct'} | {reason}"
                     + (f" | corporate card prepayment code: {code}" if code else ""))
    if rep.unmatched_codes:
        lines.append("  To book a payment above as a corporate card prepayment, paste its code into "
                     "'Corporate card prepayments' and run again. Nothing is marked for you.")
    return "\n".join(lines)


def prepay_block(rep: RunReport) -> str:
    if not rep.prepayments and not rep.prepaid_earlier:
        return ""
    lines = []
    if rep.prepayments:
        lines.append(f"Corporate card prepayments marked ({len(rep.prepayments)}): each is Dr "
                     f"{rep.prepayments[0][1].account} / Cr {rep.ccp_path} for the payment amount.")
        for p, j in rep.prepayments:
            lines.append(f"  {p.date:%d %b %Y} | {money(p.amount)} | {j.status}")
    if rep.prepaid_earlier:
        lines.append(f"Already booked as prepayments earlier ({len(rep.prepaid_earlier)}): left out of the matching.")
    return "\n".join(lines)


def ai_stop_block(rep: RunReport) -> str:
    """CC-11: a stopped AI pass is the first thing the reader sees, with its Suspense count."""
    if not rep.ai_stop:
        return ""
    return (f"RED FLAG: the AI pass stopped - {rep.ai_stop}. {rep.ai_stop_suspense} row(s) went to Suspense "
            f"instead of an account, waiting for a re-run or hand-mapping. What was mapped before it stopped "
            f"is kept, and a re-run reuses the AI answers already given. Fix the cause (see the reason), "
            f"then run again; this result is NOT a plain success.")


def fee_block(rep: RunReport) -> str:
    fees = [j for j in rep.journals if j.kind in (J.K_FEE, J.K_FEE_REV) and j.status in J.WRITTEN]
    if not fees:
        return ""
    t = J.fee_totals(rep.journals)
    lines = [f"FEES BOOKED ({t['count']}): charged {money(t['fees'])}, reversed {money(t['reversals'])}, "
             f"net {money(t['net'])} (EMI interest is not in this total; EMI processing fee and GST are)"]
    for j in sorted(fees, key=lambda x: (x.card, x.real_date)):
        tail = f" (reverses {j.paired_with})" if j.paired_with else ""
        lines.append(f"  {j.card} | {j.real_date:%d %b %Y} | {J.KIND_LABEL[j.kind]} | {j.raw_description[:50] or j.description[:50]} "
                     f"| {money(j.amount)}{tail}")
    return "\n".join(lines)


def large_spend_block(rep: RunReport) -> str:
    flagged = [j for j in rep.journals if j.flag]
    if not flagged:
        return ""
    lines = [f"LARGE SPENDS ({len(flagged)}) of {money(rep.threshold)} or more - {J.LARGE_SPEND_FLAG}. "
             f"Mapped as usual, never moved to an asset account:"]
    for j in sorted(flagged, key=lambda x: (x.real_date, x.card)):
        lines.append(f"  {j.card} | {j.real_date:%d %b %Y} | {j.raw_description[:50]} | {money(j.amount)} | "
                     f"{j.account or 'no account'} | {j.status}")
    return "\n".join(lines)


def not_tied_block(rep: RunReport) -> str:
    """CC-26: the first thing the reader sees. These statements did not tie out, their rows are in the
    import file anyway, and the reader must check them before importing."""
    if not rep.untied:
        return ""
    lines = [f"NOT TIED - IMPORTED, CHECK BEFORE IMPORT: {len(rep.untied)} statement(s) did not tie out. "
             f"Their rows are in the import file (and marked NOT TIED in the workbook); the gap may be a row "
             f"the reader missed or misread."]
    for st, t in rep.untied:
        n = sum(1 for j in rep.journals if j.untied and j.card == st.card and j.statement == st.label)
        lines.append(f"  {st.card} {st.label}: {t.result}; {t.gap or t.note}"
                     + (f"; difference {money(t.difference)}" if t.difference else "")
                     + f"; {n} journal(s) from it in the import file")
    return "\n".join(lines)


def held_block(rep: RunReport) -> str:
    if not rep.held:
        return ""
    return ("STATEMENT PERIOD NOT FOUND - NOT INCLUDED (nothing booked from them; the run is NOT complete):\n" + "\n".join(
        f"  {name} | {card} | {why}" for name, card, why in rep.held))


def statement_block(rep: RunReport) -> str:
    out = []
    if rep.csv_ties:
        out.append("CSV EXPORTS (no balance tie-out; coverage and counts only):\n" + "\n".join(
            f"  CSV export {st.card} {st.label}: {t.note}; "
            f"{sum(1 for j in rep.journals if j.statement == csv_label(st))} journal(s)"
            for st, t in rep.csv_ties)
            + ("\n  The payment rows matched to bank payments are listed under CSV PAYMENT ROWS MATCHED TO BANK PAYMENTS."
               if rep.csv_pairings else ""))
    if rep.csv_refused:
        out.append("REFUSED CSV exports (nothing booked from them):\n" + "\n".join(
            f"  CSV export {name}: {why}" for name, why in rep.csv_refused))
    if rep.refused:
        out.append("REFUSED - statements that read 0 rows (nothing booked from them):\n" + "\n".join(
            f"  {st.card} {st.label}: {t.result}; {t.gap or t.note}" for st, t in rep.refused))
    partly = [s for s in rep.settlements if s.status == "PARTLY SETTLED"]
    if partly:
        out.append("PARTLY SETTLED - paid less than the statement total, its spends are not booked "
                   "(a NOT TIED statement is booked on its real dates; a CRED overage is booked):\n" + "\n".join(
            f"  {s.target.card} {s.target.label}: {s.reason}"
            + "".join(f"; CRED overage {money(pr.overage)} booked (Dr CCP / Cr Drawings)"
                      for pr in s.pairings if pr.overage > 0.004) for s in partly))
    other = [s for s in rep.settlements if s.status not in ("SETTLED", "PARTLY SETTLED", S_CSV_PRIOR)]
    if other:
        out.append("PAYMENTS THAT DID NOT SETTLE A STATEMENT IN THIS RUN:\n" + "\n".join(
            f"  {(s.target or s.paid_on).card} {(s.target or s.paid_on).label}: {s.status} - {s.reason}"
            for s in other))
    if rep.unpaid:
        _untied_ids = {id(st) for st, _t in rep.untied}
        _mixed = any(id(st) in _untied_ids for st in rep.unpaid)
        out.append("NOT SETTLED - a later statement exists but no payment was matched for it, nothing booked"
                   + (" (a NOT TIED statement is booked on its real dates):\n" if _mixed else ":\n") + "\n".join(
            f"  {st.card} {st.label} - " + rep.unpaid_why.get(id(st), "the later statement shows no payment")
            + ("; NOT TIED, so its rows are booked on their real dates (see NOT TIED above)"
               if id(st) in _untied_ids else "")
            for st in rep.unpaid))
    x35 = [pr for s in rep.settlements for pr in s.pairings if pr.note] + [pr for pr in rep.csv_pairings if pr.note]
    if x35:
        out.append("PAIRED ACROSS CARDS (CC-35):\n" + "\n".join(
            f"  {pr.line.stmt.card} {pr.line.date:%d %b %Y} {money(pr.line.amount)} <- "
            + ", ".join(f"{p.date:%d %b %Y} {money(p.amount)}" for p in pr.payments) + f": {pr.note}"
            for pr in x35))
    csvp = [s for s in rep.settlements if s.status == S_CSV_PRIOR]
    if csvp:
        out.append("PAYMENTS OF STATEMENTS BOOKED FROM A CSV EXPORT (matched; nothing more to book):\n"
                   + "\n".join(f"  {s.paid_on.card} {s.paid_on.label}: {s.reason}" for s in csvp))
    if rep.awaiting:
        out.append("AWAITING PAYMENT (latest statement, not yet paid; nothing booked):\n" + "\n".join(
            f"  {st.card} {st.label}" for st in rep.awaiting))
    if rep.lines_unmatched:
        out.append("STATEMENT PAYMENT LINES WITH NO BANK PAYMENT IN THE BOOK:\n" + "\n".join(
            f"  {ln.stmt.card} {ln.date:%d %b %Y} {money(ln.amount)}" for ln in rep.lines_unmatched))
    if rep.csv_lines_unmatched:
        out.append("CSV PAYMENT ROWS WITH NO BANK PAYMENT IN THE BOOK (nothing booked for them):\n" + "\n".join(
            f"  CSV export {ln.stmt.card} {ln.date:%d %b %Y} {money(ln.amount)}" for ln in rep.csv_lines_unmatched))
    if rep.csv_pairings:
        out.append("CSV PAYMENT ROWS MATCHED TO BANK PAYMENTS (source CSV; confirms the payment, books only a CRED overage):\n"
                   + "\n".join(
            f"  CSV export {pr.line.stmt.card} {pr.line.date:%d %b %Y} {money(pr.line.amount)} <- "
            + ", ".join(f"{p.date:%d %b %Y} {money(p.amount)}" for p in pr.payments)
            + (f"; CRED overage {money(pr.overage)} booked (Dr CCP / Cr Drawings)" if pr.overage > 0.004 else "")
            for pr in rep.csv_pairings))
    if rep.ambiguous:
        out.append("AMBIGUOUS payments (not matched, never guessed):\n" + "\n".join(
            "  " + (f"{a['line'].stmt.card} line {a['line'].date:%d %b %Y} {money(a['line'].amount)}: "
                    if a["line"] is not None else "")
            + f"{a['reason']} ({', '.join(f'{p.date:%d %b} {money(p.amount)}' for p in a['payments'])})"
            for a in rep.ambiguous))
    if rep.flagged:
        out.append("CHECK BEFORE IMPORT - possibly already in the book (these ARE in the CSV; none was left out):\n" + "\n".join(
            f"  {j.card} {j.real_date:%d %b %Y} {j.raw_description[:40] or j.description[:40]} {money(j.amount)}: "
            f"{j.why}" for j in rep.flagged))
    if rep.withheld:
        out.append("WITHHELD journals (not in the CSV):\n" + "\n".join(
            f"  {j.card} {j.real_date:%d %b %Y} {j.raw_description[:40] or j.description[:40]} {money(j.amount)}: "
            f"{j.status}{' - ' + j.why if j.why else ''}" for j in rep.withheld))
    if rep.partly_booked:
        out.append("PARTLY BOOKED (never presented as settled):\n" + "\n".join(
            f"  {st.card} {st.label}: {why}" for st, why in rep.partly_booked))
    return "\n\n".join(out)


def emi_block(rep: RunReport) -> str:
    rows = (rep.emi or {}).get("rows") or []
    booked = [j for j in rep.journals if j.emi and j.status in J.WRITTEN]
    lines = []
    if booked:
        if all(j.emi_validated for j in booked):
            lines.append(f"EMI ROWS BOOKED ({len(booked)}) - HSBC instalment rows: principal as spend, "
                         f"interest to the EMI interest account, fee and GST as fees")
        else:
            lines.append(f"EMI ROWS BOOKED ({len(booked)}) - {J.EMI_UNVALIDATED}")
        for j in booked:
            lines.append(f"  {j.card} | {j.real_date:%d %b %Y} | {J.KIND_LABEL[j.kind]} | "
                         f"{j.raw_description[:50]} | {money(j.amount)} | {j.account}")
    interest = (rep.emi or {}).get("interest") or {}
    interest_lines = []
    if interest:
        interest_lines.append("  EMI interest (its own subtotal, not a fee):")
        for (card, fy), v in interest.items():
            interest_lines.append(f"    {card} | FY {fy} | {money(v)}")
    expl = (rep.emi or {}).get("explained") or 0
    if expl:
        interest_lines.append(f"  EMI offset legs (instalment credits, loan conversion credits): {expl} - "
                              f"understood, never booked")
    if not rows:
        return "\n".join(lines + interest_lines)
    if rep.emi_interest_reason and any(r.kind == "emi_interest" for r in rows):
        lines.append(f"EMI INTEREST NOT BOOKED - {rep.emi_interest_reason}. Nothing was guessed and it was not "
                     f"sent to Bank Service Charge or the mapper.")
    lines.append(f"{J.EMI_UNBOOKED_TITLE.upper()} ({len(rows)}):")
    for r in rows:
        when = r.date.strftime("%d %b %Y") if r.date else "undated"
        extra = f" | {r.instalment}" if getattr(r, "instalment", "") else ""
        lines.append(f"  {r.card} | {r.period} | {when} | {r.kind} | {r.description[:50]}{extra} | "
                     f"{money(r.amount)} {r.direction}")
    return "\n".join(lines + interest_lines)


def tie_block(rep: RunReport) -> str:
    t = rep.tie
    if not t:
        return ""
    lines = ["Credit Card Payment (CCP) tie-out for the range:",
             f"  before (book, as it stands): {money(t['before'])}",
             f"  these journals: {money(t['effect'])}",
             f"  after: {money(t['after'])}  <- residual",
             f"    of which payments with no statement: {money(t['unmatched'])}",
             f"    of which payments on statements not booked: {money(t['not_booked'])}",
             f"    other: {money(t['other'])}"]
    if "parent_effect" in t and (t.get("subs_effect") or t.get("subs_before") or rep.splits):
        lines.append("  Parent + card sub-accounts (CC-39): the pool must change by what the parent alone would have:")
        lines.append(f"    parent {rep.ccp_path}: these journals {money(t['parent_effect'])}")
        for pth, v in t["subs_effect"].items():
            lines.append(f"    sub-account {pth}: these journals {money(v)}")
        lines.append(f"    parent + sub-accounts: {money(t['effect'])}; parent alone, unsplit: {money(t['old_effect'])}; "
                     f"difference {money(t['pool_gap'])} -> {'TIES' if t.get('pool_ok') else 'DOES NOT TIE'}")
    for d, text, amt in t.get("other_lines") or []:
        lines.append(f"      {d:%d %b %Y} " if d else "      ")
        lines[-1] += f"{text[:60]}: {money(amt)}"
    return "\n".join(lines)


def build_message(rep: RunReport) -> str:
    parts = []
    if rep.nothing_new:
        first = "Nothing new to book: every journal that can be booked now is already in GnuCash."
        if rep.awaiting:
            first += f" {len(rep.awaiting)} statement(s) wait for their payment and are booked after it."
        parts.append(first)
    elif not rep.ready and not rep.open_items:          # UI-64: never open without a reason
        parts.append(f"Nothing to import yet: {len(rep.awaiting)} statement(s) wait for their payment and are "
                     f"booked after it." if rep.awaiting else
                     "Nothing to import: no card journal was found for this range. Check the dates and the "
                     "statement folder.")
    for block in (email_clash_block(rep), pool_block(rep), held_block(rep), not_tied_block(rep), ai_stop_block(rep), red_flag_block(rep),
                  email_block(rep), prepay_block(rep), fee_block(rep), large_spend_block(rep), statement_block(rep),
                  emi_block(rep)):
        if block:
            parts.append(block)
    if rep.issues:
        parts.append("Issues:\n" + "\n".join(f"  - {i}" for i in rep.issues))
    n_ready = len(rep.ready)
    if rep.open_items:
        n = (1 if rep.ai_stop else 0) + len(rep.issues) + len(rep.unmatched_payments) + len(rep.refused) + len(rep.withheld) + len(rep.flagged) \
            + len(rep.lines_unmatched) + len(rep.ambiguous) + len(rep.unpaid) + len(rep.partly_booked)             + len(rep.csv_refused) + len(rep.untied) + len(rep.csv_lines_unmatched) \
            + len(rep.split_refused) + (1 if rep.pool_failure else 0)
        if rep.cred_email is not None:
            n += rep.cred_email.open_count
        n += sum(1 for s in rep.settlements if s.status not in CLOSED_STATUSES)
        head = f"Credit card spend booking NOT complete: {max(n, 1)} open item(s) above."
    else:
        head = "Credit card spend booking completed successfully."
    parts.append(head)
    tb = tie_block(rep)
    if tb:
        parts.append(tb)
    pv = payment_statement_block(rep)
    if pv:
        parts.append(pv)
    parts.append(f"Range run: {rep.label}" + (f" | entity {rep.entity}" if rep.entity else ""))
    if rep.threshold_source:
        parts.append(f"Large-spend limit: {money(rep.threshold)} (from {rep.threshold_source})")
    if rep.cred_max_source:
        parts.append(f"CRED tolerance: {rep.cred_max:g} rupees ({rep.cred_max_source})")
    ready_n = n_ready
    booked_n = sum(1 for j in rep.journals if j.status == J.ST_BOOKED)
    parts.append(f"{ready_n} journal(s) ready to import" + (f", {booked_n} already booked" if booked_n else "")
                 + f" from {sum(1 for s in rep.settlements if s.status == 'SETTLED')} settled statement(s); "
                 f"{rep.statements_read} statement(s) read in the range"
                 + (f" and {len(rep.csv_ties)} CSV export(s)" if rep.csv_ties else ""))
    if rep.statements_reused or rep.statements_fresh:
        parts.append(f"Statement reads: {rep.statements_reused} reused from the earlier run, "
                     f"{rep.statements_fresh} read fresh")
    if rep.skipped:
        parts.append(f"Skipped: not a statement ({len(rep.skipped)}):\n" + "\n".join(f"  {d}" for d in rep.skipped))
    if rep.duplicates:
        parts.append("Duplicate statements:\n" + "\n".join(f"  {d}" for d in rep.duplicates))
    parts.append(f"Output: {rep.output_csv}" if rep.output_csv else "No import file written: nothing is ready to import.")
    if rep.output_xlsx:
        parts.append(f"Workbook: {rep.output_xlsx}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------

def statement_rows(rep: RunReport) -> list:
    """CC-09: ONE row per statement, with its real tie-out result. A REFUSED statement is never
    also listed as PASS (it used to appear once as refused and again, as a settled target, as PASS)."""
    rows: dict = {}

    def row(st):
        r = rows.get(id(st))
        if r is None:
            res = rep.tie_results.get(id(st), "")
            r = rows[id(st)] = [st.card, st.label, res, "", ""]
        return r

    for st, t in list(rep.refused) + list(rep.untied):
        r = row(st)
        r[2], r[4] = t.result, t.gap or t.note
    for st, t in rep.csv_ties:
        r = rows[id(st)] = [st.card, f"CSV export {st.label}", t.result, "n/a (CSV export)", t.note]
    for name, why in rep.csv_refused:
        rows[("csv", name)] = ["", f"CSV export {name}", "REFUSED (CSV export)", "", why]
    for s in rep.settlements:
        if s.target:
            r = row(s.target)
            r[3], r[4] = s.status, "; ".join(x for x in (r[4], s.reason) if x)
    for st in rep.awaiting:
        row(st)[3] = "AWAITING PAYMENT"
    for st in rep.unpaid:
        r = row(st)
        r[3], r[4] = "NOT SETTLED", rep.unpaid_why.get(id(st), "later statement shows no payment")
    return [tuple(r) for r in rows.values()]


def write_workbook(rep: RunReport, path: str) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()

    def sheet(title, header, rows, first=False):
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append(list(r))
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 70)
        return ws

    if rep.untied:
        sheet("NOT TIED", ["Card", "Statement", "Tie-out", "Difference", "Detail", "Journals in the import"],
              [(st.card, st.label, t.result, t.difference, t.gap or t.note,
                sum(1 for j in rep.journals if j.untied and j.card == st.card and j.statement == st.label))
               for st, t in rep.untied], first=True)
    sheet("Journals",
          ["Num", "Kind", "Date booked", "Statement date", "Description", "Debit account", "Credit account",
           "Amount", "Card", "Statement", "Status", "Why / note", "Large spend flag", "Confidence", "Match reason",
           "Tie-out"],
          [(j.num, J.KIND_LABEL[j.kind], j.date, j.real_date, j.description,
            j.account if j.side == "W" else (j.transfer or rep.ccp_path),
            (j.transfer or rep.ccp_path) if j.side == "W" else j.account,
            j.amount, j.card, j.statement, j.status, "; ".join(x for x in (j.why, j.note) if x), j.flag,
            j.confidence, j.match_reason, "NOT TIED" if j.untied else "") for j in rep.journals],
          first=not rep.untied)
    sheet("Payments without statement",
          ["Date", "Bank account", "Amount", "CRED / direct", "Reason"],
          [(p.date, p.bank_account, p.amount, "CRED" if p.cred else "direct", why)
           for p, why in sorted(rep.unmatched_payments, key=lambda x: (x[0].date, x[0].amount))])
    sheet("Payments matched",
          ["Statement with the payment line", "Line date", "Line amount", "Bank date(s)", "Bank amount", "Match",
           "CRED overage", "Settles statement", "Result"],
          [(f"{s.paid_on.card} {s.paid_on.label}", pr.line.date, pr.line.amount,
            ", ".join(f"{p.date:%d %b %Y}" for p in pr.payments), sum(p.amount for p in pr.payments),
            pr.kind + ("; " + pr.note if pr.note else ""),
            pr.overage, f"{s.target.card} {s.target.label}" if s.target else "none read", s.status)
           for s in rep.settlements for pr in s.pairings]
          + [(f"CSV export {pr.line.stmt.card}", pr.line.date, pr.line.amount,
              ", ".join(f"{p.date:%d %b %Y}" for p in pr.payments), sum(p.amount for p in pr.payments), pr.kind,
              pr.overage, "CSV payment row (settles nothing)", "MATCHED (CSV)") for pr in rep.csv_pairings])
    _rl, _vrows, _unk = payment_statement_view(rep)
    sheet("Payments and statements by card",
                ["Card", "Statement month", "Statement period", "Source", "In the book", "Payment due",
                 "Payment lines printed", "Bank payments matched", "Gap"],
                ([(_rl,) + ("",) * 8] if _rl else [])
                + [(r["card"], r["month"], r["label"], r["source"], r["book"], r["due"], _ds(r["printed"]),
                  _ds(r["paid"]), r["gap"]) for r in _vrows]
                + [("card not known", f"{d:%b %Y}", "", "bank", "", None, "", _ds([(d, a)]),
                    "bank payment with no statement line") for d, a in _unk])
    sheet("Large spends",
          ["Date", "Card", "Description", "Amount", "Account", "Flag", "Status"],
          [(j.real_date, j.card, j.raw_description, j.amount, j.account, j.flag, j.status)
           for j in rep.journals if j.flag])
    fees = [j for j in rep.journals if j.kind in (J.K_FEE, J.K_FEE_REV)]
    sheet("Fees", ["Date", "Card", "Kind", "Description", "Amount", "Paired with", "Status"],
          [(j.real_date, j.card, J.KIND_LABEL[j.kind], j.raw_description or j.description, j.amount, j.paired_with,
            j.status) for j in fees])
    emi_rows = (rep.emi or {}).get("rows") or []
    sheet("EMI rows not booked",
          ["Card", "Statement", "Date", "Kind", "Description", "Amount", "Direction"],
          [(r.card, r.period, r.date, r.kind, r.description, r.amount, r.direction) for r in emi_rows])
    sheet("EMI interest",
          ["Card", "Financial year", "EMI interest"],
          [(card, fy, v) for (card, fy), v in ((rep.emi or {}).get("interest") or {}).items()])
    sheet("Statements", ["Card", "Statement", "Tie-out", "Settlement", "Detail"], statement_rows(rep))
    t = rep.tie or {}
    sheet("CCP tie-out", ["Line", "Amount"],
          [("Before (book as it stands; parent + sub-accounts)", t.get("before")), ("These journals", t.get("effect")),
           ("After (residual)", t.get("after")), ("Payments with no statement", t.get("unmatched")),
           ("Payments on statements not booked", t.get("not_booked")), ("Other", t.get("other"))]
          + [(f"  Other: {d:%d %b %Y} {text}" if d else f"  Other: {text}", amt)
             for d, text, amt in t.get("other_lines") or []]
          + ([("Parent: these journals", t.get("parent_effect"))]
             + [(f"Sub-account {pth}: these journals", v) for pth, v in (t.get("subs_effect") or {}).items()]
             + [("Parent + sub-accounts", t.get("effect")), ("Parent alone, unsplit", t.get("old_effect")),
                ("Difference (must be 0)", t.get("pool_gap"))] if "parent_effect" in t else []))
    sheet("Card sub-accounts", ["Card", "Statement", "Sub-account", "Bank payment date", "Moved amount", "Move status"],
          [(rec["card"], rec["statement"], rec["sub"], m.date, m.amount, m.status)
           for rec in rep.splits for m in rec["moves"]]
          + [(s.target.card, s.target.label, sub, "", "", f"REFUSED: {why}") for s, sub, why in rep.split_refused])
    sheet("Prepayments", ["Date", "Amount", "Debit account", "Credit account", "Status"],
          [(p.date, p.amount, j.account, rep.ccp_path, j.status) for p, j in rep.prepayments])
    sheet("Issues", ["Issue"], ([(f"AI pass stopped: {rep.ai_stop}; {rep.ai_stop_suspense} row(s) in Suspense",)]
                                if rep.ai_stop else []) + [(i,) for i in rep.issues])
    safe_cells.save_text_workbook(wb, path)
    return path
