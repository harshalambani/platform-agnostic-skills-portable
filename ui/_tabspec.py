"""DBT-02: the one declaration of the app's tab tree.

Which tabs exist, in which order, which skills sit in which tab and where the
hand-written screens (Review, Review Mapping, Advance Tax, Entities, ...) go is
written down once, here, as data. ``resolve`` turns the visible skills into the
tree; ``ui/webui.py`` draws that tree, and ``app_tab_order`` (and through it the
Help order, the run labels and the Home launch pad) is read off the same tree,
so the drawn tabs and the order everything else shows cannot disagree.

Pure: no Gradio, no file or network access. A screen is named by a key; the
function that draws it is looked up in ``build_app``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Banks: every skill before "Review"; ranks >= 50 would draw after it.
BANKS_RANK = {"Bank - Convert to GnuCash": -10}
# Inter-entity: the pairwise Reconcile first, the optional roll-up Matrix second.
IC_RANK = {"Inter-entity Reconcile": 0, "Inter-entity Matrix": 1}
# KRChoksey follows the workflow (Part I -> II -> III), not the alphabet.
KRC_RANK = {"Convert": 0, "Reconcile": 1, "Convert to GnuCash": 2}
# ITR: ranks < 50 draw before the hand-written screens, ranks >= 50 after them.
ITR_RANK = {"ITR Workbook": 0, "AIS Reconcile": 50, "MF Capital Gain Statement": 60}

# Every "gnucash"-category skill used to default into Banks; these three are not
# bank-import steps and get a tab of their own (UI-55).
CLAIMED = {
    "Credit Card - Book Spends": "Credit Card",
    "Coverage Gap Detector": "Coverage",
    "Year-End Close": "Year-End Close",
}


@dataclass(frozen=True)
class Screen:
    """A hand-written screen: its tab label and the key of the function that draws it."""
    label: str
    key: str


@dataclass(frozen=True)
class Group:
    """One tab of the GnuCash second row.

    Skills come from ``category``. ``claim`` takes only those display names out
    of the shared category; ``rest`` takes everything the claims left over.
    ``rank`` orders skills by display name (``default_rank`` for the unlisted).
    ``screens`` are hand-written tabs that sit after the skills ranked below
    ``split`` (or after all skills when ``split`` is None). ``direct`` draws one
    screen straight into the tab with no sub-tabs. ``always`` keeps the tab even
    when it holds no skill.
    """
    label: str
    category: str | None = None
    claim: tuple[str, ...] = ()
    rest: bool = False
    rank: tuple[tuple[str, int], ...] = ()
    default_rank: int = 0
    split: int | None = None
    screens: tuple[Screen, ...] = ()
    direct: str | None = None
    always: bool = False


@dataclass(frozen=True)
class Top:
    """A top-level tab: a screen, the skills of one category, or a container of groups."""
    label: str
    category: str | None = None
    screen: str | None = None
    groups: tuple[Group, ...] = ()


def _claim(label):
    return tuple(n for n, g in CLAIMED.items() if g == label)


# The GnuCash second row, in display order.
GNUCASH_GROUPS = (
    Group("Banks", "gnucash", rest=True, rank=tuple(BANKS_RANK.items()), split=50,
          screens=(Screen("Review", "banks_review"),), always=True),
    Group("Credit Card", "gnucash", claim=_claim("Credit Card")),
    Group("Partner", "partner"),
    Group("Inter-entity", "intercompany", rank=tuple(IC_RANK.items()), default_rank=99,
          always=True),
    Group("26AS", "26as", screens=(Screen("Review", "tds_review"),), always=True),
    Group("KRChoksey", "krc", rank=tuple(KRC_RANK.items()), default_rank=99,
          screens=(Screen("Review", "krc_review"),), always=True),
    Group("ITR", "itr", rank=tuple(ITR_RANK.items()), default_rank=99, split=50,
          screens=(Screen("Review Mapping", "itr_mapping_review"),
                   Screen("Advance Tax", "advance_tax"))),
    Group("Coverage", "gnucash", claim=_claim("Coverage")),
    Group("Year-End Close", "gnucash", claim=_claim("Year-End Close")),
    Group("Entities", direct="entities", always=True),
)

# The top-level tabs, in order. Skills whose category appears nowhere here become
# flat tabs of their own, drawn at FALLBACK_AT.
TOP = (
    Top("Home", screen="home"),
    Top("Bank Skills", "banks"),
    Top("Credit Card", "credit_card"),
    Top("GnuCash", "gnucash", groups=GNUCASH_GROUPS),
    Top("Other", "utilities"),
    Top("Help", screen="help"),
    Top("History", screen="history"),
    Top("Settings", screen="settings"),
)
FALLBACK_AT = "Help"   # flat fallback tabs are drawn just before this top tab


# ---- derived tables (what the rest of the app reads) -----------------------

GNUCASH_ROW = tuple(g.label for g in GNUCASH_GROUPS)
NESTED_CATEGORIES = {g.category: g.label for g in GNUCASH_GROUPS
                     if g.category and g.category != "gnucash"}
KNOWN_CATEGORIES = ({t.category for t in TOP if t.category} | set(NESTED_CATEGORIES))
# (category, label) of every top tab that holds skills, in tab order.
GROUP_ORDER = [(t.category, t.label) for t in TOP if t.category]


def group(label: str) -> Group:
    return next(g for g in GNUCASH_GROUPS if g.label == label)


def rank_of(grp: Group, display_name: str) -> int:
    return dict(grp.rank).get(display_name, grp.default_rank)


# ---- the resolved tree ------------------------------------------------------

@dataclass
class Leaf:
    """A sub-tab: one skill's generic screen, or a hand-written screen."""
    label: str
    skill: object = None
    screen: str | None = None


