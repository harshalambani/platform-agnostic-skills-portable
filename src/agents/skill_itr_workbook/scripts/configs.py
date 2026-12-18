"""
configs.py -- Data/itr/ config schemas + loaders (plan section 4.2).

Three user-editable config files, none committed (real files are user data
under Data/, which is gitignored; only rules/*.yaml and *.example.yaml are
tracked -- see .gitignore and the fixtures under tests/skill_itr_workbook/
for the committed synthetic examples):

    Data/itr/entities.yaml               # per-entity profile (name/PAN/regime/...)
    Data/itr/mappings/<entity>.mapping.yaml   # GUID -> {path, tag, flags, note}
    Data/itr/scrips.yaml                 # commodity symbol -> ISIN/FMV-31-01-2018

Loader validation (mapping.py's resolution engine builds on top of this):
  - unknown tags are rejected (MappingValidationError)
  - duplicate GUIDs within one mapping file are rejected (MappingValidationError)
  - a GUID whose `path` no longer matches the currently-parsed tree is a
    warning, not a failure (rename detection, plan section 3.1) -- pass
    `known_paths` (guid -> current path) to surface these.
"""
from __future__ import annotations

import re
import yaml
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

import tags as tag_vocab


class ConfigValidationError(Exception):
    pass


class MappingValidationError(Exception):
    pass


# ---------------------------------------------------------------------------
# entities.yaml
# ---------------------------------------------------------------------------

# Why the 31 Oct s.139(1) due date applies to an entity. Descriptive only: the
# date is identical for every basis (that is the whole point of s.139(1)
# Explanation 2 -- it lists several routes to the same date), so this NEVER
# feeds resolve_due_date(). It exists because `audit_case: true` reads as
# "liable to s.44AB audit", which is only one of the routes -- a working
# partner of an audited firm gets 31 Oct without being an audit case himself.
#
# Adding a basis: add the token + its note wording here; nothing else changes.
AUDIT_BASIS_SELF_44AB = "self_44ab"
AUDIT_BASIS_PARTNER_OF_AUDITED_FIRM = "partner_of_audited_firm"

_AUDIT_BASIS_LABELS: dict[str, str] = {
    AUDIT_BASIS_SELF_44AB:
        "accounts liable to audit u/s 44AB",
    AUDIT_BASIS_PARTNER_OF_AUDITED_FIRM:
        "working partner of a firm whose accounts are liable to audit "
        "(s.139(1) Expl. 2)",
}
_AUDIT_BASIS_CHOICES = tuple(_AUDIT_BASIS_LABELS)


def audit_basis_label(basis: str | None) -> str:
    """Human wording for an `audit_case_basis` token, for the due-date note.
    An empty/unknown basis falls back to the s.44AB wording -- that is what a
    bare `audit_case: true` has always implied, so an unstated basis reads
    exactly as it did before the field existed."""
    return _AUDIT_BASIS_LABELS.get((basis or "").strip(), _AUDIT_BASIS_LABELS[AUDIT_BASIS_SELF_44AB])


# Return due-date class (ITR-27). One class per year picks the s.139(1) due date;
# the names are the keys under common.filing_due_dates in the rules files.
#   non_audit           31 July    everyone else, e.g. salary and interest only
#   non_audit_business  31 August  business or profession income, accounts not audited;
#                                  partner of a non-audited firm (from tax year 2026-27)
#   audit               31 October audit cases; partner of an audited firm; companies
#   transfer_pricing    30 November
# An entity with no class set resolves from the old audit_case flags (see
# resolve_due_class), so an old entities.yaml keeps its dates.
DUE_CLASS_NON_AUDIT = "non_audit"
DUE_CLASS_NON_AUDIT_BUSINESS = "non_audit_business"
DUE_CLASS_AUDIT = "audit"
DUE_CLASS_TRANSFER_PRICING = "transfer_pricing"
DUE_CLASSES = (DUE_CLASS_NON_AUDIT, DUE_CLASS_NON_AUDIT_BUSINESS, DUE_CLASS_AUDIT,
               DUE_CLASS_TRANSFER_PRICING)

#: Short label per class, for the Entities screen and the workbook note.
DUE_CLASS_LABELS: dict[str, str] = {
    DUE_CLASS_NON_AUDIT: "Non-audit (31 July)",
    DUE_CLASS_NON_AUDIT_BUSINESS: "Business, not audited (31 August from tax year 2026-27)",
    DUE_CLASS_AUDIT: "Audit case (31 October)",
    DUE_CLASS_TRANSFER_PRICING: "Transfer pricing (30 November)",
}

#: Descriptive wording beside the due date, for the classes that are neither
#: the plain 31 July one nor audit (audit uses audit_basis_label).
DUE_CLASS_REASONS: dict[str, str] = {
    DUE_CLASS_NON_AUDIT_BUSINESS: "business or profession income, accounts not audited",
    DUE_CLASS_TRANSFER_PRICING: "transfer-pricing case",
}


def check_due_class(value, label: str = "return_due_class") -> str:
    """The class token, or '' for unset. A token that is not one of DUE_CLASSES
    raises ValueError: it never becomes non_audit (or anything else) silently."""
    v = ("" if value is None else str(value)).strip()
    if v and v not in DUE_CLASSES:
        raise ValueError(f"{label} {value!r} must be blank or one of {DUE_CLASSES}.")
    return v


