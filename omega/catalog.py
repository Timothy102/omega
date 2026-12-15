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

from dataclasses import dataclass
from typing import Any

# Bump when ENTRIES changes in a way existing configs should pick up. Configs
# written by an older onboarding carry a lower `catalogVersion` and get their
# untouched built-in aliases refreshed; see `config.reconcile_models`.
VERSION = 2


M = 1_048_576


@dataclass(frozen=True)
class Entry:
    alias: str
    ids: dict[str, str]          # provider key -> that provider's model id
    default_provider: str        # route used by a fresh install
    name: str                    # what its lab calls it
    context: int = M
    price: tuple[float, float] = (0, 0)   # USD per Mtok, (input, output)
    purpose: str = ""            # one-liner shown in the picker
    effort: str | None = None
    fallback: str | None = None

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


def _anthropic(alias: str, native: str, slug: str, name: str, **kw: Any) -> Entry:
    """Claude is reachable natively and through OpenRouter, where the ids
    differ only in punctuation (`claude-opus-5-5` vs `claude-opus-5.5`)."""
    return Entry(alias, {"anthropic": native, "openrouter": f"anthropic/{slug}"}, "anthropic", name, **kw)


def _openai(alias: str, native: str, name: str, context: int = 1_050_000, **kw: Any) -> Entry:
    return Entry(alias, {"openai": native, "openrouter": f"openai/{native}"}, "openrouter", name, context, **kw)


def _openrouter(alias: str, slug: str, name: str, context: int = M, **kw: Any) -> Entry:
    return Entry(alias, {"openrouter": slug}, "openrouter", name, context, **kw)


ENTRIES: tuple[Entry, ...] = (
    _openrouter("gemini", "google/gemini-4-neon", "Gemini 4 Neon", price=(3, 15), effort="high",
                fallback="hydrogen", purpose="fast, strong at coding and agents (default)"),
    _openrouter("carbon", "google/gemini-4-carbon", "Gemini 4 Carbon", price=(4, 20), effort="high",
                fallback="gemini", purpose="Google's frontier, for the hardest reasoning"),
    _openrouter("hydrogen", "google/gemini-4-hydrogen", "Gemini 4 Hydrogen", price=(1.5, 7.5),
                fallback="flash", purpose="Gemini 4 at half the price, high volume"),
    _openrouter("flash", "google/gemini-3.8-flash", "Gemini 3.8 Flash", price=(0.75, 3.75),
                purpose="quick and cheap"),

    _anthropic("fable", "claude-fable-5-2", "claude-fable-5.2", "Claude Fable 5.2", price=(8, 40),
               effort="xhigh", fallback="opus", purpose="hardest problems, deepest reasoning"),
    _anthropic("opus", "claude-opus-5-5", "claude-opus-5.5", "Claude Opus 5.5", price=(4, 20),
               effort="high", fallback="sonnet", purpose="best Claude for coding"),
    _anthropic("sonnet", "claude-sonnet-5-5", "claude-sonnet-5.5", "Claude Sonnet 5.5", price=(2, 10),
               effort="high", fallback="haiku", purpose="fast and strong"),
    _anthropic("haiku", "claude-haiku-5-5", "claude-haiku-5.5", "Claude Haiku 5.5", price=(0.1, 0.5),
               purpose="quick tasks, very cheap"),

    _openai("astra", "gpt-6.3-astra", "GPT-6.3 Astra", price=(8, 40), fallback="sol",
            purpose="OpenAI's flagship"),
    _openai("sol", "gpt-6.2-sol", "GPT-6.2 Sol", price=(2, 10), fallback="terra",
            purpose="strong reasoning and coding"),
    _openai("terra", "gpt-6.1-terra", "GPT-6.1 Terra", price=(1, 5), fallback="luna",
            purpose="mid tier, everyday work"),
    _openai("luna", "gpt-6-luna", "GPT-6 Luna", price=(0.1, 0.5),
            purpose="high volume, very cheap"),
    _openai("codex", "gpt-5.3-codex", "GPT-5.3 Codex", context=400_000, price=(1.75, 14),
            fallback="sol", purpose="OpenAI's older agentic coding model"),

    _openrouter("grok", "x-ai/grok-4.7", "Grok 4.7", context=500_000, price=(2, 6),
                purpose="frontier agentic coding"),

    _openrouter("wonder", "meta/muse-wonder", "Muse Wonder", price=(4, 20), fallback="spark",
                purpose="Meta's frontier reasoning model"),
    _openrouter("spark", "meta/muse-spark-1.3", "Muse Spark 1.3", price=(1.25, 4.25), fallback="ember",
                purpose="long agentic coding runs, cheap"),
    _openrouter("ember", "meta/muse-ember", "Muse Ember", price=(0.1, 0.5),
                purpose="small and efficient, coding subtasks"),

    _openrouter("deepseek", "deepseek/deepseek-v4-pro-0813", "DeepSeek V4 Pro", price=(0.55, 2),
                fallback="deepseek-flash", purpose="strong at a fraction of the price"),
    _openrouter("deepseek-flash", "deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash", price=(0.036, 0.5),
                purpose="coding agents and computer use"),

    _openrouter("kimi", "moonshotai/kimi-k3.1-pro", "Kimi K3.1 Pro", price=(0.21, 8.1),
                purpose="open weights, long coding tasks"),

    _openrouter("glm-pro", "z-ai/glm-5.4", "GLM 5.4", price=(1.4, 4.4), fallback="glm",
                purpose="Z.ai's flagship, sees images"),
    _openrouter("glm", "z-ai/glm-5.3-flash", "GLM 5.3 Flash", price=(0.074, 0.24),
                purpose="cheap and fast, for helpers"),

    _openrouter("qwen", "qwen/qwen4-max", "Qwen4 Max", context=1_000_000, price=(1.425, 4.275),
                fallback="qwen-small", purpose="Alibaba's flagship"),
    _openrouter("qwen-small", "qwen/qwen4-35b-a3b", "Qwen4 35B", price=(0.024, 0.144),
                purpose="open weights, the cheapest here"),

    _openrouter("minimax", "minimax/minimax-m4", "MiniMax M4", context=1_000_000, price=(0.8, 3.1),
                purpose="open weights, long software tasks"),
    _openrouter("mistral", "mistralai/mistral-large-4-0", "Mistral Large 4", price=(0.7, 2.1),
                purpose="reasoning, coding and agents"),
    _openrouter("mimo", "xiaomi/mimo-v2.6-pro", "MiMo V2.6 Pro", price=(0.435, 0.87),
                purpose="Xiaomi's flagship, very cheap output"),
    _openrouter("step", "stepfun/step-5", "Step 5", price=(1, 2.7),
                purpose="StepFun's flagship for agents"),
    _openrouter("ergo", "amazon/ergo-1.0", "Amazon Ergo 1.0", price=(1, 3),
                purpose="open weights, software agents"),
    _openrouter("nemotron", "nvidia/nemotron-3.5-super-vl", "Nemotron 3.5 Super", price=(0.15, 0.47),
                purpose="open weights, reads screenshots"),
)

