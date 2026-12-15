"""The one place that knows what models exist.

Before this module the catalog lived in five places -- `config.DEFAULTS`,
three per-provider dicts in `onboarding`, two separate price tables, and the
README -- and they drifted (the `glm` price was wrong by 4x in both tables for
several releases). Everything now derives from `ENTRIES` below.

The key shape is `Entry.ids`: one alias, one model *per provider route*. The
same model is often reachable two ways (`sol` is `gpt-6-sol` on OpenAI and
`openai/gpt-6-sol` on OpenRouter) and which one you get depends on which key
you have. `default_provider` is the route a fresh install uses; onboarding
offers an alias under every provider whose key you actually configured.

Prices are USD per million tokens, (input, output), and are checked against
the providers' live listings by `omega models check`."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Bump when ENTRIES changes in a way existing configs should pick up. Configs
# written by an older onboarding carry a lower `catalogVersion` and get their
# untouched built-in aliases refreshed; see `config.reconcile_models`.
VERSION = 2


@dataclass(frozen=True)
class Entry:
    alias: str
    ids: dict[str, str]          # provider key -> that provider's model id
    default_provider: str        # route used by a fresh install
    context: int
    price: tuple[float, float]   # USD per Mtok, (input, output)
    purpose: str                 # one-liner shown in the picker
    effort: str | None = None
    fallback: str | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)

    def entry_for(self, provider: str) -> dict[str, Any]:
        """The config.json-shaped dict for this alias on one provider route."""
        out: dict[str, Any] = {
            "model": self.ids[provider], "provider": provider, "context": self.context,
        }
        if self.effort:
            out["effort"] = self.effort
        if self.fallback:
            out["fallback"] = self.fallback
        return out

    @property
    def default_entry(self) -> dict[str, Any]:
        return self.entry_for(self.default_provider)


def _anthropic(alias: str, native: str, slug: str, **kw: Any) -> Entry:
    """Claude is reachable natively and through OpenRouter, where the ids
    differ only in punctuation (`claude-opus-5-5` vs `claude-opus-5.5`)."""
    return Entry(alias, {"anthropic": native, "openrouter": f"anthropic/{slug}"},
                 "anthropic", **kw)


def _openai(alias: str, native: str, **kw: Any) -> Entry:
    return Entry(alias, {"openai": native, "openrouter": f"openai/{native}"},
                 kw.pop("default_provider", "openrouter"), **kw)


def _openrouter(alias: str, slug: str, **kw: Any) -> Entry:
    return Entry(alias, {"openrouter": slug}, "openrouter", **kw)


M = 1_048_576

ENTRIES: tuple[Entry, ...] = (
    # --- Anthropic ------------------------------------------------------
    _anthropic("fable", "claude-fable-5-1", "claude-fable-5.1", context=M,
               price=(10, 50), effort="xhigh", fallback="opus", tags=("frontier",),
               purpose="hardest problems, deepest reasoning"),
    _anthropic("opus", "claude-opus-5-5", "claude-opus-5.5", context=M,
               price=(4, 20), effort="high", fallback="sonnet", tags=("frontier", "coding"),
               purpose="best for coding (recommended)"),
    _anthropic("sonnet", "claude-sonnet-5", "claude-sonnet-5", context=M,
               price=(2, 10), effort="high", fallback="haiku", tags=("workhorse",),
               purpose="fast and strong"),
    _anthropic("haiku", "claude-haiku-4-5", "claude-haiku-4.5", context=200_000,
               price=(1, 5), tags=("cheap",),
               purpose="cheapest Claude, quick tasks"),

    # --- OpenAI ---------------------------------------------------------
    # Astra was OpenAI-native only during its limited rollout; it is on
    # OpenRouter now, so the native route is no longer the sole way in.
    _openai("astra", "gpt-6-astra", context=1_050_000, price=(10, 50),
            fallback="sol", tags=("frontier",),
            purpose="OpenAI's flagship GPT-6 — priciest"),
    _openai("sol", "gpt-6-sol", context=1_050_000, price=(2, 10),
            fallback="terra", tags=("frontier", "coding"),
            purpose="GPT-6 top tier — strong reasoning and coding"),
    # No gpt-6-terra exists: GPT-6 shipped astra/sol/luna only, so the mid
    # tier stays on 5.6 until OpenAI fills the gap.
    _openai("terra", "gpt-5.6-terra", context=1_050_000, price=(2, 12),
            fallback="luna", tags=("workhorse",),
            purpose="GPT-5.6 mid tier — balanced cost and capability"),
    _openai("luna", "gpt-6-luna", context=1_050_000, price=(0.1, 0.5),
            tags=("cheap",),
            purpose="GPT-6 fast tier — high volume, very cheap"),
    _openai("codex", "gpt-5.3-codex", context=400_000, price=(1.75, 14),
            fallback="sol", tags=("coding",),
            purpose="OpenAI's agentic coding model"),

    # --- OpenRouter-only ------------------------------------------------
    _openrouter("spark", "meta/muse-spark-1.3", context=M, price=(1.25, 4.25),
                fallback="kimi", tags=("workhorse", "coding"),
                purpose="Meta's frontier — strong at agentic coding, cheap"),
    _openrouter("kimi", "moonshotai/kimi-k3", context=M, price=(3, 15),
                tags=("workhorse",),
                purpose="strong open-weights, 1M context"),
    _openrouter("glm", "z-ai/glm-5.3-flash", context=1_310_720, price=(0.15, 0.5),
                tags=("cheap",),
                purpose="cheap and fast"),
    _openrouter("grok", "x-ai/grok-4.7", context=500_000, price=(1.6, 4.8),
                fallback="grok-build", tags=("frontier", "coding"),
                purpose="Grok 4.7 — frontier agentic coding, 500k context"),
    _openrouter("grok-build", "x-ai/grok-build-0.1", context=256_000, price=(1, 2),
                tags=("cheap", "coding"),
                purpose="Grok's fast coding model — cheap"),
    _openrouter("gemini", "google/gemini-3.1-pro-preview", context=M, price=(2, 12),
                fallback="flash", tags=("frontier",),
                purpose="Google's Gemini 3.1 Pro — 1M context"),
    _openrouter("flash", "google/gemini-3.8-flash", context=M, price=(0.75, 3.75),
                tags=("workhorse",),
                purpose="Gemini 3.8 Flash — quick, 1M context"),
    _openrouter("deepseek", "deepseek/deepseek-v4-pro", context=M, price=(0.9464, 1.8928),
                fallback="deepseek-flash", tags=("workhorse",),
                purpose="DeepSeek V4 Pro — frontier-ish at a fraction of the price"),
    _openrouter("deepseek-flash", "deepseek/deepseek-v4-flash", context=M,
                price=(0.0794, 0.1588), tags=("cheap",),
                purpose="DeepSeek V4 Flash — the cheapest 1M-context model here"),
)

BY_ALIAS: dict[str, Entry] = {e.alias: e for e in ENTRIES}

# Model ids a built-in alias used to point at. `config._upgrade_superseded`
# rewrites exactly these when it finds them frozen in a user's config.json --
# an id that is not listed here is treated as a deliberate pin and never
# touched, so this list must only ever grow with ids *we* shipped.
SUPERSEDED: dict[str, tuple[str, ...]] = {
    "opus": ("claude-opus-5", "anthropic/claude-opus-5"),
    "sol": ("gpt-5.6-sol", "openai/gpt-5.6-sol"),
    "luna": ("gpt-5.6-luna", "openai/gpt-5.6-luna"),
    "grok": ("x-ai/grok-4.6",),
}

# Provider route -> (label, one-liner, env var probed for "key found").
PROVIDERS: dict[str, tuple[str, str, str]] = {
    "anthropic": ("Anthropic", "Native Claude access — fable, opus, sonnet, haiku.",
                  "ANTHROPIC_API_KEY"),
    "openrouter": ("OpenRouter", "One key, every model in this catalog.",
                   "OPENROUTER_API_KEY"),
    "openai": ("OpenAI", "Native GPT-6 and Codex access.", "OPENAI_API_KEY"),
}


def default_models() -> dict[str, dict[str, Any]]:
    """`config.DEFAULTS["models"]` -- every alias on its default route."""
    return {e.alias: e.default_entry for e in ENTRIES}


def models_for(provider: str) -> dict[str, dict[str, Any]]:
    """Every alias reachable with just this provider's key, for onboarding.

    A fallback pointing at an alias this provider cannot serve is dropped
    rather than left dangling -- an OpenAI-only user's `sol` must not fall
    back to something they have no key for."""
    aliases = {e.alias for e in ENTRIES if provider in e.ids}
    out: dict[str, dict[str, Any]] = {}
    for e in ENTRIES:
        if provider not in e.ids:
            continue
        entry = e.entry_for(provider)
        if entry.get("fallback") not in aliases:
            entry.pop("fallback", None)
        out[e.alias] = entry
    return out


def providers_for(alias: str) -> list[str]:
    """Which routes can serve this alias -- the picker's "where is where"."""
    e = BY_ALIAS.get(alias)
    return sorted(e.ids) if e else []


