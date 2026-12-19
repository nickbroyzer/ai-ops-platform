"""One test group per cleaning rule (harbor_mcp.pipeline.clean)."""

from collections import Counter

import pytest

from harbor_mcp.pipeline import clean as c


def fixes() -> Counter[str]:
    return Counter()


# ---- blanks and required -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "   ", "N/A", "null", "None", "-", "TBD"])
def test_blank_spellings_become_none(value):
    assert c.blank_to_none(value) is None


def test_blank_to_none_trims_and_collapses_whitespace():
    assert c.blank_to_none("  two   words\t") == "two words"


def test_require_rejects_missing_with_field_name():
    with pytest.raises(c.RowError) as err:
        c.require(None, "customer_id")
    assert err.value.code == c.MISSING_FIELD
    assert "customer_id" in err.value.detail


# ---- ids -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "field", "expected"),
    [
        ("SO-50003", "order_id", "SO-50003"),
        ("so-50003", "order_id", "SO-50003"),
        ("SO 50003", "order_id", "SO-50003"),
        (" so_50003 ", "order_id", "SO-50003"),
        ("SO#50003", "order_id", "SO-50003"),
        ("inv7002", "invoice_id", "INV-7002"),
        ("t 9001", "ticket_id", "T-9001"),
        ("c1001", "customer_id", "C-1001"),
    ],
)
def test_ids_are_normalized(raw, field, expected):
    f = fixes()
    assert c.clean_id(raw, field, f) == expected
    assert f["id_normalized"] == (0 if raw == expected else 1)


@pytest.mark.parametrize(
    ("raw", "field"),
    [("ORD-77", "order_id"), ("50012", "order_id"), ("SO-5001", "order_id"), ("SO-500123", "order_id"), ("INV7", "invoice_id"), ("T9", "ticket_id")],
)
def test_unfixable_ids_are_rejected(raw, field):
    with pytest.raises(c.RowError) as err:
        c.clean_id(raw, field, fixes())
    assert err.value.code == c.BAD_ID


@pytest.mark.parametrize("raw", ["hs rope 12", "HS_ROPE_12", " hs-rope-12 "])
def test_sku_is_normalized(raw):
    assert c.clean_sku(raw, fixes()) == "HS-ROPE-12"


def test_bad_sku_is_rejected():
    with pytest.raises(c.RowError) as err:
        c.clean_sku("ROPE", fixes())
    assert err.value.code == c.BAD_ID


# ---- dates ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["2026-12-05", "2026/12/05", "12/05/2026", "05-Dec-2026", "5 Dec 2026", "05 December 2026", "Dec 5, 2026", "December 5, 2026", "20261205"],
)
def test_every_known_date_format_becomes_iso(raw):
    assert c.clean_date(raw, "order_date", fixes()) == "2026-12-05"


def test_slash_dates_are_month_first():
    assert c.clean_date("03/04/2026", "d", fixes()) == "2026-03-04"


def test_date_reformat_is_counted_but_iso_is_not():
    f = fixes()
    c.clean_date("2026-12-05", "d", f)
    c.clean_date("12/05/2026", "d", f)
    assert f["date_reformatted"] == 1


@pytest.mark.parametrize("raw", ["31/13/2026", "2026-02-30", "13/45/2026", "yesterday", "2026-13-01", "1999-01-01", "2099-01-01"])
def test_impossible_or_out_of_range_dates_are_rejected(raw):
    with pytest.raises(c.RowError) as err:
        c.clean_date(raw, "order_date", fixes())
    assert err.value.code == c.BAD_DATE


# ---- amounts and quantities ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1234.5", 1234.5), ("$1,234.50", 1234.5), ("USD 1234.5", 1234.5), ("1,234.50", 1234.5), (" 12 ", 12.0), ("0.1", 0.1), ("19.999", 20.0)],
)
def test_amounts_are_normalized(raw, expected):
    assert c.clean_amount(raw, "amount", fixes()) == expected


@pytest.mark.parametrize("raw", ["twelve", "-5", "0", "nan", "inf", "12.3.4"])
def test_bad_amounts_are_rejected(raw):
    with pytest.raises(c.RowError) as err:
        c.clean_amount(raw, "amount", fixes())
    assert err.value.code == c.BAD_AMOUNT