@dataclass
class EntityProfile:
    key: str
    name: str
    pan: str
    status: str                      # "Individual" | "HUF"
    residency: str = "Resident"      # legacy free-text display field, NOT one of the
                                       # statutory tokens the tax engine now consumes -- see
                                       # rules.resolve_residency(), which treats anything
                                       # other than exactly "R/OR" / "RNOR" / "NR" as
                                       # undeclared and falls back to R/OR (2026-07-19
                                       # residency prompt, section 2)
    dob: str | None = None
    doi: str | None = None           # date of incorporation (HUF/non-individual password
                                       # material, e.g. encrypted 26AS PDFs) -- CF6; NEVER
                                       # used for age-class resolution (see rules.resolve_age_class)
    address: str | None = None
    father_name: str | None = None
    aadhaar: str | None = None       # store raw digits only (no spaces); presentation.py
                                       # formats it CA-file style (space-grouped) for display.
                                       # No at-rest protection exists for identity fields in
                                       # this project (PAN/DOB/address are all plaintext) --
                                       # stored the same way, not a new decision (2026-07-19
                                       # residency prompt, section 1)
    business_subtree: str | None = None   # GnuCash account path prefix (e.g.
                                       # "Income/xBusiness Income") that `PL for Business`
                                       # walks as a subtree -- never a hardcoded literal in
                                       # presentation.py, so a book rename can't silently
                                       # render a zero sheet (2026-07-19 PL for Business prompt)
    workbook_match: str | None = None     # ITR Mapping Review Layer A attribution token --
                                       # the name portion of the workbook filename WITHOUT
                                       # the year (e.g. "AliceDoe") -- consumed by
                                       # _workbook_match_map() in ui/tabs/itr_mapping_review.py
    books: dict[str, str] = field(default_factory=dict)   # {"2025-26": "<path to .gnucash>", ...} --
                                       # Phase 1 (book-registry) pure-logic groundwork: the
                                       # per-financial-year GnuCash book path registry.
                                       # Purely additive/inert in this phase -- nothing reads
                                       # it yet except effective_workbook_match() below; not
                                       # consumed by _entity_book_path()/_workbook_match_map()
                                       # in ui/tabs/itr_mapping_review.py (those still use their
                                       # own standalone `book:`/`workbook_match:` reads).
    default_regime: str = "new"
    regime_by_ay: dict = field(default_factory=dict)   # {"2026-27": "old", ...}
    audit_case: bool = False             # 31 Oct s.139(1) due date applies (else 31 July);
                                         # drives 234A/B/C interest. NOTE: the flag means
                                         # "31 Oct", not specifically "liable to s.44AB audit"
                                         # -- see audit_case_basis for WHY it applies.
    audit_case_by_ay: dict = field(default_factory=dict)  # per-AY override, {"2026-27": true}
    return_due_class: str = ""           # ITR-27: default return due-date class (one of
                                         # DUE_CLASSES). Blank == unset: the year then resolves
                                         # from audit_case / audit_case_by_ay exactly as before.
    return_due_class_by_ay: dict = field(default_factory=dict)  # per-AY override,
                                         # {"2027-28": "non_audit_business"}; keyed like
                                         # regime_by_ay / audit_case_by_ay (one year ahead of
                                         # the income year). The new fields win over the old.
    audit_case_basis: str = ""           # OPTIONAL, purely descriptive: why the 31 Oct date
                                         # applies. One of _AUDIT_BASIS_CHOICES. Drives the
                                         # wording of the due-date note only -- NEVER the date
                                         # itself (resolve_due_date() reads audit_case alone).
                                         # Empty == unstated; presented as the s.44AB default,
                                         # which is what audit_case has always meant.
    foreign_dividends_in_book: bool = False   # false (default) means the GnuCash book does NOT
                                         # yet contain the foreign broker's dividend activity,
                                         # so schedules.build_other_sources must ADD the broker
                                         # report's ordinary foreign dividend series into
                                         # dividend_gross/taxable_total and its 234C buckets into
                                         # dividend_quarters -- otherwise that income is simply
                                         # missing from the return. true means the book already
                                         # tags the same receipts (e.g. under OS_DIVIDEND), so the
                                         # foreign figures stay excluded from the total (surfaced
                                         # on their own lines only) to avoid double-counting.
    foreign_dividends_in_book_by_ay: dict = field(default_factory=dict)  # per-AY override,
                                         # {"2026-27": true} -- a user may start importing the
                                         # broker's activity into the book in a later year while
                                         # earlier years must stay exactly as filed, so this is a
                                         # per-AY switch, never a one-way/permanent change. Same
                                         # shape and resolution style as audit_case_by_ay.
    extra_items: dict = field(default_factory=dict)     # b/f losses, clubbing notes
    partner_comp_accounts: dict[str, str] = field(default_factory=dict)  # Partner
                                         # Compensation Reconciliation skill's GnuCash account
                                         # map: {account_key: "Full:Colon:Path"} for the eight
                                         # (optional extra key "salary_clearing": the account the payout
                                         # statements run through; takes the year-end rounding line, H35-22)
                                         # keys in skill_partner_comp_recon.jv_emitter.ACCOUNT_KEYS
                                         # ("bank", "tds_expense", "interest_on_capital",
                                         # "current_account", "capital_contribution",
                                         # "medical_expense", "remuneration_income",
                                         # "share_of_profit_income"). Paths are full colon paths
                                         # WITHOUT the "Root Account:" prefix. Empty (default)
                                         # means the skill cannot emit a journal for this entity
                                         # at all -- it fails loud naming the entity and listing
                                         # the required keys rather than guessing account paths.
    drawings_accounts: list[str] = field(default_factory=list)  # MAP-34: GnuCash
                                         # account paths (no "Root Account:" prefix) that are this
                                         # entity's Drawings. Named here, never found by path. Money
                                         # IN to one of them is not a direction clash, and an employer
                                         # reimbursement credit goes to it when exactly one is listed.
                                         # Empty (default) == no exemption, mapper behaves as before.
    reimbursement_markers: list[str] = field(default_factory=list)  # SEC-20 (was hardcoded in
                                         # the mapper): whole-word tags the bank puts on an
                                         # employer NEFT credit that reimburses this entity's
                                         # owner. Used by the MAP-34 rule only, per entity.
                                         # Blank entries are dropped. Empty (default) == the
                                         # reimbursement rule never fires for this entity.
    partner_firm_pan: str = ""           # ITR-05: PAN of the firm/LLP/AOP this entity is a partner
                                         # of (Schedule AL "interest in firm" PAN). Optional; AAAAA0000A.
    partner_admission_date: str | None = None  # H35-20: date admitted as a partner of
                                         # the firm (YYYY-MM-DD, optional). The partner skill
                                         # counts whole months from it to 31 March of each FY
                                         # for the 40%-of-target-compensation capital rule.
    card_spend_default_account: str = ""  # MAP-35: account path a card spend that nothing else
                                         # matched is booked to (low confidence), instead of
                                         # Suspense. Empty (default) == Suspense, as before.
    bank_service_charge_account: str = ""  # CC-03: account path for card fees, interest and GST on
                                         # fees. Empty == the card-spend booking skill refuses (named error).
    card_emi_interest_account: str = ""  # CC-03: account path for card EMI interest only (never the
                                         # Bank Service Charge account). Empty == named error if needed.
    foreign_dividend_cash_account: str = ""    # ITR-09: where the broker's net dividend cash sits
    foreign_dividend_tax_account: str = ""     # ITR-09: foreign tax withheld (asset/expense per the book)
    foreign_dividend_income_account: str = ""  # ITR-09: foreign dividend income (credited at gross)
    cc_large_spend_threshold: float | None = None  # CC-14: this entity's own large-spend (possible
                                         # asset) limit in rupees. None == use the global setting.
    cc_cred_max_overage: object = None   # CC-31: the most (rupees) a CRED payment line may exceed the bank
                                         # amount and still match. Kept as read; checked by
                                         # parse_cred_max_overage. None == the code default (50).
    folder_name: str = ""                # YE-01: this entity's folder name, the same in the Drive Accounts
                                         # tree and the GnuCash profile tree (one path segment, see
                                         # check_folder_name). Empty == the year-end skill uses the entity key (YE-02).


