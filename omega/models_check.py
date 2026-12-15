"""`omega models check` -- diff the built-in catalog against what the
providers actually serve today.

The catalog is hand-written, so it rots in three distinct ways: an id gets
retired (every call 404s), a price changes under us (eval cost reports go
quietly wrong -- this is how `glm` sat at 4x its real price), or a newer
model in the same family ships and nobody notices. This checks all three
against live listings, using whichever provider keys are configured."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import catalog, config

_VERSION = re.compile(r"(\d+(?:[.-]\d+)*)")


@dataclass
class Listing:
    """What one provider says it serves: id -> (context, price_in, price_out).
    Prices are None for providers that do not publish them in the listing."""
    provider: str
    models: dict[str, tuple[int | None, float | None, float | None]] = field(default_factory=dict)
    error: str = ""


@dataclass
class Finding:
    alias: str
    kind: str      # "missing" | "price" | "newer" | "ok"
    detail: str


def _norm(model_id: str) -> tuple[str, tuple[int, ...]]:
    """Split `openai/gpt-5.6-sol` into a family key and a version tuple so
    `gpt-6-sol` sorts above it. Version digits are pulled out wherever they
    appear; everything else is the family."""
    nums = tuple(int(part) for m in _VERSION.findall(model_id)
                 for part in re.split(r"[.-]", m))
    family = _VERSION.sub("#", model_id)
    return family, nums


async def fetch_listings(cfg: config.Config) -> dict[str, Listing]:
    """Live model lists for every configured provider that has a key. A
    provider without a key is skipped rather than failed -- checking the
    routes you can reach is still useful."""
    out: dict[str, Listing] = {}
    async with httpx.AsyncClient(timeout=30) as client:
        for name in ("anthropic", "openai", "openrouter"):
            provider = cfg.providers.get(name)
            if provider is None or not provider.has_key:
                continue
            listing = Listing(provider=name)
            try:
                if provider.type == "anthropic":
                    base = provider.base_url or "https://api.anthropic.com"
                    r = await client.get(f"{base}/v1/models?limit=200", headers={
                        "x-api-key": provider.api_key, "anthropic-version": "2023-06-01"})
                else:
                    r = await client.get(f"{provider.base_url}/models", headers={
                        "Authorization": f"Bearer {provider.api_key}"})
                r.raise_for_status()
                for m in r.json().get("data", []):
                    listing.models[m["id"]] = (
                        m.get("context_length"), *_prices(m.get("pricing")))
            except Exception as e:  # network, auth, schema -- all just "unchecked"
                listing.error = f"{type(e).__name__}: {e}"[:120]
            out[name] = listing
    return out


def _prices(pricing: Any) -> tuple[float | None, float | None]:
    if not isinstance(pricing, dict):
        return None, None
    def per_mtok(key: str) -> float | None:
        try:
            return round(float(pricing[key]) * 1_000_000, 4)
        except (KeyError, TypeError, ValueError):
            return None
    return per_mtok("prompt"), per_mtok("completion")


def compare(listings: dict[str, Listing]) -> list[Finding]:
    """One finding per problem. An alias whose route was not checked (no key,
    or the listing call failed) produces nothing -- silence here means "not
    checked", and the caller prints which routes were skipped."""
    findings: list[Finding] = []
    for entry in catalog.ENTRIES:
        for provider, model_id in entry.ids.items():
            listing = listings.get(provider)
            if listing is None or listing.error:
                continue
            known = listing.models
            served = _resolve(model_id, known)
            if served is None:
                findings.append(Finding(entry.alias, "missing",
                                        f"{provider}: {model_id} is no longer served"))
                continue
            _ctx, price_in, price_out = known[served]
            if _price_differs((price_in, price_out), entry.price):
                findings.append(Finding(
                    entry.alias, "price",
                    f"{provider}: catalog says {entry.price[0]}/{entry.price[1]}, "
                    f"listing says {price_in}/{price_out} per Mtok"))
            newer = _newer_than(model_id, known)
            if newer:
                findings.append(Finding(entry.alias, "newer",
                                        f"{provider}: {', '.join(newer)} available"))
    return findings


def _resolve(model_id: str, known: dict[str, Any]) -> str | None:
    """The listed id backing `model_id`, or None if nothing serves it.

    Anthropic's undated aliases (`claude-haiku-4-5`) are real and callable but
    never appear in `/v1/models`, which only returns dated snapshots
    (`claude-haiku-4-5-20251001`) -- so an exact-match check reports working
    models as broken. A dated extension of our id counts as a hit."""
    if model_id in known:
        return model_id
    dated = sorted(k for k in known
                   if k.startswith(model_id + "-") and k[len(model_id) + 1:].isdigit())
    return dated[-1] if dated else None


def _price_differs(listed: tuple[float | None, float | None],
                   ours: tuple[float, float]) -> bool:
    """Providers publish per-token floats, so round-tripping to per-Mtok
    leaves noise in the 4th decimal; only a >1% gap is a real price change."""
    listed_in, listed_out = listed
    if listed_in is None or listed_out is None:
        return False
    return any(abs(a - b) > max(0.01 * b, 1e-6)
               for a, b in ((listed_in, ours[0]), (listed_out, ours[1])))


def _newer_than(model_id: str, known: dict[str, Any]) -> list[str]:
    """Same family, higher version. Deliberately conservative: variant
    suffixes (`:batch`, `-pro`, `-preview`, `-mini`) are different products,
    not upgrades, so only ids with an identical non-numeric skeleton count."""
    family, version = _norm(model_id)
    hits = []
    for other in known:
        if other == model_id or ":" in other:
            continue
        # A dated snapshot of the same model is the model, not an upgrade.
        if other.startswith(model_id + "-") and other[len(model_id) + 1:].isdigit():
            continue
        other_family, other_version = _norm(other)
        if other_family == family and other_version > version:
            hits.append(other)
    return sorted(hits)[:3]


def render(listings: dict[str, Listing], findings: list[Finding]) -> str:
    lines: list[str] = []
    for name, listing in sorted(listings.items()):
        if listing.error:
            lines.append(f"[yellow]{name}[/yellow]: not checked -- {listing.error}")
        else:
            lines.append(f"[green]{name}[/green]: {len(listing.models)} models listed")
    unchecked = [p for p in ("anthropic", "openai", "openrouter") if p not in listings]
    if unchecked:
        lines.append(f"[dim]no key configured, skipped: {', '.join(unchecked)}[/dim]")
    lines.append("")

    if not findings:
        lines.append("[green]catalog matches every route that was checked[/green]")
        return "\n".join(lines)

    colours = {"missing": "red", "price": "yellow", "newer": "cyan"}
    for kind, title in (("missing", "BROKEN -- id no longer served"),
                        ("price", "PRICE DRIFT -- cost reports are wrong"),
                        ("newer", "NEWER MODEL AVAILABLE")):
        group = [f for f in findings if f.kind == kind]
        if not group:
            continue
        lines.append(f"[bold {colours[kind]}]{title}[/bold {colours[kind]}]")
        for f in group:
            lines.append(f"  {f.alias:<16}{f.detail}")
        lines.append("")
    return "\n".join(lines).rstrip()


async def run(cfg: config.Config) -> str:
    listings = await fetch_listings(cfg)
    return render(listings, compare(listings))
