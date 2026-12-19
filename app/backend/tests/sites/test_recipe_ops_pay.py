"""The `pay` transform passes a malformed number through as text instead of aborting a listing read."""

from app.sites import recipe_ops


def _pay(value):
    return recipe_ops.apply([recipe_ops.Transform(op="pay")], value)


def test_pay_passes_a_malformed_number_through():
    assert _pay({"min": "1.2.3"}) == "1.2.3"
    assert _pay({"min": "."}) == "."


def test_pay_still_formats_a_range():
    assert _pay({"min": "50000", "max": "60000"}) == "$50,000 - $60,000"