_REQUIRED_ENTITY_FIELDS = ("name", "pan", "status")


def _parse_positive_amount(value) -> float | None:
    """CC-14: a positive finite number, or None (blank, text, zero, negative)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    if out != out or out <= 0 or out == float("inf"):
        return None
    return out


CRED_MAX_OVERAGE_LIMIT = 500.0


def parse_cred_max_overage(value) -> float:
    """CC-31: a number from 0 to 500 (rupees). Raises ValueError with a plain message otherwise."""
    if value is None or isinstance(value, bool):
        raise ValueError(f"{value!r} is not a number")
    try:
        out = float(str(value).replace(",", "").strip())
    except ValueError:
        raise ValueError(f"{value!r} is not a number") from None
    if out != out or out in (float("inf"), float("-inf")):
        raise ValueError(f"{value!r} is not a number")
    if out < 0 or out > CRED_MAX_OVERAGE_LIMIT:
        raise ValueError(f"{value!r} is outside 0 to {CRED_MAX_OVERAGE_LIMIT:g} rupees")
    return out


_FOLDER_NAME_BAD_CHARS = '<>:"/' + chr(92) + '|?*'


def check_folder_name(value) -> str | None:
    """YE-01: None when ``value`` is a usable folder name, else a plain message.

    One path segment only: not blank, no separators, not "." or "..", none of the characters
    Windows forbids in a name, no trailing dot or space. The same name is used under the Drive
    Accounts root and under the GnuCash profile root, so it must be safe in both. An unset entity
    (empty string / None) is NOT checked here: callers treat empty as "not set"."""
    if not isinstance(value, str):
        return f"{value!r} is not text"
    if not value.strip():
        return "is blank (leave it empty to use the entity key)"
    if value != value.strip():
        return f"{value!r} starts or ends with a space"
    if value in (".", "..") or ".." in value:
        return f"{value!r} must not be '.' or contain '..'"
    bad = sorted({c for c in value if c in _FOLDER_NAME_BAD_CHARS or ord(c) < 32})
    if bad:
        shown = " ".join(repr(c) if ord(c) < 32 else c for c in bad)
        return f"{value!r} must be a single folder name -- it contains {shown}"
    if value.endswith("."):
        return f"{value!r} must not end with a dot"
    return None


YEAR_END_ROOT_KEYS = ("drive_accounts_root", "gnucash_profile_root")


def check_root_folder(value) -> str | None:
    """YE-01: None when ``value`` is an absolute path to an existing folder, else a plain message.
    Empty/None is "not set" and is the caller's business."""
    if not isinstance(value, str) or not value.strip():
        return "is blank"
    p = Path(value.strip())
    if not p.is_absolute():
        return f"{value!r} is not a full path (it must start at a drive letter)"
    if not p.exists():
        return f"{value!r} does not exist"
    if not p.is_dir():
        return f"{value!r} is not a folder"
    return None


