"""
advance_tax_last_year.py -- last year's figures for the Advance Tax Estimator (ITR-28).

Reads last year's income per head, and last year's TDS by type, from one of two
places and hands them back as a LastYearFigures. Nothing here writes anything:
a filed return is only read, a book is only read.

  * the filed return (ITR JSON) -- tried first. The caller has already run
    check_return_guard (PAN and year) before it gets here.
  * last year's registered book -- only when no return is given, through the same
    schedule builders advance_tax.from_book uses.

Head mapping (the estimator head <- the figure read):
  salary        <- return PartB-TI Salaries (net chargeable)     | book build_salary.income_chargeable
  remuneration  <- return PartB-TI ProfBusGain TotProfBusGain     | book build_business.net
  rent          <- return PartB-TI IncomeFromHP (net)             | book build_house_property.income
  interest      <- return savings + term deposit + other interest | book savings + bank + NBFC + EPF taxable
                   (refund interest is left out of both)
Capital gains are never read from last year.

A head the source cannot give is None: it stays at 0 on the screen and is flagged.
Never filled from another place, never guessed.

TDS is read by type and turned into a rate per type (TDS of that type / last year's
income of that type). TDS that cannot be assigned to a type is kept as "unassigned"
and counts at last year's amount, with a flag. TCS is its own line.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import advance_tax as adv

NOT_EXTRACTED = "NOT-EXTRACTED"

#: TDS section -> TDS type. Anything not listed here is unassigned.
_SECTION_TYPE = {
    "192": "salary", "192A": "salary",
    "194T": "remuneration",
    "194I": "rent", "194IB": "rent", "194I(A)": "rent", "194I(B)": "rent",
    "194A": "interest", "193": "interest",
    "194": "dividend",
}

HEAD_LABELS = {
    "salary": "Salary", "remuneration": "Remuneration + interest on capital (PGBP)",
    "rent": "House property (net)", "interest": "Other-sources interest",
}
TYPE_LABELS = {
    "salary": "Salary TDS", "remuneration": "Partner remuneration TDS (s.194T)",
    "rent": "Rent TDS", "interest": "Interest TDS", "dividend": "Dividend TDS (s.194)",
}


@dataclass
class LastYearFigures:
    source: str                                  # "return" | "book"
    heads: dict = field(default_factory=dict)    # head -> float, or None when there is no figure
    tds: dict = field(default_factory=dict)      # type, "tcs", "unassigned" -> last year's TDS
    base: dict = field(default_factory=dict)     # type -> last year's income of that type (or None)
    flags: list = field(default_factory=list)    # plain-words lines for the screen


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _section_type(section) -> str | None:
    return _SECTION_TYPE.get(str(section or "").strip().upper().replace(" ", ""))


# --------------------------------------------------------------------------
# the filed return
# --------------------------------------------------------------------------

def _interest_from_return(fr) -> float | None:
    so = getattr(fr, "schedule_os", {}) or {}
    if not so:
        return None
    keys = ("interest_sb", "interest_td") + (() if getattr(fr, "itr_form", "") == "ITR1" else ("interest_other",))
    vals = [_num(so.get(k)) for k in keys]
    return None if any(v is None for v in vals) else sum(vals)


def _dividend_from_return(fr) -> float | None:
    so = getattr(fr, "schedule_os", {}) or {}
    div = _num(so.get("dividend_gross"))
    if div is None:
        a, b = _num(so.get("dividend_oth_than_22e")), _num(so.get("dividend_22e"))
        if a is not None and b is not None:
            div = a + b
    return div


def from_return(fr) -> LastYearFigures:
    """Last year's figures from a parsed FiledReturn (ITR JSON). The caller must have
    passed it through check_return_guard first."""
    heads = getattr(fr, "heads", {}) or {}
    ly = LastYearFigures(source="return")
    ly.heads = {
        "salary": _num(heads.get("Salaries")),
        "remuneration": _num(getattr(fr, "business_income", None)),
        "rent": _num(heads.get("IncomeFromHP")),
        "interest": _interest_from_return(fr),
    }
    ly.base = {h: ly.heads[h] for h in adv.LAST_YEAR_HEADS}
    ly.base["dividend"] = _dividend_from_return(fr)

    tds = {t: 0.0 for t in adv.TDS_TYPES}
    tds["tcs"] = 0.0
    tds["unassigned"] = 0.0
    if not getattr(fr, "tds_rows_extracted", False):
        ly.flags.append("The return carries no TDS rows (a PDF, or none read): no last-year TDS was read.")
    for row in getattr(fr, "tds_rows", []) or []:
        amount = _num(row.get("claimed"))
        who = f"{row.get('section') or 'no section'} (TAN {str(row.get('tan'))[:4]}...)"
        if amount is None:
            ly.flags.append(f"TDS row {who}: the claimed amount was not read, so it is not counted.")
            continue
        kind = row.get("kind")
        t = "salary" if kind == "salary" else _section_type(row.get("section"))
        if t is None:
            tds["unassigned"] += amount
            ly.flags.append(f"TDS {amount:,.2f} under section {row.get('section') or '(none)'} "
                            "has no income type here; counted as unassigned at last year's amount.")
        else:
            tds[t] += amount
    tcs = _num(getattr(fr, "tcs_total", None))
    if tcs is not None:
        tds["tcs"] = tcs
    tds3 = _num((getattr(fr, "tds_totals", {}) or {}).get("tds3"))
    if tds3:
        tds["unassigned"] += tds3
        ly.flags.append(f"TDS of {tds3:,.2f} in the return's third TDS schedule has no income type here; "
                        "counted as unassigned at last year's amount.")
    ly.tds = tds
    _flag_missing(ly)
    return ly


# --------------------------------------------------------------------------
# last year's registered book (read only)
# --------------------------------------------------------------------------

def from_book(resolved, node_by_guid, book, fy: str, rules, regime: str = "new") -> LastYearFigures:
    """Last year's figures from the schedule builders advance_tax.from_book uses."""
    sch = adv.sch
    salary = sch.build_salary(resolved, node_by_guid, None, rules, regime)
    business = sch.build_business(resolved, node_by_guid)
    hp = sch.build_house_property(resolved, node_by_guid, rules)
    other = sch.build_other_sources(resolved, node_by_guid, book, fy, rules)
    paid = sch.build_taxes_paid(resolved, node_by_guid, rules, None, book, fy)

    ly = LastYearFigures(source="book")
    ly.heads = {
        "salary": salary.income_chargeable, "remuneration": business.net, "rent": hp.income,
        "interest": other.interest_sb + other.interest_bank + other.interest_nbfc + other.interest_epf_taxable,
    }
    ly.base = dict(ly.heads)
    ly.base["dividend"] = other.dividend_gross
    ly.tds = {
        "salary": paid.tds_salary, "remuneration": paid.tds_partner, "rent": 0.0,
        "interest": paid.tds_interest, "dividend": paid.tds_dividend,
        "tcs": paid.tcs, "unassigned": paid.tds_other,
    }
    if paid.tds_other:
        ly.flags.append(f"TDS of {paid.tds_other:,.2f} booked as other TDS has no income type here; "
                        "counted as unassigned at last year's amount.")
    _flag_missing(ly)
    return ly


