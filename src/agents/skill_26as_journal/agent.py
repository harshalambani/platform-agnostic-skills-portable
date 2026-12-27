"""
agent.py — 26AS TDS Journal agent.

The file paths are bound here, into closure tools, so the LLM never has to
pass a path (small local models garble long Windows paths). The model only:
  1. calls build_journals()  — no arguments,
  2. optionally calls apply_overrides(overrides={...}) — account picks only.
The deterministic builder always writes a valid, balanced CSV; the override
step is pure polish.
"""
from pathlib import Path

from langchain_core.tools import tool

from agents import _paths
from agents.base_agent import build_agent
from agents.entity_scope import check_26as_owner
from agents.skill_26as_journal import tools as T

SYSTEM_PROMPT = (Path(__file__).parent / "AGENT.md").read_text(encoding="utf-8")

# skill_itr_workbook/scripts is not on the package path by default (it runs as
# a stand-alone scripts/ dir, same reason build_tds_journals.py can't import
# `agents` — see that file's SPECIAL_BOOL_FLAG_KEYS comment). Mirrors
# skill_partner_comp_recon/agent.py's and skill_ais_reconcile/agent.py's own
# sys.path insert to reach configs.load_entities()/EntityProfile.
_paths.ensure_scripts("skill_itr_workbook")


class EntityResolutionError(Exception):
    """Raised when `entity` is blank or does not resolve to a profile in
    entities.yaml. Both must fail loud, before any CSV is written -- never
    fall back to silently journalling Category C for an entity we could not
    actually check for double-booking."""


def _load_partner_comp_profile(entity: str, entities_path: str):
    """Resolve `entity` to its EntityProfile in entities_path, or raise
    EntityResolutionError. Shared by _resolve_partner_comp_configured() and
    _resolve_partner_comp_tds_expense_account() so both apply the identical
    fail-loud rules (see _resolve_partner_comp_configured's docstring for
    why each of these must raise rather than silently fall back)."""
    if not entity:
        raise EntityResolutionError(
            "No entity selected. Pick the entity this 26AS workbook belongs "
            "to before running -- this is required so the skill can check "
            "whether s.194T partner-comp TDS is already booked elsewhere "
            "and avoid double-booking it."
        )
    try:
        import configs  # type: ignore
        entities = configs.load_entities(entities_path)
    except Exception as e:
        raise EntityResolutionError(
            f"entities.yaml could not be read or parsed at '{entities_path}' "
            f"({type(e).__name__}: {e}). Fix or restore this file before "
            f"running -- this is required so the skill can check whether "
            f"s.194T partner-comp TDS is already booked elsewhere and avoid "
            f"double-booking it; this run has been refused and no CSV was "
            f"written."
        ) from e
    profile = entities.get(entity)
    if profile is None:
        raise EntityResolutionError(
            f"Entity '{entity}' was not found in entities.yaml. Fix the "
            f"entity selection before running -- this is required so the "
            f"skill can check whether s.194T partner-comp TDS is already "
            f"booked elsewhere and avoid double-booking it."
        )
    return profile


def _resolve_partner_comp_configured(entity: str, entities_path: str) -> bool:
    """True only when `entity` resolves to an EntityProfile in entities_path
    AND that profile's partner_comp_accounts is non-empty (configs.py: empty
    means "the [partner comp] skill cannot emit a journal for this entity at
    all").

    `entity` is now a required input (skill.yaml), so a blank value or one
    that is not found in entities.yaml is a user-input problem and raises
    EntityResolutionError -- the caller must refuse the run before writing
    any CSV, per the s.194T double-booking check this value drives.

    entities_path itself being missing, unreadable, or unparsable is ALSO
    a hard failure, not a silent fallback: if this file cannot be read, we
    cannot know whether `entity`'s partner_comp_accounts is configured,
    and cannot tell whether Category C (s.194T) would double-book TDS
    that skill_partner_comp_recon's monthly journal already booked.
    Falling back to False here would be exactly the silent fallback the
    double-booking ruling closed elsewhere -- so this raises
    EntityResolutionError naming the path, and no CSV is written. The
    ONLY path that still journals Category C is an entity that IS found
    in entities.yaml and has no partner_comp_accounts configured."""
    profile = _load_partner_comp_profile(entity, entities_path)
    return bool(getattr(profile, "partner_comp_accounts", None))