def read_year_end_roots(settings_path: str | Path | None) -> dict[str, str]:
    """YE-01: {'drive_accounts_root': ..., 'gnucash_profile_root': ...} from the portable config.yaml
    (the same file as cc_large_spend_threshold). A key that is absent or blank is returned as "" -- not
    set. Nothing is guessed, nothing defaults to a real path, and it never raises."""
    out = {k: "" for k in YEAR_END_ROOT_KEYS}
    if not settings_path:
        return out
    try:
        p = Path(settings_path)
        data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None
    except Exception:
        return out
    if isinstance(data, dict):
        for k in YEAR_END_ROOT_KEYS:
            v = data.get(k)
            out[k] = v.strip() if isinstance(v, str) else ""
    return out


def effective_folder_name(entity_key, folder_name) -> tuple[str, str | None]:
    """YE-02 / ITR-30: (the folder name to use, None) or (the name, a plain "what is missing" phrase).

    A filled Folder name wins; a blank one falls back to the entity key, as it is (worked out at run
    time, never written to entities.yaml). One place for this rule: Year-End Close and the Advance Tax
    screen both use it, so the checks are never copied."""
    set_name = (folder_name or "").strip()
    effective = set_name or str(entity_key)
    if set_name:
        if check_folder_name(set_name):
            return effective, "the entity's folder name (Entities screen)"
    elif check_folder_name(effective):
        return effective, (f"the entity's folder name (blank, and the entity key {effective!r} "
                           "could not be used as a folder name; set Folder name on the Entities screen)")
    return effective, None


def entity_accounts_folder(entity_key, folder_name, fy: str, settings_path) -> tuple[Path | None, str]:
    """ITR-30: (the entity's Accounts folder for ``fy``, "") or (None, why not). Read only: nothing is
    created. Same path Year-End Close uses: <drive_accounts_root>/<fy>/<folder name or entity key>."""
    roots = read_year_end_roots(settings_path)
    root = roots.get("drive_accounts_root", "")
    if not root:
        return None, "the Drive accounts root is not set"
    if check_root_folder(root):
        return None, "the Drive accounts root is not a usable folder"
    name, problem = effective_folder_name(entity_key, folder_name)
    if problem:
        return None, "the entity's folder name cannot be used"
    folder = Path(root) / fy / name
    try:
        if not folder.is_dir():
            return None, f"there is no {fy} folder for this entity in Accounts"
    except OSError:
        return None, f"the {fy} folder could not be read"
    return folder, ""


def _load_due_class(p, key, value) -> str:
    try:
        return check_due_class(value, f"entity {key!r} return_due_class")
    except ValueError as e:
        raise ConfigValidationError(f"{p}: {e}") from None


def _load_due_class_by_ay(p, key, value) -> dict:
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ConfigValidationError(f"{p}: entity {key!r} return_due_class_by_ay must be a mapping of year -> class")
    out = {}
    for ay, cls in value.items():
        out[ay] = _load_due_class(p, key, cls) if cls not in (None, "") else _raise_blank_class(p, key, ay)
    return out


def _raise_blank_class(p, key, ay):
    raise ConfigValidationError(f"{p}: entity {key!r} return_due_class_by_ay[{ay!r}] must be one of {DUE_CLASSES}")


def resolve_due_class(entity: "EntityProfile", ay: str) -> str:
    """The return due-date class for one assessment-year key (the same key
    regime_by_ay / audit_case_by_ay use). Order: the new per-year class, then the
    new default class, then the old flags (audit_case_by_ay, audit_case): true is
    the audit class, false is non_audit. audit_case_basis never feeds this."""
    cls = (getattr(entity, "return_due_class_by_ay", None) or {}).get(ay) \
        or getattr(entity, "return_due_class", "")
    if cls:
        return check_due_class(cls)
    return DUE_CLASS_AUDIT if entity.audit_case_by_ay.get(ay, entity.audit_case) else DUE_CLASS_NON_AUDIT


def load_entities(path: str | Path) -> dict[str, EntityProfile]:
    """Load Data/itr/entities.yaml -> {entity_key: EntityProfile}."""
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigValidationError(f"{p}: expected a mapping of entity_key -> profile")

    entities: dict[str, EntityProfile] = {}
    for key, fields_ in raw.items():
        missing = [f for f in _REQUIRED_ENTITY_FIELDS if f not in fields_]
        if missing:
            raise ConfigValidationError(f"{p}: entity {key!r} missing required field(s) {missing}")
        entities[key] = EntityProfile(
            key=key,
            name=fields_["name"],
            pan=fields_["pan"],
            status=fields_["status"],
            residency=fields_.get("residency", "Resident"),
            dob=fields_.get("dob"),
            doi=fields_.get("doi"),
            address=fields_.get("address"),
            father_name=fields_.get("father_name"),
            aadhaar=fields_.get("aadhaar"),
            business_subtree=fields_.get("business_subtree"),
            workbook_match=fields_.get("workbook_match"),
            books=fields_.get("books") or {},
            default_regime=fields_.get("default_regime", "new"),
            regime_by_ay=fields_.get("regime_by_ay") or {},
            audit_case=bool(fields_.get("audit_case", False)),
            audit_case_by_ay=fields_.get("audit_case_by_ay") or {},
            audit_case_basis=(fields_.get("audit_case_basis") or "").strip(),
            return_due_class=_load_due_class(p, key, fields_.get("return_due_class")),
            return_due_class_by_ay=_load_due_class_by_ay(p, key, fields_.get("return_due_class_by_ay")),
            foreign_dividends_in_book=bool(fields_.get("foreign_dividends_in_book", False)),
            foreign_dividends_in_book_by_ay=fields_.get("foreign_dividends_in_book_by_ay") or {},
            extra_items=fields_.get("extra_items") or {},
            partner_comp_accounts=fields_.get("partner_comp_accounts") or {},
            drawings_accounts=[str(x).strip() for x in (fields_.get("drawings_accounts") or []) if str(x).strip()],
            reimbursement_markers=[str(x).strip() for x in (fields_.get("reimbursement_markers") or []) if str(x).strip()],
            card_spend_default_account=str(fields_.get("card_spend_default_account") or "").strip(),
            bank_service_charge_account=str(fields_.get("bank_service_charge_account") or "").strip(),
            card_emi_interest_account=str(fields_.get("card_emi_interest_account") or "").strip(),
            partner_firm_pan=str(fields_.get("partner_firm_pan") or "").strip().upper(),
            cc_large_spend_threshold=_parse_positive_amount(fields_.get("cc_large_spend_threshold")),
            cc_cred_max_overage=fields_.get("cc_cred_max_overage"),
            folder_name=str(fields_.get("folder_name") or "").strip(),
            foreign_dividend_cash_account=str(fields_.get("foreign_dividend_cash_account") or "").strip(),
            foreign_dividend_tax_account=str(fields_.get("foreign_dividend_tax_account") or "").strip(),
            foreign_dividend_income_account=str(fields_.get("foreign_dividend_income_account") or "").strip(),
            partner_admission_date=(str(fields_.get("partner_admission_date")).strip()
                                    if fields_.get("partner_admission_date") else None),
        )
    return entities