@dataclass
class GroupNode:
    label: str
    leaves: list[Leaf] = field(default_factory=list)
    direct: str | None = None


@dataclass
class TopNode:
    """kind: "screen" (a hand-written tab), "skill" (one skill drawn straight in the tab),
    "tabs" (several skills as sub-tabs) or "container" (the GnuCash row)."""
    label: str
    kind: str
    screen: str | None = None
    skill: object = None
    leaves: list[Leaf] = field(default_factory=list)
    groups: list[GroupNode] = field(default_factory=list)


def _group_skills(grp: Group, grouped: dict[str, list]) -> list:
    pool = list(grouped.get(grp.category, [])) if grp.category else []
    if grp.claim:
        pool = [s for s in pool if s.display_name in grp.claim]
    elif grp.rest:
        pool = [s for s in pool if s.display_name not in CLAIMED]
    return sorted(pool, key=lambda s: rank_of(grp, s.display_name))


def _group_node(grp: Group, grouped: dict[str, list]) -> GroupNode:
    skills = _group_skills(grp, grouped)
    if grp.split is None:
        before, after = skills, []
    else:
        before = [s for s in skills if rank_of(grp, s.display_name) < grp.split]
        after = skills[len(before):]
    leaves = [Leaf(s.display_name, skill=s) for s in before]
    leaves += [Leaf(sc.label, screen=sc.key) for sc in grp.screens]
    leaves += [Leaf(s.display_name, skill=s) for s in after]
    return GroupNode(grp.label, leaves, grp.direct)


def resolve(skills: list) -> list[TopNode]:
    """The tab tree for these visible skills. Pure."""
    grouped: dict[str, list] = {}
    for s in skills:
        grouped.setdefault(s.category, []).append(s)
    out: list[TopNode] = []
    for top in TOP:
        if top.label == FALLBACK_AT:
            out.extend(TopNode(s.display_name, "skill", skill=s)
                       for s in skills if s.category not in KNOWN_CATEGORIES)
        if top.screen:
            out.append(TopNode(top.label, "screen", screen=top.screen))
        elif top.groups:
            nodes = [_group_node(g, grouped) for g in top.groups]
            keep = [n for n, g in zip(nodes, top.groups) if g.always or _has_skill(n)]
            out.append(TopNode(top.label, "container", groups=keep))
        else:
            cat = grouped.get(top.category, [])
            if not cat:
                continue
            if len(cat) == 1:
                out.append(TopNode(top.label, "skill", skill=cat[0]))
            else:
                out.append(TopNode(top.label, "tabs",
                                   leaves=[Leaf(s.display_name, skill=s) for s in cat]))
    return out


def _has_skill(node: GroupNode) -> bool:
    return any(l.skill is not None for l in node.leaves)


def tab_order(tree: list[TopNode]) -> list[tuple]:
    """[(skill, tab path)] for every skill leaf, in drawn order, read off the tree."""
    out: list[tuple] = []
    for top in tree:
        if top.kind == "skill":
            out.append((top.skill, (top.label,)))
        elif top.kind == "tabs":
            out.extend((l.skill, (top.label, l.label)) for l in top.leaves)
        elif top.kind == "container":
            for g in top.groups:
                out.extend((l.skill, (top.label, g.label, l.label))
                           for l in g.leaves if l.skill is not None)
    return out


def check(tree: list[TopNode], skills: list) -> None:
    """Raise ValueError unless every skill is drawn exactly once and no tab row repeats a label."""
    seen: dict[str, int] = {}
    rows: list[tuple[str, list[str]]] = [("top", [t.label for t in tree])]
    for top in tree:
        if top.kind == "skill":
            seen[top.skill.name] = seen.get(top.skill.name, 0) + 1
        for leaves, where in ([(top.leaves, top.label)] if top.kind == "tabs" else
                              [(g.leaves, f"{top.label} > {g.label}") for g in top.groups]):
            rows.append((where, [l.label for l in leaves]))
            for l in leaves:
                if l.skill is not None:
                    seen[l.skill.name] = seen.get(l.skill.name, 0) + 1
        if top.kind == "container":
            rows.append((top.label, [g.label for g in top.groups]))
    problems = [f"{s.name}: drawn {seen.get(s.name, 0)} times" for s in skills
                if seen.get(s.name, 0) != 1]
    for where, labels in rows:
        dup = {x for x in labels if labels.count(x) > 1}
        problems += [f"{where}: label {x!r} repeats" for x in sorted(dup)]
    if problems:
        raise ValueError("; ".join(problems))