PRICES: dict[str, tuple[float, float]] = {e.alias: e.price for e in ENTRIES}
PURPOSES: dict[str, str] = {e.alias: e.purpose for e in ENTRIES}

# Display order for the picker: capability tier first, then price within a
# tier. "Which of these is the big one" should be answerable by position.
TIERS: tuple[tuple[str, str], ...] = (
    ("frontier", "Frontier — hardest work, highest cost"),
    ("coding", "Coding specialists"),
    ("workhorse", "Workhorse — everyday driving"),
    ("cheap", "Cheap & fast — subagents, compaction, memory"),
)


def price_label(alias: str) -> str:
    """`$4/$20` per Mtok, in/out. Rounded to cents because the listings carry
    per-token floats whose 4th decimal is noise, and a price column that
    sometimes renders 17 characters wide wrecks the layout."""
    entry = BY_ALIAS.get(alias)
    if entry is None:
        return "?"
    return "/".join(f"${round(p, 2):g}" for p in entry.price)


def tier_of(alias: str) -> str:
    """The single tier an alias is filed under. An entry can carry several
    tags (`opus` is frontier *and* coding); the first matching tier in
    `TIERS` wins so nothing is listed twice."""
    entry = BY_ALIAS.get(alias)
    if entry is None:
        return "workhorse"
    for tier, _label in TIERS:
        if tier in entry.tags:
            return tier
    return "workhorse"


def grouped(aliases: list[str]) -> list[tuple[str, list[str]]]:
    """`aliases` bucketed into (tier label, aliases) in display order, cheapest
    first within a tier. Empty tiers are dropped; anything not in the catalog
    (a hand-written config entry) is collected under a final "Custom" group,
    because a model we know nothing about is exactly what a user most needs to
    see labelled as theirs."""
    known = [a for a in aliases if a in BY_ALIAS]
    out: list[tuple[str, list[str]]] = []
    for tier, label in TIERS:
        members = sorted((a for a in known if tier_of(a) == tier),
                         key=lambda a: (BY_ALIAS[a].price[1], a))
        if members:
            out.append((label, members))
    custom = sorted(a for a in aliases if a not in BY_ALIAS)
    if custom:
        out.append(("Custom — from your config.json", custom))
    return out