# ---------------------------------------------------------------------------
# entities.yaml -- writer (ITR Entities CRUD tab, 2026-07-25).
#
# DECISION (the owner, 2026-07-23, see the itr-entities-crud handover prompt's
# "Decisions -- RESOLVED" section -- do not re-litigate): no ruamel.yaml.
# `entities.yaml` carries only 3 comment lines out of 77 in the live file;
# re-emitting a stable header + `yaml.safe_dump(..., sort_keys=True)` is a
# better trade than adding a comment-preserving YAML dependency to a
# PyInstaller-frozen build. Output is a pure function of the entities dict
# (sorted entity keys, sorted field names, sorted nested dict keys) --
# saving one entity never perturbs another entity's emitted block.
# ---------------------------------------------------------------------------

ENTITIES_YAML_HEADER = (
    "# =============================================================================\n"
    "# entities.yaml -- Data/itr/entities.yaml (per-entity ITR profile).\n"
    "# Managed via the \"Entities\" tab in the app (GnuCash > Entities;\n"
    "# Add/Modify/Delete) -- hand\n"
    "# edits survive individual field values but NOT comments or key ordering: this\n"
    "# header is re-emitted verbatim on every save, and entity blocks + fields are\n"
    "# written in a deterministic (sorted-key) order via configs.dump_entities().\n"
    "# Unknown/extra top-level fields on an entity are also silently dropped on\n"
    "# save (EntityProfile is a closed dataclass) -- only fields it declares survive.\n"
    "# See bundling/canonical/itr/entities.example.yaml for field documentation.\n"
    "# =============================================================================\n"
)


def _entity_to_dict(e: EntityProfile) -> dict:
    """EntityProfile -> plain dict for serialization. Required fields plus
    `residency`/`default_regime` (both carry non-obvious defaults, so the
    live convention -- see entities.example.yaml -- always spells them out)
    are always emitted; everything else is emitted only when it carries a
    real (non-empty/non-default) value, so a field nobody has ever touched
    never appears as a stray `null` or empty collection in the file."""
    d: dict = {
        "name": e.name,
        "pan": e.pan,
        "status": e.status,
        "residency": e.residency,
        "default_regime": e.default_regime,
    }
    if e.dob:
        d["dob"] = e.dob
    if e.doi:
        d["doi"] = e.doi
    if e.address:
        d["address"] = e.address
    if e.father_name:
        d["father_name"] = e.father_name
    if e.aadhaar:
        d["aadhaar"] = e.aadhaar
    if e.business_subtree:
        d["business_subtree"] = e.business_subtree
    if e.workbook_match:
        d["workbook_match"] = e.workbook_match
    if e.books:
        d["books"] = dict(e.books)
    if e.regime_by_ay:
        d["regime_by_ay"] = dict(e.regime_by_ay)
    if e.audit_case:
        d["audit_case"] = True
    if e.audit_case_by_ay:
        d["audit_case_by_ay"] = dict(e.audit_case_by_ay)
    if e.audit_case_basis:
        d["audit_case_basis"] = e.audit_case_basis
    if e.return_due_class:
        d["return_due_class"] = e.return_due_class
    if e.return_due_class_by_ay:
        d["return_due_class_by_ay"] = dict(e.return_due_class_by_ay)
    if e.foreign_dividends_in_book:
        d["foreign_dividends_in_book"] = True
    if e.foreign_dividends_in_book_by_ay:
        d["foreign_dividends_in_book_by_ay"] = dict(e.foreign_dividends_in_book_by_ay)
    if e.extra_items:
        d["extra_items"] = dict(e.extra_items)
    if e.partner_comp_accounts:
        d["partner_comp_accounts"] = dict(e.partner_comp_accounts)
    if e.drawings_accounts:
        d["drawings_accounts"] = list(e.drawings_accounts)
    if e.reimbursement_markers:
        d["reimbursement_markers"] = list(e.reimbursement_markers)
    if e.card_spend_default_account:
        d["card_spend_default_account"] = e.card_spend_default_account
    if e.bank_service_charge_account:
        d["bank_service_charge_account"] = e.bank_service_charge_account
    if e.card_emi_interest_account:
        d["card_emi_interest_account"] = e.card_emi_interest_account
    if e.partner_firm_pan:
        d["partner_firm_pan"] = e.partner_firm_pan
    if e.cc_large_spend_threshold is not None:
        d["cc_large_spend_threshold"] = float(e.cc_large_spend_threshold)
    if e.cc_cred_max_overage is not None and str(e.cc_cred_max_overage).strip() != "":
        try:
            d["cc_cred_max_overage"] = parse_cred_max_overage(e.cc_cred_max_overage)
        except ValueError:
            d["cc_cred_max_overage"] = e.cc_cred_max_overage   # never rewrite a bad value into a good-looking one
    if e.folder_name:
        d["folder_name"] = e.folder_name
    for _k in ("foreign_dividend_cash_account", "foreign_dividend_tax_account",
               "foreign_dividend_income_account"):
        if getattr(e, _k):
            d[_k] = getattr(e, _k)
    if e.partner_admission_date:
        d["partner_admission_date"] = e.partner_admission_date
    return d


