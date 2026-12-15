"""Per-million-token USD prices, keyed by catalog alias -- so a
`--models opus,sonnet` run can price itself without a network round trip.

The table itself lives in `omega.catalog`; this module used to keep a second
copy, which is how `glm` spent several releases priced 4x too high in eval
reports while the model picker showed something different."""
from ..catalog import PRICES as PRICES


def estimate_cost(alias: str, tokens_in: int, tokens_out: int, cached: int = 0,
                  written: int = 0) -> float | None:
    """None for an alias absent from PRICES -- an unpriced model must show up
    as "unknown" in a report, never as a silent $0."""
    prices = PRICES.get(alias)
    if prices is None:
        return None
    price_in, price_out = prices
    # Cached input is part of tokens_in and costs about a tenth; writing to
    # Anthropic's cache costs a quarter extra.
    billed_in = tokens_in - 0.9 * cached + 0.25 * written
    return (billed_in * price_in + tokens_out * price_out) / 1_000_000