@pytest.mark.parametrize(("raw", "expected"), [("5", 5), ("5.0", 5), (" 12 ", 12)])
def test_quantities_are_normalized(raw, expected):
    assert c.clean_quantity(raw, fixes()) == expected


@pytest.mark.parametrize("raw", ["0", "-3", "2.5", "two", ""])
def test_bad_quantities_are_rejected(raw):
    with pytest.raises(c.RowError) as err:
        c.clean_quantity(raw, fixes())
    assert err.value.code == c.BAD_QUANTITY


# ---- enumerations --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Shipped", "shipped"), (" CANCELED ", "cancelled"), ("complete", "delivered"), ("back ordered", "backordered"), ("pending", "processing")],
)
def test_order_status_aliases(raw, expected):
    assert c.clean_enum(raw, c.ORDER_STATUS_ALIASES, "status", c.BAD_STATUS, fixes()) == expected


def test_unknown_status_is_rejected():
    with pytest.raises(c.RowError) as err:
        c.clean_enum("lost in transit", c.ORDER_STATUS_ALIASES, "status", c.BAD_STATUS, fixes())
    assert err.value.code == c.BAD_STATUS


@pytest.mark.parametrize(("raw", "expected"), [("unpaid", "open"), ("PAST DUE", "overdue"), ("Paid", "paid")])
def test_invoice_status_aliases(raw, expected):
    assert c.clean_enum(raw, c.INVOICE_STATUS_ALIASES, "status", c.BAD_STATUS, fixes()) == expected


@pytest.mark.parametrize(("raw", "expected"), [("urgent", "high"), ("P1", "high"), ("Medium", "normal"), ("low", "low")])
def test_priority_aliases(raw, expected):
    assert c.clean_priority(raw, fixes()) == expected


def test_missing_priority_defaults_to_normal_and_is_counted():
    f = fixes()
    assert c.clean_priority(None, f) == "normal"
    assert f["priority_defaulted"] == 1


def test_unknown_priority_is_rejected():
    with pytest.raises(c.RowError) as err:
        c.clean_priority("whenever", fixes())
    assert err.value.code == c.BAD_PRIORITY


# ---- text ----------------------------------------------------------------------------------------------------------


def test_subject_whitespace_and_control_characters_are_cleaned():
    assert c.clean_subject("  Late\ndelivery \t(box 2) ", fixes()) == "Late delivery (box 2)"


@pytest.mark.parametrize("raw", ["", "   ", "x" * 201])
def test_bad_subject_is_rejected(raw):
    with pytest.raises(c.RowError) as err:
        c.clean_subject(raw, fixes())
    assert err.value.code == c.BAD_SUBJECT


# ---- order items ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["HS-ROPE-12 x 20 | HS-SEAL-TB x 30", "hs-rope-12:20; hs-seal-tb:30", "HS-ROPE-12 * 20, HS-SEAL-TB * 30", "HS_ROPE_12 x 20.0 | HS_SEAL_TB x 30.0"],
)
def test_item_formats_all_parse_to_the_same_lines(raw):
    assert c.parse_items(raw, fixes()) == [{"sku": "HS-ROPE-12", "qty": 20}, {"sku": "HS-SEAL-TB", "qty": 30}]


def test_the_same_sku_twice_is_merged():
    f = fixes()
    assert c.parse_items("HS-ROPE-12 x 5 | HS-ROPE-12 x 7", f) == [{"sku": "HS-ROPE-12", "qty": 12}]
    assert f["duplicate_lines_merged"] == 1


@pytest.mark.parametrize(("raw", "code"), [("", c.BAD_ITEMS), ("HS-ROPE-12 20", c.BAD_ITEMS), ("HS-ROPE-12 x two", c.BAD_ITEMS), ("HS-ROPE-12 x 0", c.BAD_QUANTITY)])
def test_unreadable_items_are_rejected(raw, code):
    with pytest.raises(c.RowError) as err:
        c.parse_items(raw, fixes())
    assert err.value.code == code