def _filed_return_boundary_pattern(entity_key: str) -> re.Pattern:
    """The boundary-rule regex used by find_filed_returns(): `entity_key`
    must be immediately followed by a non-letter (digit) or end-of-stem.
    Case-insensitive (Windows filesystems are case-preserving but not
    case-sensitive, and files are only ever moved/archived, never deleted,
    so matching loosely here is safe)."""
    return re.compile(rf"^{re.escape(entity_key)}(?![A-Za-z])", re.IGNORECASE)


def find_filed_returns(
    entity_key: str,
    itrfiled_dir: str | Path,
    all_entity_keys: set[str] | None = None,
) -> list[Path]:
    """Find filed-return files (Data/ITRFiled/<entity_key><token>.{json,pdf})
    belonging to `entity_key`.

    The `<token>` suffix (e.g. "2425") is a human filing-batch label, not a
    reliable assessment year -- this function does not parse or trust any AY
    out of it, and the caller does not need one either; it keys on the
    entity-key prefix only.

    CRITICAL collision rule: entity keys can be prefixes of one another
    (e.g. "Bob" vs "BobHUF"). A file belongs to `entity_key` iff
    its stem matches ``^{re.escape(entity_key)}(?![A-Za-z])`` (case
    -insensitive) -- i.e. `entity_key` must be immediately followed by a
    non-letter (digit) or the end of the stem. This makes "Bob2425"
    match entity_key="Bob" but NOT "BobHUF", and "BobHUF2425"
    match only "BobHUF".

    That boundary rule alone does NOT separate digit-extended key collisions
    -- keys like "Prop1" and "Prop12" both match a "Prop12425.json" stem
    (the character after "Prop1" is a digit, same as after "Prop12"). Pass
    `all_entity_keys` (the full set of currently-defined entity keys) to
    disambiguate: when supplied, a file is attributed to `entity_key` only
    if `entity_key` is the LONGEST key in `all_entity_keys` whose boundary
    rule matches the file's stem -- so "Prop12425.json" resolves to "Prop12"
    only, never "Prop1", once both keys are known. Without `all_entity_keys`
    (None, the default), the single-key boundary rule above is used as-is --
    existing callers that don't have the full key set keep their prior
    behaviour.

    Matches both .json and .pdf extensions (case-insensitive on extension).
    Returns [] (not an error) if `itrfiled_dir` doesn't exist. Deterministic:
    results are sorted. Pure aside from the one directory listing -- no other
    I/O.
    """
    d = Path(itrfiled_dir)
    if not d.is_dir():
        return []
    pattern = _filed_return_boundary_pattern(entity_key)
    key_patterns = (
        [(k, _filed_return_boundary_pattern(k)) for k in all_entity_keys]
        if all_entity_keys
        else None
    )
    matches: list[Path] = []
    for p in d.iterdir():
        if not p.is_file():
            continue
        if p.suffix.lower() not in (".json", ".pdf"):
            continue
        if not pattern.match(p.stem):
            continue
        if key_patterns:
            candidates = [k for k, pat in key_patterns if pat.match(p.stem)]
            if candidates:
                longest = max(candidates, key=len)
                if longest.lower() != entity_key.lower():
                    continue
        matches.append(p)
    return sorted(matches)


def dump_entities(entities: dict[str, EntityProfile]) -> str:
    """Serialize {entity_key: EntityProfile} -> entities.yaml text.

    Deterministic: entity keys and all mapping keys (including nested dicts
    like regime_by_ay/extra_items) are sorted, so re-dumping after touching
    only one entity leaves every other entity's block byte-identical. See
    the module-level DECISION note above for why this doesn't use
    ruamel.yaml despite dropping hand-written comments.
    """
    body = {key: _entity_to_dict(entities[key]) for key in sorted(entities.keys())}
    payload = yaml.safe_dump(body, sort_keys=True, allow_unicode=True, default_flow_style=False)
    return ENTITIES_YAML_HEADER + "\n" + payload


_TRAILING_YEAR_DIGITS_RE = re.compile(r"\d+$")


def derive_workbook_match(path: str | Path) -> str:
    """Derive a Layer-A-style workbook_match token from a GnuCash file path:
    the filename stem with any trailing run of digits stripped (the digits
    being a year/FY suffix, e.g. "2526" or "25626").

    Pure/side-effect-free -- does not touch the filesystem or require the
    file to exist. Strips ONLY a trailing digit run; digits that are
    followed by letters (e.g. embedded mid-name) are left alone, and a
    stem with no trailing digits is returned unchanged. Case is preserved
    (never lowercased) -- callers that need case-insensitive comparison
    (e.g. the existing substring matching in ui/tabs/itr_mapping_review.py)
    handle that themselves.

    Examples:
        "AliceDoe25626.gnucash"           -> "AliceDoe"
        "BobDoe2526.gnucash"              -> "BobDoe"
        "BobDoeHUF2526.gnucash"           -> "BobDoeHUF"
        "CarolDoe2526.gnucash"            -> "CarolDoe"
        "NoDigitsHere.gnucash"            -> "NoDigitsHere"
    """
    # PureWindowsPath, not Path: the values that arrive here are Windows paths,
    # but the tests also run on the CI ubuntu runner, where posixpath does not
    # treat "\" as a separator -- Path(r"C:\books\AliceDoe2526.gnucash").stem is
    # the WHOLE string there. PureWindowsPath splits on both "\" and "/", so it
    # is correct on either platform and unchanged in behaviour on Windows.
    stem = PureWindowsPath(path).stem
    return _TRAILING_YEAR_DIGITS_RE.sub("", stem)


