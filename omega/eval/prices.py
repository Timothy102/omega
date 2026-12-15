"""Per-million-token USD prices, keyed by catalog alias -- so a
`--models opus,sonnet` run can price itself without a network round trip.

The table itself lives in `omega.catalog`; this module used to keep a second
copy, which is how `glm` spent several releases priced 4x too high in eval
reports while the model picker showed something different."""
from ..catalog import PRICES as PRICES


def estimate_cost(alias: str, tokens_in: int, tokens_out: int) -> float | None:
    """None for an alias absent from PRICES -- an unpriced model must show up
    as "unknown" in a report, never as a silent $0."""
    prices = PRICES.get(alias)
    if prices is None:
        return None
    price_in, price_out = prices
    return tokens_in / 1_000_000 * price_in + tokens_out / 1_000_000 * price_out