def _flag_missing(ly: LastYearFigures) -> None:
    for h in adv.LAST_YEAR_HEADS:
        if ly.heads.get(h) is None:
            ly.flags.append(f"{HEAD_LABELS[h]}: no figure for last year from the {ly.source}; left at 0.")


# --------------------------------------------------------------------------
# putting the figures on an estimate
# --------------------------------------------------------------------------

def rates_from(ly: LastYearFigures) -> tuple[dict, dict, list]:
    """(rate in % per type, TDS per type incl. tcs/unassigned after moves, flags).

    A type with income and no TDS gets 0 %. A type with TDS but no usable income base cannot
    have a rate: its TDS moves to unassigned (counted at last year's amount) and is flagged."""
    tds = dict(ly.tds)
    rates: dict = {}
    flags: list = []
    for t in adv.TDS_TYPES:
        amount = tds.get(t, 0.0)
        base = ly.base.get(t)
        if amount and (base is None or base <= 0):
            tds["unassigned"] = tds.get("unassigned", 0.0) + amount
            tds[t] = 0.0
            rates[t] = 0.0
            flags.append(f"{TYPE_LABELS[t]} of {amount:,.2f} has no last-year income to take a rate from; "
                         "counted as unassigned at last year's amount.")
        elif not amount or base is None or base <= 0:
            rates[t] = 0.0
        else:
            rates[t] = round(amount / base * 100.0, 4)
    return rates, tds, flags


def apply(inp: "adv.EstimateInput", ly: LastYearFigures) -> list:
    """Switch the estimate to the last-year method and fill the four heads, the per-type
    TDS and the rates from `ly`. Capital gains, other sources, the actual boxes and the
    one-off and change boxes are not touched. Returns every flag line for the screen."""
    rates, tds, rate_flags = rates_from(ly)
    inp.method = adv.METHOD_LAST_YEAR
    for h in adv.LAST_YEAR_HEADS:
        value = ly.heads.get(h)
        getattr(inp, h).last_year = 0.0 if value is None else float(value)
        inp.ly_source[h] = ly.source if value is not None else "none"
    inp.ly_tds = tds
    inp.tds_rate_pct = rates
    return list(ly.flags) + rate_flags