def _resolve_partner_comp_tds_expense_account(entity: str, entities_path: str) -> str:
    """The entity's configured partner_comp_accounts['tds_expense'] account
    path, or "" when partner_comp_accounts is not configured (or has no
    'tds_expense' key). TDS-13: drives the read-only s.194T reconciliation
    against skill_partner_comp_recon's own monthly posting to that account
    (build_tds_journals.py's reconcile_s194t()) -- never used to post
    anything itself.

    Applies the identical entity/entities.yaml failure modes as
    _resolve_partner_comp_configured() (see _load_partner_comp_profile) --
    in run() below this is only called after that function has already
    returned True, so those raises are unreachable in practice, but this
    keeps the same fail-loud contract rather than silently swallowing them
    if the call order ever changes."""
    profile = _load_partner_comp_profile(entity, entities_path)
    accounts = getattr(profile, "partner_comp_accounts", None) or {}
    return str(accounts.get("tds_expense") or "")


class _ToolList(list):
    """The closure tools, plus the state they record (see _make_tools)."""

    def __init__(self, items, state):
        super().__init__(items)
        self.state = state


def _make_tools(xlsx_path: str, gnucash_path: str, output_path: str,
                partner_comp_configured: bool = False,
                tds_expense_account: str = "") -> list:
    """Build the closure tools that bind the file paths, so the LLM never has to
    pass a path (small local models garble long Windows paths) — it only chooses
    accounts. Defined at module scope (not nested in ``run``) so tests can
    construct and inspect the tool schemas without invoking an LLM.

    The returned list carries `.state`: the script's own answer to the build
    call, so run() can report a failed build without trusting the model."""
    state: dict = {}

    @tool
    def build_journals() -> str:
        """Build the GnuCash TDS journal CSV. Takes NO arguments — the workbook,
        GnuCash file and output path are already configured. Writes and verifies
        the CSV and lists any NEEDS REVIEW deductors with their candidate
        accounts. Call this first."""
        result = T.run_build(xlsx_path, gnucash_path, output_path,
                             partner_comp_configured=partner_comp_configured,
                             tds_expense_account=tds_expense_account)
        state["build"] = result     # the script's own answer, not the model's
        return result

    @tool
    def apply_overrides(overrides: dict | None = None) -> str:
        """Optional. Resolve the NEEDS REVIEW deductors. `overrides` is an OBJECT
        mapping the deductor Sr.No (as a string) to a chosen full account path,
        e.g. {"2": "Income:Interest Income:Interest on HDFC - FD"}.
        Use only Sr numbers flagged NEEDS REVIEW and account paths from their
        candidate lists; omit any you are unsure about (leaving them on Suspense
        is correct). Do not pass any file paths. `overrides` is optional and
        defaults to none — calling with no overrides is a harmless no-op that
        leaves the already-verified CSV unchanged."""
        return T.run_apply(xlsx_path, gnucash_path, output_path, overrides,
                           partner_comp_configured=partner_comp_configured,
                           tds_expense_account=tds_expense_account)

    return _ToolList([build_journals, apply_overrides], state)


