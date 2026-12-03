"""DBT-05 part 3: the EMI wording is marked unvalidated, and unknown EMI-like text is
never a spend.

The explicit EMI patterns were written without a real EMI statement. Until a real one
confirms them they carry a machine-readable UNVALIDATED marker (this file fails if the
marker is removed without a deliberate change here). Unknown wording must stay
"emi_unclassified"; the known patterns must keep their kinds. Synthetic text only.
"""
from __future__ import annotations

import test_cc06_hsbc_emi as base

m = base.m

KNOWN = {
    "ACME STORE GST ON EMI": "gst_on_emi",
    "ACME STORE EMI PROCESSING FEE": "emi_processing_fee",
    "ACME STORE EMI INTEREST": "emi_interest",
    "ACME STORE EMI PRINCIPAL": "emi_principal",
    "ACME STORE CONVERTED TO EMI": "emi_conversion",
}

UNKNOWN_EMI_LIKE = [
    "ACME STORE EMI 3 OF 12",
    "ACME STORE 2ND OF 6 INSTALLMENTS",
    "ACME STORE INSTALMENT",
    "ACME STORE LOAN",
    "ACME STORE EMI",
    "EMI",
]


def test_the_emi_wording_is_marked_unvalidated_until_a_real_statement_confirms_it():
    assert m.EMI_WORDING_VALIDATED is False
    assert "UNVALIDATED" in m.EMI_WORDING_STATUS
    assert "real EMI statement" in m.EMI_WORDING_STATUS


def test_the_marker_sits_next_to_the_patterns_in_the_source():
    import inspect
    src = inspect.getsource(m)
    start = src.index("EMI_WORDING_VALIDATED")
    assert src.index("TODO(", start - 600) < src.index("EMI_PATTERNS = [")
    assert "UNVALIDATED" in src[start - 600:start + 300]


def test_known_patterns_keep_their_kinds_in_both_directions():
    for desc, kind in KNOWN.items():
        for direction in ("Dr", "Cr"):
            assert m.classify(desc, direction) == kind, (desc, direction)
        assert kind in m.EMI_KINDS


def test_unknown_emi_like_wording_is_emi_unclassified_never_a_spend_or_refund():
    for desc in UNKNOWN_EMI_LIKE:
        for direction in ("Dr", "Cr"):
            kind = m.classify(desc, direction)
            assert kind == "emi_unclassified", (desc, direction, kind)
            assert kind not in ("spend", "refund", "payment", "fee", "cashback")
            assert kind in m.EMI_KINDS


def test_ordinary_merchants_are_not_swept_into_emi():
    assert m.classify("BALLOONS AND MORE", "Dr") == "spend"
    assert m.classify("EXAMPLE MART MUMBAI", "Dr") == "spend"


def test_matching_text_is_not_changed_by_the_marker():
    """B5: the patterns themselves are byte-for-byte what they were."""
    assert [k for k, _ in m.EMI_PATTERNS] == [
        "gst_on_emi", "emi_processing_fee", "emi_interest", "emi_principal", "emi_conversion"]
    assert m.EMI_LIKE_RX.pattern == (
        r"\bINSTAL+MENTS?\b|\b\d+(?:ST|ND|RD|TH)?\s+OF\s+\d+\b|\bLOAN\b|\bEMI\b")
    assert m.EMI_PATTERNS[0][1].pattern == (
        r"\b[ICS]?GST\b.*\bEMI\b|\bEMI\b.*\b[ICS]?GST\b")
    assert m.strip_emi_marker("ACME STORE EMI INTEREST") == "ACME STORE EMI INTEREST"
