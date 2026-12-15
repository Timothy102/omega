import json

import pytest

from omega import catalog, config, models_check

# --- catalog invariants -------------------------------------------------

def test_default_provider_is_a_real_route():
    for entry in catalog.ENTRIES:
        assert entry.ids, f"{entry.alias} has no routes"
        assert entry.default_provider in entry.ids


def test_fallbacks_point_at_real_aliases():
    for entry in catalog.ENTRIES:
        if entry.fallback:
            assert entry.fallback in catalog.BY_ALIAS, f"{entry.alias} -> {entry.fallback}"


def test_no_fallback_cycles():
    for entry in catalog.ENTRIES:
        seen, cur = {entry.alias}, entry.fallback
        while cur:
            assert cur not in seen - {entry.alias} or cur != entry.alias, f"cycle at {cur}"
            if cur in seen:
                pytest.fail(f"fallback cycle through {cur}")
            seen.add(cur)
            cur = catalog.BY_ALIAS[cur].fallback


def test_every_alias_is_priced_and_described():
    for entry in catalog.ENTRIES:
        assert entry.price[0] >= 0 and entry.price[1] >= 0
        assert entry.purpose.strip()


def test_models_for_drops_fallbacks_the_route_cannot_serve():
    """An OpenAI-only user's `codex` must not fall back to an alias their
    single key cannot reach -- a dangling fallback is a runtime crash."""
    openai_only = catalog.models_for("openai")
    dangling = {alias: entry["fallback"] for alias, entry in openai_only.items()
                if "fallback" in entry and entry["fallback"] not in openai_only}
    assert not dangling
    # `spark` is OpenRouter-only, so it is absent from the OpenAI route.
    assert "spark" not in openai_only
    assert "sol" in openai_only and openai_only["sol"]["model"] == "gpt-6-sol"


def test_openrouter_can_serve_every_alias():
    """One key, every model -- the claim onboarding makes to users."""
    assert set(catalog.models_for("openrouter")) == set(catalog.BY_ALIAS)


def test_claude_is_reachable_both_natively_and_via_openrouter():
    opus = catalog.BY_ALIAS["opus"]
    assert opus.ids["anthropic"] == "claude-opus-5-5"
    assert opus.ids["openrouter"] == "anthropic/claude-opus-5.5"
    assert catalog.providers_for("opus") == ["anthropic", "openrouter"]


# --- superseded-model upgrade ------------------------------------------

def _load_with(tmp_path, monkeypatch, models):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "providers": {"anthropic": {"type": "anthropic", "apiKey": "k"},
                      "openrouter": {"baseUrl": "https://openrouter.ai/api/v1", "apiKey": "k"}},
        "models": models,
        "roles": {"main": {"alias": "opus"}},
    }))
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    return config.load()


def test_frozen_alias_is_upgraded_to_the_current_model(tmp_path, monkeypatch):
    cfg = _load_with(tmp_path, monkeypatch, {
        "opus": {"model": "claude-opus-5", "provider": "anthropic", "context": 1048576},
    })
    assert cfg.models["opus"].model == "claude-opus-5-5"


def test_upgrade_respects_the_route_the_user_chose(tmp_path, monkeypatch):
    """Someone routing Claude through OpenRouter keeps routing it through
    OpenRouter -- the upgrade changes the version, never the provider."""
    cfg = _load_with(tmp_path, monkeypatch, {
        "opus": {"model": "anthropic/claude-opus-5", "provider": "openrouter", "context": 1048576},
    })
    assert cfg.models["opus"].provider == "openrouter"
    assert cfg.models["opus"].model == "anthropic/claude-opus-5.5"


def test_a_hand_pinned_model_is_never_touched(tmp_path, monkeypatch):
    cfg = _load_with(tmp_path, monkeypatch, {
        "opus": {"model": "claude-opus-4-8", "provider": "anthropic", "context": 200000},
    })
    assert cfg.models["opus"].model == "claude-opus-4-8"
    assert cfg.models["opus"].context == 200000


def test_a_custom_alias_is_never_touched(tmp_path, monkeypatch):
    cfg = _load_with(tmp_path, monkeypatch, {
        "mine": {"model": "some/local-thing", "provider": "openrouter", "context": 8000},
    })
    assert cfg.models["mine"].model == "some/local-thing"


def test_upgrade_keeps_user_added_overrides(tmp_path, monkeypatch):
    cfg = _load_with(tmp_path, monkeypatch, {
        "opus": {"model": "claude-opus-5", "provider": "anthropic",
                 "context": 1048576, "effort": "xhigh"},
    })
    assert cfg.models["opus"].model == "claude-opus-5-5"
    assert cfg.models["opus"].effort == "xhigh"


def test_superseded_ids_are_not_also_current_ids():
    """A retired id that is still live would make load() rewrite an entry
    into itself forever -- and would mean we retired something by mistake."""
    for alias, old_ids in catalog.SUPERSEDED.items():
        current = set(catalog.BY_ALIAS[alias].ids.values())
        assert not (set(old_ids) & current), alias