def effective_workbook_match(profile: "EntityProfile", fy: str | None = None) -> str | None:
    """Resolve the Layer-A attribution token to use for `profile`.

    Precedence:
      1. `profile.workbook_match` if explicitly set (truthy) -- an explicit
         override always wins.
      2. Else, if `profile.books` is non-empty: derive the token (via
         `derive_workbook_match`) from the book path for `fy` if `fy` is
         given and present in `profile.books`; otherwise from the book for
         the newest FY key (sorted descending -- deterministic, not an
         arbitrary dict-iteration-order pick).
      3. Else None (nothing to attribute from).

    Pure -- does not touch the filesystem."""
    if profile.workbook_match:
        return profile.workbook_match
    if profile.books:
        if fy is not None and fy in profile.books:
            return derive_workbook_match(profile.books[fy])
        newest_fy = sorted(profile.books.keys(), reverse=True)[0]
        return derive_workbook_match(profile.books[newest_fy])
    return None


_PAN_RE_SRC = r"[A-Z]{5}\d{4}[A-Z]"
_ENTITY_STATUS_CHOICES = ("Individual", "HUF")
_ENTITY_REGIME_CHOICES = ("old", "new")


def validate_entity_fields(
    key: str,
    name: str,
    pan: str,
    status: str,
    dob: str | None = None,
    doi: str | None = None,
    default_regime: str = "new",
    regime_by_ay: dict | None = None,
    audit_case_by_ay: dict | None = None,
    audit_case_basis: str = "",
    foreign_dividends_in_book_by_ay: dict | None = None,
    partner_admission_date: str | None = None,
    return_due_class: str = "",
    return_due_class_by_ay: dict | None = None,
) -> list[str]:
    """Validate the fields of one entity before a write. Returns a list of
    human-readable error strings (empty list == valid). Pure/side-effect-free
    so the UI layer and tests can both call it directly."""
    import re as _re
    import datetime as _dt

    errors: list[str] = []

    if not key or not key.strip():
        errors.append("Entity key is required.")
    elif _re.search(r"[\\/]", key):
        errors.append(f"Entity key {key!r} must not contain '/' or '\\\\' (it becomes a filename).")

    if not name or not name.strip():
        errors.append("Name is required.")

    if not pan or not _re.fullmatch(_PAN_RE_SRC, pan.strip().upper()):
        errors.append(f"PAN {pan!r} is invalid -- expected format AAAAA0000A ({_PAN_RE_SRC}).")

    if status not in _ENTITY_STATUS_CHOICES:
        errors.append(f"Status {status!r} must be one of {_ENTITY_STATUS_CHOICES}.")

    if default_regime not in _ENTITY_REGIME_CHOICES:
        errors.append(f"default_regime {default_regime!r} must be one of {_ENTITY_REGIME_CHOICES}.")

    def _check_date(label: str, value: str | None) -> None:
        if not value:
            return
        try:
            _dt.date.fromisoformat(value.strip())
        except ValueError:
            errors.append(f"{label} {value!r} is not a valid ISO date (YYYY-MM-DD).")

    _check_date("dob", dob)
    _check_date("doi", doi)
    _check_date("partner_admission_date", partner_admission_date)

    for ay, regime in (regime_by_ay or {}).items():
        if regime not in _ENTITY_REGIME_CHOICES:
            errors.append(f"regime_by_ay[{ay!r}] = {regime!r} must be one of {_ENTITY_REGIME_CHOICES}.")

    for ay, flag in (audit_case_by_ay or {}).items():
        if not isinstance(flag, bool):
            errors.append(f"audit_case_by_ay[{ay!r}] = {flag!r} must be true/false.")

    for ay, flag in (foreign_dividends_in_book_by_ay or {}).items():
        if not isinstance(flag, bool):
            errors.append(f"foreign_dividends_in_book_by_ay[{ay!r}] = {flag!r} must be true/false.")

    # Blank is legal (unstated basis -- reads as the s.44AB default). A typo'd
    # token is not: it would silently print the wrong statutory reason on the
    # workbook's due-date note.
    if (audit_case_basis or "").strip() and audit_case_basis.strip() not in _AUDIT_BASIS_CHOICES:
        errors.append(
            f"audit_case_basis {audit_case_basis!r} must be blank or one of {_AUDIT_BASIS_CHOICES}."
        )

    # ITR-27: blank is legal for the default (unset: the audit flags decide). A
    # token that is not a class is rejected, never read as non_audit.
    try:
        check_due_class(return_due_class)
    except ValueError as _e:
        errors.append(str(_e))
    for ay, cls in (return_due_class_by_ay or {}).items():
        if not isinstance(cls, str) or cls.strip() not in DUE_CLASSES:
            errors.append(f"return_due_class_by_ay[{ay!r}] = {cls!r} must be one of {DUE_CLASSES}.")

    return errors