# Model id prefix -> the lab's name, in the order the picker shows them.
LABS: dict[str, str] = {
    "google": "Google", "anthropic": "Anthropic", "openai": "OpenAI", "x-ai": "xAI", "meta": "Meta",
    "deepseek": "DeepSeek", "moonshotai": "Kimi", "z-ai": "Z.ai", "qwen": "Qwen", "minimax": "MiniMax",
    "mistralai": "Mistral", "xiaomi": "Xiaomi", "stepfun": "StepFun", "amazon": "Amazon", "nvidia": "NVIDIA",
}

BY_ALIAS: dict[str, Entry] = {e.alias: e for e in ENTRIES}

# Model ids a built-in alias used to point at. `config._upgrade_superseded`
# rewrites exactly these when it finds them frozen in a user's config.json --
# an id that is not listed here is treated as a deliberate pin and never
# touched, so this list must only ever grow with ids *we* shipped.
SUPERSEDED: dict[str, tuple[str, ...]] = {
    "fable": ("claude-fable-5-1", "anthropic/claude-fable-5.1"),
    "opus": ("claude-opus-5", "anthropic/claude-opus-5"),
    "sonnet": ("claude-sonnet-5", "anthropic/claude-sonnet-5"),
    "haiku": ("claude-haiku-4-5", "anthropic/claude-haiku-4.5"),
    "astra": ("gpt-6-astra", "openai/gpt-6-astra"),
    "sol": ("gpt-5.6-sol", "openai/gpt-5.6-sol", "gpt-6-sol", "openai/gpt-6-sol"),
    "terra": ("gpt-5.6-terra", "openai/gpt-5.6-terra"),
    "luna": ("gpt-5.6-luna", "openai/gpt-5.6-luna"),
    "grok": ("x-ai/grok-4.6",),
    "gemini": ("google/gemini-3.1-pro-preview",),
    "kimi": ("moonshotai/kimi-k3",),
    "deepseek": ("deepseek/deepseek-v4-pro",),
    "deepseek-flash": ("deepseek/deepseek-v4-flash",),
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

def price_label(alias: str) -> str:
    """`$4/$20` per Mtok, in/out. Rounded to cents because the listings carry
    per-token floats whose 4th decimal is noise, and a price column that
    sometimes renders 17 characters wide wrecks the layout."""
    entry = BY_ALIAS.get(alias)
    if entry is None:
        return "?"
    return "/".join(f"${round(p, 2):g}" for p in entry.price)


def lab_of(alias: str, model_id: str = "") -> str:
    """Whose model it is, as a key of `LABS`; "" when nobody we know."""
    entry = BY_ALIAS.get(alias)
    lab = (entry.ids["openrouter"] if entry else model_id).split("/")[0]
    return lab if lab in LABS else ""


def grouped(models: dict[str, str]) -> list[tuple[str, list[str]]]:
    """{alias: model id} as (lab, aliases), priciest first within a lab.
    Whatever is not in the catalog and not from a known lab comes last, under ""."""
    out: dict[str, list[str]] = {lab: [] for lab in (*LABS, "")}
    for alias, model_id in models.items():
        out[lab_of(alias, model_id)].append(alias)
    return [(lab, sorted(aliases, key=lambda a: (-PRICES.get(a, (0, 0))[1], a)))
            for lab, aliases in out.items() if aliases]