# --- models check -------------------------------------------------------

def test_resolve_matches_anthropics_dated_snapshots():
    known = {"claude-haiku-4-5-20251001": (200000, 1.0, 5.0)}
    assert models_check._resolve("claude-haiku-4-5", known) == "claude-haiku-4-5-20251001"
    assert models_check._resolve("claude-opus-9", known) is None


def test_dated_snapshot_is_not_reported_as_a_newer_model():
    known = {"claude-haiku-4-5-20251001": (), "claude-haiku-4-5": ()}
    assert models_check._newer_than("claude-haiku-4-5", known) == []


def test_newer_model_in_the_same_family_is_reported():
    known = {"openai/gpt-5.6-sol": (), "openai/gpt-6-sol": ()}
    assert models_check._newer_than("openai/gpt-5.6-sol", known) == ["openai/gpt-6-sol"]


def test_variants_are_not_upgrades():
    known = {"openai/gpt-6-sol": (), "openai/gpt-6-sol-pro": (), "openai/gpt-6-sol:batch": ()}
    assert models_check._newer_than("openai/gpt-6-sol", known) == []


def test_price_drift_ignores_float_noise_but_catches_real_changes():
    assert not models_check._price_differs((0.9464, 1.8928), (0.9464, 1.8928))
    assert not models_check._price_differs((0.15001, 0.5), (0.15, 0.5))
    assert models_check._price_differs((0.6, 2.2), (0.15, 0.5))
    assert not models_check._price_differs((None, None), (1.0, 2.0))


def test_compare_reports_a_retired_id():
    listings = {"openrouter": models_check.Listing(
        provider="openrouter",
        models={catalog.BY_ALIAS[a].ids["openrouter"]: (None, None, None)
                for a in catalog.BY_ALIAS if a != "grok"})}
    kinds = {(f.alias, f.kind) for f in models_check.compare(listings)}
    assert ("grok", "missing") in kinds


def test_compare_stays_silent_for_routes_it_could_not_check():
    listings = {"openrouter": models_check.Listing(provider="openrouter", error="boom")}
    assert models_check.compare(listings) == []


# --- presentation -------------------------------------------------------

def test_grouped_covers_every_alias_exactly_once():
    aliases = sorted(catalog.BY_ALIAS)
    seen = [a for _label, members in catalog.grouped(aliases) for a in members]
    assert sorted(seen) == aliases


def test_grouped_files_unknown_aliases_under_custom():
    groups = dict((label, members) for label, members in catalog.grouped(["opus", "my-local"]))
    assert groups["Custom — from your config.json"] == ["my-local"]


def test_grouped_orders_a_tier_cheapest_first():
    for _label, members in catalog.grouped(sorted(catalog.BY_ALIAS)):
        costs = [catalog.BY_ALIAS[a].price[1] for a in members]
        assert costs == sorted(costs)


def test_price_label_rounds_to_cents():
    assert catalog.price_label("opus") == "$4/$20"
    assert catalog.price_label("deepseek-flash") == "$0.08/$0.16"
    assert catalog.price_label("nope") == "?"


def test_picker_rows_line_up_with_their_aliases():
    """Group headers are rows with no alias behind them; if the two lists
    ever drift, selecting a model silently picks a different one."""
    from omega.ui.tui.modals import ModelPickerScreen

    models = {a: config.Model(a, e.default_entry["model"], e.default_provider, e.context)
              for a, e in catalog.BY_ALIAS.items()}
    screen = ModelPickerScreen(models, current="opus")
    assert len(screen.rows) == len(screen.aliases)
    assert screen.aliases.count(None) == len(catalog.grouped(sorted(models)))
    for row, alias in zip(screen.rows, screen.aliases, strict=True):
        assert (alias is None) == row.disabled
        if alias:
            assert row.id == f"model-{alias}"
    assert [a for a in screen.aliases if a] == sorted(models, key=lambda a: (
        [t for t, _ in catalog.TIERS].index(catalog.tier_of(a)), catalog.BY_ALIAS[a].price[1], a))


def test_picker_row_names_the_route_and_its_alternates():
    from omega.ui.tui.modals import ModelPickerScreen

    models = {"opus": config.Model("opus", "claude-opus-5-5", "anthropic", 1048576)}
    row = ModelPickerScreen(models, current=None)._row("opus")
    assert "anthropic" in row and "or openrouter" in row
    assert "$4/$20" in row


def test_readme_catalog_table_matches_the_code():
    """The README table was the fifth hand-kept copy of the catalog and the
    one nobody remembered to update. Now it just has to agree."""
    import pathlib
    import re

    readme = pathlib.Path(__file__).resolve().parent.parent / "README.md"
    rows = re.findall(r"^\| `([\w.-]+)` \| `([^`]+)` \|", readme.read_text(), re.M)
    documented = dict(rows)
    for alias, entry in catalog.BY_ALIAS.items():
        assert alias in documented, f"{alias} is missing from the README catalog table"
        assert documented[alias] == entry.ids[entry.default_provider], alias