# ---------------------------------------------------------------------------
# <entity>.mapping.yaml
# ---------------------------------------------------------------------------

@dataclass
class MappingEntry:
    guid: str
    path: str
    tag: str
    flags: list = field(default_factory=list)
    note: str | None = None
    suggested_by_llm: str | None = None   # date string, or None once user-approved


@dataclass
class MappingLoadResult:
    entries: dict           # guid -> MappingEntry
    warnings: list          # human-readable strings (path drift, etc.)


def canonical_account_path(path) -> str:
    """ITR-10: one form for an account path. The tree and the mapping files use
    "/" and the GnuCash reader uses ":"; both name the same account. Whitespace
    around a separator and a leading "Root Account" are not part of the name."""
    parts = [p.strip() for p in re.split(r"[:/]", str(path or ""))]
    if parts and parts[0].lower() == "root account":
        parts = parts[1:]
    return "/".join(p for p in parts if p)


def same_account_path(a, b) -> bool:
    """ITR-10: True when two paths differ at most by separator style."""
    return canonical_account_path(a) == canonical_account_path(b)


def load_mapping(path: str | Path, known_paths: dict | None = None) -> MappingLoadResult:
    """
    Load an <entity>.mapping.yaml file: a YAML list of entries (a list, not
    a dict, so duplicate GUIDs are detectable rather than silently
    overwriting one another).

    Raises MappingValidationError on an unknown tag or a duplicate GUID.
    If `known_paths` (guid -> current account path from the parsed tree) is
    supplied, every entry is checked against it (rename detection, plan
    section 3.1) -- never a failure, but the two outcomes are deliberately
    worded differently (2026-07-23 path-drift fix):

      * GUID found in `known_paths` but the stored `path` differs -- a
        benign rename. The GUID is identity; `path` is descriptive metadata
        that has simply gone stale, and it self-heals the moment
        apply_mapping_corrections.py next writes the mapping file (or is
        run with `--refresh-paths`) -- so the warning points at that fix
        rather than reading like a defect.
      * GUID absent from `known_paths` entirely -- the account this entry
        names is not in the currently-parsed tree at all (deleted, or the
        wrong book was loaded). This is a real problem, not a rename, and
        is NEVER auto-healed -- it must stay loud on every run until a
        human resolves it.
    """
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise MappingValidationError(f"{p}: expected a YAML list of mapping entries")

    entries: dict[str, MappingEntry] = {}
    warnings: list[str] = []

    for i, item in enumerate(raw):
        guid = item.get("guid")
        tag = item.get("tag")
        if not guid:
            raise MappingValidationError(f"{p}: entry {i} missing 'guid'")
        if guid in entries:
            raise MappingValidationError(f"{p}: duplicate GUID {guid!r} (entry {i})")
        if not tag_vocab.is_valid_entry_tag(tag):
            raise MappingValidationError(f"{p}: entry {i} (guid {guid}) has unknown tag {tag!r}")
        for flag in item.get("flags") or []:
            if not tag_vocab.is_valid_flag(flag):
                raise MappingValidationError(f"{p}: entry {i} (guid {guid}) has unknown flag {flag!r}")

        entries[guid] = MappingEntry(
            guid=guid,
            path=item.get("path", ""),
            tag=tag,
            flags=item.get("flags") or [],
            note=item.get("note"),
            suggested_by_llm=item.get("suggested_by_llm"),
        )

        if known_paths is not None:
            if guid in known_paths:
                if not same_account_path(known_paths[guid], entries[guid].path):
                    warnings.append(
                        f"GUID {guid} path drifted (benign rename, auto-fixable): mapping has "
                        f"{entries[guid].path!r}, tree now has {known_paths[guid]!r} -- the "
                        "mapping still applies by GUID; refresh the stored path via "
                        "apply_mapping_corrections.py --refresh-paths (or any correction run, "
                        "which refreshes drifted paths for free)."
                    )
            else:
                warnings.append(
                    f"GUID {guid} (mapping path {entries[guid].path!r}) NOT FOUND in the "
                    "parsed tree -- account deleted, or the wrong book was loaded. This is "
                    "NEVER auto-healed; verify manually before proceeding."
                )

    return MappingLoadResult(entries=entries, warnings=warnings)


def dump_mapping_entries(entries: list) -> str:
    """Serialize a list of MappingEntry (or plain dicts) back to the
    <entity>.mapping.yaml list format, for the learning-loop snippet."""
    out = []
    for e in entries:
        d = e.__dict__.copy() if hasattr(e, "__dict__") else dict(e)
        d = {k: v for k, v in d.items() if v not in (None, [], {})}
        out.append(d)
    return yaml.safe_dump(out, sort_keys=False, allow_unicode=True)


# ---------------------------------------------------------------------------
# scrips.yaml
# ---------------------------------------------------------------------------

@dataclass
class ScripRef:
    symbol: str
    isin: str | None = None
    fmv_31jan2018: float | None = None
    table_ref: str | None = None   # bundled FMV table row alias (populated in B6)


def load_scrips(path: str | Path) -> dict[str, ScripRef]:
    """Load Data/itr/scrips.yaml -> {symbol: ScripRef}."""
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigValidationError(f"{p}: expected a mapping of symbol -> {{isin, fmv_31jan2018 | table_ref}}")

    scrips: dict[str, ScripRef] = {}
    for symbol, fields_ in raw.items():
        scrips[symbol] = ScripRef(
            symbol=symbol,
            isin=fields_.get("isin"),
            fmv_31jan2018=fields_.get("fmv_31jan2018"),
            table_ref=fields_.get("table_ref"),
        )
    return scrips