def run(
    xlsx_path: str,
    gnucash_path: str,
    output_path: str,
    config_path: str = "config.yaml",
    model_override: str = None,
    entity: str = "",
    entities_path: str = "Data/itr/entities.yaml",
) -> str:
    """Build GnuCash TDS journals from a 26AS Convert workbook + a .gnucash file.

    Paths are captured in the closure tools below, so the model cannot mistype
    them — it only chooses accounts for the NEEDS REVIEW deductors.

    entity/entities_path: `entity` is required (skill.yaml). A blank entity,
    one not found in entities.yaml, or an entities.yaml that is itself
    missing/unreadable/unparsable, all fail loud here -- before build_agent
    or any tool runs, so no CSV is ever written -- rather than silently
    falling back to journalling Category C. When `entity` resolves and has
    partner_comp_accounts configured in entities.yaml
    (skill_partner_comp_recon/jv_emitter.py's _monthly_journal() already
    books its s.194T TDS month-by-month), this skill's own Category C
    (s.194T) postings are left out of the importable CSV instead of
    double-booking the same TDS -- see build_tds_journals.py's
    build_journals(partner_comp_configured=...). When `entity` resolves but
    has no partner_comp_accounts configured, the skill behaves as before,
    with a double-booking warning kept on Category C rows.
    """
    try:
        partner_comp_configured = _resolve_partner_comp_configured(entity, entities_path)
    except EntityResolutionError as e:
        return f"ERROR: {e}"
    # UI-16: refuse another entity's 26AS workbook before anything is built.
    _prof = _load_partner_comp_profile(entity, entities_path)
    _verdict, _why = check_26as_owner(xlsx_path, entity, _prof.name, _prof.pan)
    if _verdict == "mismatch":
        return (f"ERROR: {_why}. Pick this entity's own 26AS workbook "
                f"(run 26AS Convert on its PDF first) -- nothing was built.")
    # TDS-19: the entries are dated by the statement's own year, so a workbook
    # with no valid single year stops here, before the model is started.
    try:
        T._BTJ.check_statement_year(Path(xlsx_path))
    except T._BTJ.StatementYearError as e:
        return f"ERROR: {e}"
    except Exception:  # noqa: BLE001
        # A workbook that cannot be opened at all is not a year problem: the
        # build reports it, and a build that leaves no file now says so.
        pass
    # TDS-13: drives the read-only s.194T reconciliation against the Partner
    # Comp journal's own tds_expense postings. Only resolved when this
    # entity IS configured -- an entity without partner_comp_accounts has no
    # tds_expense account to compare against, and no reco item at all (brief
    # 1.4).
    tds_expense_account = ""
    if partner_comp_configured:
        tds_expense_account = _resolve_partner_comp_tds_expense_account(entity, entities_path)
    tools = _make_tools(xlsx_path, gnucash_path, output_path,
                        partner_comp_configured, tds_expense_account)
    state = getattr(tools, "state", None)   # the real closure tools always carry it
    agent = build_agent(tools, SYSTEM_PROMPT, config_path, model_override)
    result = agent.invoke({
        "messages": [(
            "user",
            "Create the GnuCash TDS journals. Call build_journals() first. If it "
            "reports NEEDS REVIEW deductors and a candidate clearly fits, call "
            "apply_overrides with your picks; otherwise you are done. Then report "
            "the saved CSV, how many matched vs. went to Suspense, and any "
            "accounts to create."
        )]
    })
    # Return a SINGLE deterministic summary computed from the output files, not
    # the model's free-text narration — a small local model mislabels the counts
    # (and mistypes the filename), which contradicts the real numbers. The LLM's
    # only job was to make the apply_overrides tool calls; its prose is dropped.
    # TDS-19: a run that left neither a journal CSV nor a review file did not
    # build anything; say so, with the script's own reason, never "Journals built".
    out = Path(output_path)
    if (state is not None and not out.is_file()
            and not out.with_name(out.stem + "-review.csv").is_file()):
        built = state.get("build")
        if built is None:
            return "ERROR: nothing was built. The journal step did not run."
        lines = [ln.strip() for ln in str(built).splitlines() if ln.strip()]
        reason = lines[-1] if lines else "no reason was given"
        if reason.startswith("ERROR:"):
            reason = reason[len("ERROR:"):].strip()
        return f"ERROR: nothing was built. {reason}"
    summary = T.final_summary(output_path, gnucash_path, xlsx_path, tds_expense_account)
    if summary:
        # TDS-15: a RED FLAG from the income-balance pre-flight withholds the
        # download panel until the user re-points or leaves out rows on Review.
        issues, _err = T.preflight_issues(output_path, gnucash_path)
        empty = (T.nothing_to_import(output_path) or T.no_entries(output_path)
                 or T.only_left_out(output_path))
        if issues or empty:
            from agents.outputs import ReplyWithOutputs
            # UI-62: with no blocking issue, no file is the right result, not a failed run.
            return ReplyWithOutputs(summary, (), withhold_primary=True,
                                    nothing_to_deliver=not issues)
        return summary
    return result["messages"][-1].content
