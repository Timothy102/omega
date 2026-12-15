import pytest

from omega import catalog
from omega.eval import prices


def test_every_catalog_alias_is_priced():
    """The eval table and the model picker read the same dict -- they used to
    be two hand-kept copies, and `glm` silently disagreed between them."""
    assert prices.PRICES is catalog.PRICES
    assert set(prices.PRICES) == set(catalog.BY_ALIAS)
    assert all(len(p) == 2 and p[0] >= 0 and p[1] >= 0 for p in prices.PRICES.values())


def test_spot_check_headline_prices():
    assert prices.PRICES["opus"] == (4, 20)
    assert prices.PRICES["sonnet"] == (2.0, 10.0)
    assert prices.PRICES["glm"] == (0.074, 0.24)


def test_estimate_cost_known_alias():
    cost = prices.estimate_cost("sonnet", 1_000_000, 1_000_000)
    assert cost == pytest.approx(2.0 + 10.0)


def test_estimate_cost_zero_tokens_is_zero():
    assert prices.estimate_cost("opus", 0, 0) == 0.0


def test_estimate_cost_unknown_alias_is_none():
    assert prices.estimate_cost("mystery-model", 1000, 1000) is None
