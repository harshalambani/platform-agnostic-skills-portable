"""
advance_tax.py -- mid-year Advance Tax Estimator (2026-08 advance-tax-estimator
work, PR1/engine).

Central design rule: there is exactly ONE tax core in this codebase
(tax_core.compute_tax_on), shared by the year-end ITR workbook
(schedules.compute_tax, a thin re-export) and this estimator. Nothing here
reimplements slab/surcharge/cess arithmetic.

Two populators build the same `EstimateInput` contract:
  * MANUAL  -- the caller constructs EstimateInput directly. No GnuCash book,
    mapping, registry, or Data/ access of any kind; works standalone.
  * FROM BOOK -- `from_book()` below, built on top of the existing
    schedules.py builders (build_salary/build_business/build_house_property/
    build_other_sources/build_capital_gains/build_taxes_paid), reading a
    caller-supplied `resolved`/`node_by_guid`/`book` for FY-to-date actuals.
    Every field it fills is still a plain, editable EstimateInput field --
    the populator does no additional resolution of its own.

Projection is explicit, never silent: each recurring head (salary,
remuneration, rent, interest) and TDS is a `ProjectedHead` with three boxes:
`actual_to_date`, `one_off` (the part of the actual that will not repeat) and
`change` (a plain addition or subtraction for the rest of the year). The rest
of the year is (actual - one_off) x days_remaining / days_elapsed + change and
the full year is actual + rest. Nothing is blank and nothing is flagged: a head
with no boxes touched simply runs straight on at its own pace.

Capital gains are NEVER projected -- `CapitalGainItem` carries only actuals
to date. An item with no `sale_date` is flagged (see
`EstimateInput.undated_capital_gains()`) and, mirroring
schedules.cg_proviso_exclusions's own "no rows -> no relief" convention,
receives NO s.234C first-proviso relief -- it stays in every instalment's
base, which is the conservative direction (granting relief that cannot be
evidenced would understate the charge), not "silently first-quarter"
(which would instead ASSUME the earliest possible date and actively
overstate the charge).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import interest_234
import rules as rules_engine
import schedules as sch
import tax_core
from parse_gnucash import Book, fy_window

#: Capital-gains taxonomy, matching schedules.py's own vocabulary (LT ==
#: s.112A 112A-equity-STT LTCG, ST == s.111A equity-STT STCG). OTHER covers
#: anything special-rate-adjacent that the estimator does not itself
#: special-case (e.g. non-STT LTCG/STCG, s.112 unlisted, slump sale) --
#: rather than inventing a rate table for every possible head, an OTHER item
#: is folded into slab (normal) income, which is the conservative choice
#: whenever the true special rate would be lower.
GAIN_TYPES = ("STCG_111A", "LTCG_112A", "OTHER")

# ---------------------------------------------------------------------------
# Input contract
# ---------------------------------------------------------------------------

#: Version of the saved-estimate file. A file without this exact value was saved by
#: an older version of the app and is never converted, opened or touched.
SAVE_VERSION = 2


OLDER_FORMAT_MESSAGE = (
    "This estimate was saved by an older version of the app. It cannot be opened; "
    "enter it again."
)


#: How the full year of each recurring head is worked out (ITR-28).
METHOD_RUN_RATE = "run_rate"      # this year's actuals run on (the original, and the default)
METHOD_LAST_YEAR = "last_year"    # last year's full-year figure for each head
METHODS = (METHOD_RUN_RATE, METHOD_LAST_YEAR)

#: Heads that can start from last year. Capital gains are never one of them.
LAST_YEAR_HEADS = ("salary", "remuneration", "rent", "interest")

#: TDS types read from last year, each with the income it is a rate of this year.
#: "dividend" is a rate of other_sources_other (dividend etc.), which is entered by hand.
TDS_TYPES = ("salary", "remuneration", "rent", "interest", "dividend")


class OlderFormatError(ValueError):
    """A saved estimate that was written by an older version of the app."""


@dataclass
class CapitalGainItem:
    """One capital-gains item, actuals-to-date only -- never projected."""
    amount: float                 # taxable gain (already net of cost/exemption)
    gain_type: str                # one of GAIN_TYPES
    sale_date: date | None = None
    note: str | None = None

    @property
    def undated(self) -> bool:
        return self.sale_date is None


@dataclass
class ProjectedHead:
    """One recurring figure with three boxes. `actual_to_date` is what is
    booked so far this FY; `one_off` is the part of it that will not repeat;
    `change` is added (or, if negative, taken off) for the rest of the year."""
    actual_to_date: float = 0.0
    one_off: float = 0.0
    change: float = 0.0
    last_year: float = 0.0        # last year's full-year figure; read only by the last-year method

    def rest_of_year(self, factor: float) -> float:
        return (self.actual_to_date - self.one_off) * factor + self.change

    def full_year(self, factor: float) -> float:
        return self.actual_to_date + self.rest_of_year(factor)


@dataclass
class EstimateInput:
    entity_name: str
    fy: str                       # canonical income-year key, e.g. "2025-26"
    regime: str                   # "old" | "new" -- both are always computed
                                   # side by side regardless of this default
    status: str = "Individual"
    dob: str | None = None
    residency: str | None = None
    as_of: date = field(default_factory=date.today)

    salary: ProjectedHead = field(default_factory=ProjectedHead)
    remuneration: ProjectedHead = field(default_factory=ProjectedHead)   # PGBP: firm
                                   # remuneration + interest on capital, s.28(v)
    rent: ProjectedHead = field(default_factory=ProjectedHead)           # house property,
                                   # net income (post s.24 deductions) -- see
                                   # design note in from_book()
    interest: ProjectedHead = field(default_factory=ProjectedHead)       # other-sources interest
    tds: ProjectedHead = field(default_factory=ProjectedHead)            # TDS/TCS credit; the
                                   # FULL-YEAR figure is what comes off the tax

    other_sources_other: float = 0.0   # dividend etc. -- actual-to-date only,
                                   # not one of the projected recurring heads
    capital_gains: list[CapitalGainItem] = field(default_factory=list)

    deductions_via: float = 0.0
    # Advance tax paid: (date, signed amount) lines from the shared per-entity,
    # per-year paid list (advance_tax_paid.py). Never saved with the estimate.
    advance_tax_paid: list[tuple] = field(default_factory=list)

    # ITR-28: the method switch and what the last-year method needs. A saved estimate
    # that has none of these loads with the run-rate method and works as before.
    method: str = METHOD_RUN_RATE
    growth_pct_by_head: dict = field(default_factory=dict)   # head -> % applied to that head's last-year figure
    ly_source: dict = field(default_factory=dict)  # head -> "return" | "book" | "none" | "manual"
    ly_tds: dict = field(default_factory=dict)     # TDS type (and "tcs", "unassigned") -> last year's amount
    tds_rate_pct: dict = field(default_factory=dict)   # TDS type -> rate in % of that type's income

    def head_full_year(self, name: str, factor: float) -> float:
        """Full year of one of salary, remuneration, rent, interest. Under the
        run-rate method this is exactly ProjectedHead.full_year; under the last-year method
        it is last year's figure scaled by that head's own growth %, then the one-off and change boxes."""
        head = getattr(self, name)
        if self.method == METHOD_LAST_YEAR and name in LAST_YEAR_HEADS:
            return head.last_year * (1.0 + self.growth_for(name) / 100.0) - head.one_off + head.change
        return head.full_year(factor)

    def growth_for(self, name: str) -> float:
        """The growth or decline % of one head (0 when none is set)."""
        return float(self.growth_pct_by_head.get(name, 0.0) or 0.0)

    def growth_summary(self) -> str:
        """Plain words for the workbook and the result: one % when every head has the same, else each."""
        vals = [self.growth_for(h) for h in LAST_YEAR_HEADS]
        if len(set(vals)) == 1:
            return f"{vals[0]:g}%"
        return ", ".join(f"{h} {v:g}%" for h, v in zip(LAST_YEAR_HEADS, vals))

    def _tds_base(self, tds_type: str, factor: float) -> float:
        if tds_type == "dividend":
            return self.other_sources_other
        return self.head_full_year(tds_type, factor)

    def tds_full_year(self, factor: float) -> float:
        """The TDS that comes off the tax for the full year. Under the last-year method it is
        each type's rate x this year's figure for that income, plus TCS and any TDS that could
        not be assigned to a type (both at last year's amount) -- and it REPLACES the TDS to
        date, which is not added. Under run-rate it is the TDS head's own full year."""
        if self.method != METHOD_LAST_YEAR:
            return self.tds.full_year(factor)
        total = sum(
            self.tds_rate_pct.get(t, 0.0) / 100.0 * self._tds_base(t, factor) for t in TDS_TYPES
        )
        total += self.ly_tds.get("tcs", 0.0) + self.ly_tds.get("unassigned", 0.0)
        return total - self.tds.one_off + self.tds.change

    def day_factor(self) -> float:
        """days_remaining / days_elapsed for `as_of` within the FY."""
        fy_start, fy_end = fy_window(self.fy)
        days_elapsed = max(1, (self.as_of - fy_start).days + 1)
        days_remaining = max(0, (fy_end - self.as_of).days)
        return days_remaining / days_elapsed

    def undated_capital_gains(self) -> list[CapitalGainItem]:
        return [item for item in self.capital_gains if item.undated]


# ---------------------------------------------------------------------------
# FROM BOOK populator
# ---------------------------------------------------------------------------

def from_book(
    resolved: dict, node_by_guid: dict, book: Book | None, fy: str,
    rules: rules_engine.RulesConfig, entity_name: str, regime: str, status: str,
    dob: str | None, scrips: dict | None = None, fmv_tables=None,
    residency: str | None = None, as_of: date | None = None,
    foreign_report=None, foreign_dividends_in_book: bool = False,
) -> EstimateInput:
    """Pre-fill an EstimateInput from a registered book's FY-to-date actuals,
    reusing the existing schedule builders -- fully editable afterwards, and
    the one-off and change boxes start at 0, same as the manual path.

    DESIGN NOTE (brief silent on mechanism): `rent` maps to the house-property
    schedule's already-net `income` figure (GAV - municipal tax - std
    deduction - s.24b interest), not gross rent -- schedules.py's own
    HousePropertySchedule models the head that way, and re-deriving gross
    rent here would duplicate that computation rather than reuse it.

    `foreign_report`/`foreign_dividends_in_book` (2026-08-19): optional,
    minimal extension so the advance-tax "interest" projection line also
    picks up an included foreign dividend, same resolution the ITR workbook
    itself uses (entity.foreign_dividends_in_book_by_ay.get(ay, entity.
    foreign_dividends_in_book)) -- no caller in this codebase passes them yet
    since no advance-tax UI currently loads a foreign broker report, but the
    seam is real (build_other_sources is reused as-is) and worth exposing now
    rather than only testing build_other_sources() in isolation.
    """
    salary = sch.build_salary(resolved, node_by_guid, None, rules, regime)
    business = sch.build_business(resolved, node_by_guid)
    house_property = sch.build_house_property(resolved, node_by_guid, rules)
    other_sources = sch.build_other_sources(
        resolved, node_by_guid, book, fy, rules, foreign_report=foreign_report,
        foreign_dividends_in_book=foreign_dividends_in_book,
    )
    taxes_paid = sch.build_taxes_paid(resolved, node_by_guid, rules, None, book, fy)

    capital_gains: list[CapitalGainItem] = []
    if scrips is not None and fmv_tables is not None:
        cg_schedule = sch.build_capital_gains(resolved, node_by_guid, book, fy, rules, scrips, fmv_tables)
        for row in cg_schedule.lot_rows:
            gain_type = "LTCG_112A" if row.term == "LT" else "STCG_111A"
            capital_gains.append(
                CapitalGainItem(amount=row.taxable_gain, gain_type=gain_type, sale_date=row.sale_date)
            )

    return EstimateInput(
        entity_name=entity_name, fy=fy, regime=regime, status=status, dob=dob,
        residency=residency, as_of=as_of or date.today(),
        salary=ProjectedHead(actual_to_date=salary.income_chargeable),
        remuneration=ProjectedHead(actual_to_date=business.net),
        rent=ProjectedHead(actual_to_date=house_property.income),
        interest=ProjectedHead(
            actual_to_date=other_sources.interest_sb + other_sources.interest_bank
            + other_sources.interest_nbfc + other_sources.interest_epf_taxable
        ),
        other_sources_other=(
            other_sources.refund_interest + other_sources.dividend_gross + other_sources.slbs
        ),
        capital_gains=capital_gains,
        tds=ProjectedHead(
            actual_to_date=taxes_paid.tds_salary + taxes_paid.tds_interest + taxes_paid.tds_dividend
            + taxes_paid.tds_partner + taxes_paid.tds_other + taxes_paid.tcs
        ),
    )


# ---------------------------------------------------------------------------
# Capital-gains tax (per item, exact -- no ratio apportionment needed since
# each item already carries its own amount/gain_type/sale_date)
# ---------------------------------------------------------------------------

def _cg_rates(rules: rules_engine.RulesConfig) -> tuple:
    """(ltcg_rate, stcg_rate, exemption_limit) -- current (post-split, if
    any) rate only, since the estimator is a forward-looking mid-year tool,
    not a historical regression run (schedules.py's before/after-split
    machinery exists for regression years that straddle a mid-year rate
    change; that doesn't apply here)."""
    cg_cfg = rules.common["capital_gains"]

    def _rate(block: dict) -> float:
        return block["rate"] if "rate" in block else block["on_after_split"]

    ltcg_block = cg_cfg["s112a_ltcg_equity_stt"]
    stcg_block = cg_cfg["s111a_stcg_equity_stt"]
    exemption = ltcg_block.get("exemption_limit", 0) or 0
    return _rate(ltcg_block), _rate(stcg_block), exemption


@dataclass
class CapitalGainsTax:
    lt_taxable_gross: float = 0.0
    lt_taxable_after_exemption: float = 0.0
    st_taxable: float = 0.0
    other_taxable: float = 0.0      # OTHER-type items, folded into normal income
    special_rate_income: float = 0.0
    special_rate_tax: float = 0.0


def _capital_gains_tax(items: list, rules: rules_engine.RulesConfig) -> CapitalGainsTax:
    ltcg_rate, stcg_rate, exemption = _cg_rates(rules)
    lt_gross = sum(i.amount for i in items if i.gain_type == "LTCG_112A")
    st = sum(i.amount for i in items if i.gain_type == "STCG_111A")
    other = sum(i.amount for i in items if i.gain_type == "OTHER")
    # The s.112A exemption reduces a net LT GAIN; it must never turn a net
    # LT LOSS into zero (that would silently erase a real loss set-off
    # against STCG within the CG head -- mirrors schedules.py's
    # lt_taxable_gross - lt_exemption_used, where lt_exemption_used is 0.0
    # whenever lt_taxable_gross <= 0).
    lt_after_exemption = max(0.0, lt_gross - exemption) if lt_gross > 0 else lt_gross

    special_rate_tax = lt_after_exemption * ltcg_rate + st * stcg_rate
    special_rate_income = lt_after_exemption + st
    return CapitalGainsTax(
        lt_taxable_gross=lt_gross, lt_taxable_after_exemption=lt_after_exemption,
        st_taxable=st, other_taxable=other,
        special_rate_income=special_rate_income, special_rate_tax=special_rate_tax,
    )


# ---------------------------------------------------------------------------
# s.234C first-proviso exclusion for undated-aware, per-item CG
# ---------------------------------------------------------------------------

def _cg_proviso_exclusions_by_item(
    items: list, rules: rules_engine.RulesConfig, fy: str,
) -> tuple:
    """Per-instalment s.234C first-proviso exclusion, computed directly from
    each item's own sale_date/amount (exact -- no blended-figure ratio
    apportionment is needed here, unlike schedules.cg_proviso_exclusions,
    which only has one blended cg_tax per LT/ST bucket).

    An undated item receives NO relief in ANY instalment (stays in every
    instalment's base) -- the conservative direction, mirroring
    schedules.cg_proviso_exclusions's own convention -- and is never treated
    as though it arose in Q1 (which would instead be an active assumption
    maximising the base, not a neutral default).

    Returns (excluded_by_instalment: list[float], any_undated: bool).
    """
    ltcg_rate, stcg_rate, _exemption = _cg_rates(rules)
    fy_start = int(fy[:4])
    due_dates = interest_234.terms_from_rules(rules).due_dates(fy_start)

    excluded = [0.0] * 4
    any_undated = any(i.undated for i in items if i.gain_type in ("LTCG_112A", "STCG_111A"))

    for item in items:
        if item.gain_type not in ("LTCG_112A", "STCG_111A") or item.undated:
            continue
        rate = ltcg_rate if item.gain_type == "LTCG_112A" else stcg_rate
        item_tax = item.amount * rate
        for i, due_date in enumerate(due_dates):
            if item.sale_date > due_date:
                excluded[i] += item_tax

    return excluded, any_undated


# ---------------------------------------------------------------------------
# Per-regime estimate + instalment schedule
# ---------------------------------------------------------------------------

def _due_dates(fy: str, terms=None) -> list:
    return (terms or interest_234.BUILTIN_TERMS).due_dates(int(fy[:4]))


def _cumulative_advance_tax_paid(advance_tax_paid: list, fy: str, terms=None) -> list:
    """Cumulative advance tax actually paid, as at each of the four
    instalment due dates -- built directly from the (date, signed amount)
    list of the shared paid list (advance tax paid is ALWAYS entered or
    filled from dated book entries, never inferred). A credit is a minus line."""
    cumulative = []
    for due_date in _due_dates(fy, terms):
        # The running sum stays signed (a later payment still nets against an earlier
        # credit); the figure shown as paid is never below 0.
        cumulative.append(max(0.0, round(sum(amt for (d, amt) in advance_tax_paid if d <= due_date), 2)))
    return cumulative


def _credit_window_warnings(advance_tax_paid: list, fy: str, terms=None) -> list:
    """One plain-words warning for each instalment window whose entries net to a
    credit (a refund, a reversal or a correction), the same words the ITR workbook
    uses. Empty when no window does."""
    running_before = 0.0
    nets = []
    for due_date in _due_dates(fy, terms):
        running = sum(amt for (d, amt) in advance_tax_paid if d <= due_date)
        nets.append(round(running - running_before, 2))
        running_before = running
    return sch.advance_tax_credit_warnings(nets, terms)


@dataclass
class RegimeEstimate:
    regime: str
    normal_income: float
    cg_tax: CapitalGainsTax
    tax_block: "tax_core.TaxBlock"
    tax_liability: float
    interest_234c: "interest_234.Interest234C"
    # Next instalment: {"none_left": False, "label", "due_date", "due_so_far",
    # "paid_so_far", "to_pay"}; after the last due date (15 March) the same
    # keys with "none_left": True and label/due_date/figures None.
    next_due_instalment: dict
    tax_due: float = 0.0             # tax liability less the FULL-YEAR TDS (never below 0)


@dataclass
class AdvanceTaxEstimate:
    input_data: EstimateInput
    old_regime: RegimeEstimate
    new_regime: RegimeEstimate
    undated_capital_gains: list      # CapitalGainItem entries with no sale_date
    undated_cg_amount: float
    advance_tax_cumulative_paid: list
    factor: float = 0.0              # days_remaining / days_elapsed
    tds_full_year: float = 0.0
    credit_warnings: list = field(default_factory=list)   # plain-words lines, one per credit window
    terms: object = None             # interest_234.Terms the estimate was computed with

    def full_year(self, head: str) -> float:
        """Full-year figure of one head: salary, remuneration, rent or interest."""
        return self.input_data.head_full_year(head, self.factor)


def _next_instalment(input_data: EstimateInput, interest_result, terms=None) -> dict:
    due_dates = _due_dates(input_data.fy, terms)
    for i, due_date in enumerate(due_dates):
        if due_date >= input_data.as_of:
            inst = interest_result.instalments[i]
            due_so_far = inst.required_amount
            paid_so_far = inst.cumulative_paid
            return {
                "none_left": False, "label": inst.label, "due_date": due_date,
                "due_so_far": due_so_far, "paid_so_far": paid_so_far,
                "to_pay": max(0.0, due_so_far - paid_so_far),
            }
    return {"none_left": True, "label": None, "due_date": None,
            "due_so_far": None, "paid_so_far": None, "to_pay": None}


def _estimate_regime(input_data: EstimateInput, regime: str, rules: rules_engine.RulesConfig) -> RegimeEstimate:
    cg_tax = _capital_gains_tax(input_data.capital_gains, rules)
    factor = input_data.day_factor()

    normal_income = (
        input_data.head_full_year("salary", factor) + input_data.head_full_year("remuneration", factor)
        + input_data.head_full_year("rent", factor) + input_data.head_full_year("interest", factor)
        + input_data.other_sources_other + cg_tax.other_taxable
    )
    # New regime disallows most Chapter VI-A deductions (schedules.py's own
    # DeductionsSchedule.regime_na convention) -- the estimator carries a
    # single blended VIA total rather than per-section eligibility, so it
    # follows the same regime gate rather than inventing a section-by-section
    # eligibility table (brief gives only a single "deductions" figure).
    via = 0.0 if regime == "new" else input_data.deductions_via
    normal_income_after_via = max(0.0, normal_income - via)

    fy_end = fy_window(input_data.fy)[1]
    tax_block = tax_core.compute_tax_on(
        normal_income=normal_income_after_via,
        special_rate_tax=cg_tax.special_rate_tax,
        special_rate_income_amount=cg_tax.special_rate_income,
        rules=rules, regime=regime, status=input_data.status, dob=input_data.dob,
        fy_end=fy_end, residency=input_data.residency,
    )

    # The credit for the whole year's TDS comes off the tax, not only the TDS
    # booked so far -- the tax is for the full year, so the credit must be too.
    tax_due_on_returned_income = max(0.0, tax_block.tax_liability - input_data.tds_full_year(factor))
    terms = interest_234.terms_from_rules(rules)
    cumulative_paid = _cumulative_advance_tax_paid(input_data.advance_tax_paid, input_data.fy, terms)
    excluded_by_instalment, _any_undated = _cg_proviso_exclusions_by_item(
        input_data.capital_gains, rules, input_data.fy,
    )
    interest_result = interest_234.compute_234c(
        tax_due_on_returned_income, cumulative_paid, excluded_by_instalment, terms,
    )

    return RegimeEstimate(
        regime=regime, normal_income=normal_income_after_via, cg_tax=cg_tax,
        tax_block=tax_block, tax_liability=tax_block.tax_liability,
        interest_234c=interest_result,
        next_due_instalment=_next_instalment(input_data, interest_result, terms),
        tax_due=tax_due_on_returned_income,
    )


def build_estimate(input_data: EstimateInput, rules: rules_engine.RulesConfig) -> AdvanceTaxEstimate:
    """Build both regimes side by side, per the brief -- the estimate output
    always shows old and new regardless of `input_data.regime` (which is
    only a display default)."""
    fy_start = fy_window(input_data.fy)[0]
    if input_data.as_of < fy_start:
        # AUD-24: the days gone would count as 1 and the year would be projected from it.
        raise ValueError(
            f"'As of' date {input_data.as_of.day} {input_data.as_of:%b %Y} is before FY {input_data.fy} "
            f"starts ({fy_start.day} {fy_start:%b %Y}). Enter a date inside the year.")
    terms = interest_234.terms_from_rules(rules)
    old = _estimate_regime(input_data, "old", rules)
    new = _estimate_regime(input_data, "new", rules)
    undated = input_data.undated_capital_gains()
    factor = input_data.day_factor()
    return AdvanceTaxEstimate(
        input_data=input_data, old_regime=old, new_regime=new,
        undated_capital_gains=undated,
        undated_cg_amount=sum(i.amount for i in undated),
        advance_tax_cumulative_paid=_cumulative_advance_tax_paid(input_data.advance_tax_paid, input_data.fy, terms),
        factor=factor, tds_full_year=input_data.tds_full_year(factor),
        credit_warnings=_credit_window_warnings(input_data.advance_tax_paid, input_data.fy, terms),
        terms=terms,
    )


# ---------------------------------------------------------------------------
# Persistence -- Data/advance_tax/<name>.json (runtime, gitignored via
# Data/* -- see .gitignore; created at runtime if missing, never committed)
# ---------------------------------------------------------------------------

def _estimate_dir(data_root: str | Path | None = None) -> Path:
    """Resolve Data/advance_tax/. Mirrors the CWD-relative Data/ fallback
    used elsewhere in this codebase (see
    skill_gnucash_account_mapper/persistent_rules.py's `Path.cwd() / "Data"`)
    while still taking an explicit override so a caller that has already
    resolved the canonical Data root (e.g. ui/_config.py's data_root_dir())
    can pass it in directly instead of relying on CWD."""
    root = Path(data_root) if data_root is not None else Path.cwd() / "Data"
    return root / "advance_tax"


def _estimate_input_to_dict(input_data: EstimateInput) -> dict:
    def _head(h: ProjectedHead) -> dict:
        return {"actual_to_date": h.actual_to_date, "one_off": h.one_off, "change": h.change}

    return {
        "v": SAVE_VERSION,
        "entity_name": input_data.entity_name, "fy": input_data.fy, "regime": input_data.regime,
        "status": input_data.status, "dob": input_data.dob, "residency": input_data.residency,
        "as_of": input_data.as_of.isoformat(),
        "salary": _head(input_data.salary), "remuneration": _head(input_data.remuneration),
        "rent": _head(input_data.rent), "interest": _head(input_data.interest),
        "tds": _head(input_data.tds),
        "other_sources_other": input_data.other_sources_other,
        "capital_gains": [
            {
                "amount": i.amount, "gain_type": i.gain_type,
                "sale_date": i.sale_date.isoformat() if i.sale_date else None,
                "note": i.note,
            }
            for i in input_data.capital_gains
        ],
        "deductions_via": input_data.deductions_via,
        # ITR-28: kept in its own block so every older key above keeps its shape.
        "last_year": {
            "method": input_data.method,
            "growth_pct_by_head": {h: input_data.growth_for(h) for h in LAST_YEAR_HEADS},
            "heads": {h: getattr(input_data, h).last_year for h in LAST_YEAR_HEADS},
            "source": dict(input_data.ly_source), "tds": dict(input_data.ly_tds),
            "tds_rate_pct": dict(input_data.tds_rate_pct),
        },
    }


def _growth_from_block(ly: dict) -> dict:
    """Per-head growth from a saved last_year block. A file saved with the single ITR-28
    growth_pct applies it to every head; a file with neither loads as 0 for each."""
    by_head = ly.get("growth_pct_by_head")
    if isinstance(by_head, dict):
        return {h: float(by_head.get(h, 0.0) or 0.0) for h in LAST_YEAR_HEADS}
    single = float(ly.get("growth_pct", 0.0) or 0.0)
    return {h: single for h in LAST_YEAR_HEADS}


def _estimate_input_from_dict(d: dict) -> EstimateInput:
    def _head(h: dict) -> ProjectedHead:
        return ProjectedHead(
            actual_to_date=h.get("actual_to_date", 0.0), one_off=h.get("one_off", 0.0),
            change=h.get("change", 0.0),
        )

    ly = d.get("last_year") if isinstance(d.get("last_year"), dict) else {}
    method = ly.get("method") if ly.get("method") in METHODS else METHOD_RUN_RATE
    est = EstimateInput(
        entity_name=d["entity_name"], fy=d["fy"], regime=d["regime"],
        status=d.get("status", "Individual"), dob=d.get("dob"), residency=d.get("residency"),
        as_of=date.fromisoformat(d["as_of"]),
        salary=_head(d["salary"]), remuneration=_head(d["remuneration"]),
        rent=_head(d["rent"]), interest=_head(d["interest"]),
        tds=_head(d["tds"]),
        other_sources_other=d.get("other_sources_other", 0.0),
        capital_gains=[
            CapitalGainItem(
                amount=item["amount"], gain_type=item["gain_type"],
                sale_date=date.fromisoformat(item["sale_date"]) if item.get("sale_date") else None,
                note=item.get("note"),
            )
            for item in d.get("capital_gains", [])
        ],
        deductions_via=d.get("deductions_via", 0.0),
        method=method, growth_pct_by_head=_growth_from_block(ly),
        ly_source=dict(ly.get("source", {}) or {}), ly_tds=dict(ly.get("tds", {}) or {}),
        tds_rate_pct=dict(ly.get("tds_rate_pct", {}) or {}),
    )
    for h, v in (ly.get("heads", {}) or {}).items():
        if h in LAST_YEAR_HEADS:
            getattr(est, h).last_year = float(v or 0.0)
    return est


def save_estimate(name: str, input_data: EstimateInput, data_root: str | Path | None = None) -> Path:
    """Save a named estimate to Data/advance_tax/<name>.json, creating the
    directory at runtime if missing. Only the EstimateInput is persisted
    (the recomputed output is cheap to rebuild from it, and never stale)."""
    est_dir = _estimate_dir(data_root)
    est_dir.mkdir(parents=True, exist_ok=True)
    out_path = est_dir / f"{name}.json"
    out_path.write_text(json.dumps(_estimate_input_to_dict(input_data), indent=2), encoding="utf-8")
    return out_path


def load_estimate(name: str, data_root: str | Path | None = None) -> EstimateInput:
    est_dir = _estimate_dir(data_root)
    in_path = est_dir / f"{name}.json"
    raw = json.loads(in_path.read_text(encoding="utf-8"))
    # A file without "v": 2 was saved by an older version of the app. It is not
    # converted and not opened -- and nothing here ever writes to it.
    if not isinstance(raw, dict) or raw.get("v") != SAVE_VERSION:
        raise OlderFormatError(OLDER_FORMAT_MESSAGE)
    return _estimate_input_from_dict(raw)


def list_estimates(data_root: str | Path | None = None) -> list:
    """Names of saved estimates (sorted), or [] if the directory doesn't
    exist yet -- never an error just because nothing has been saved."""
    est_dir = _estimate_dir(data_root)
    if not est_dir.is_dir():
        return []
    return sorted(p.stem for p in est_dir.glob("*.json"))
