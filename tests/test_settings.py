"""offline tests of settings.py: the example config and what load()
refuses.
run: uv run --frozen pytest -q tests/test_settings.py"""

import json

import pytest

from tests.helpers import config
from weltsuche import app, settings
from weltsuche import engines as engines_mod
from weltsuche import fetch as fetch_mod
from weltsuche.runtime import Runtime

# -- deadline and budget keys ------------------------------------------------------------

def test_the_deadline_and_budget_keys_the_code_reads_are_known(tmp_path):
    (tmp_path / "config.py").write_text('CRAWL_DEADLINE_S = 60\nFILES_DEADLINE_S = 70\nMAPS_DEADLINE_S = 80\n'
                                        'FILES_ENGINE_BUDGET = {"bing": 3}\n', encoding="utf-8")
    cfg, _, unknown = settings.load(tmp_path)
    assert unknown == []
    assert (cfg.CRAWL_DEADLINE_S, cfg.FILES_DEADLINE_S, cfg.MAPS_DEADLINE_S, cfg.FILES_ENGINE_BUDGET) == \
        (60, 70, 80, {"bing": 3})


def test_the_suggest_deadlines_and_the_pacing_are_settings_with_the_old_defaults(tmp_path):
    assert (config().SUGGEST_ALPHABET_DEADLINE_S, config().SUGGEST_ENGINE_DEADLINE_S) == (100, 45)
    assert (config().PACING_MAX_GAP_S, config().PACING_EASE_AFTER) == (300, 10)
    (tmp_path / "config.py").write_text("SUGGEST_ALPHABET_DEADLINE_S = 90\nSUGGEST_ENGINE_DEADLINE_S = 30\n"
                                        "PACING_MAX_GAP_S = 240\nPACING_EASE_AFTER = 5\n", encoding="utf-8")
    cfg, _, unknown = settings.load(tmp_path)
    assert unknown == []
    assert (cfg.SUGGEST_ALPHABET_DEADLINE_S, cfg.SUGGEST_ENGINE_DEADLINE_S, cfg.PACING_MAX_GAP_S,
            cfg.PACING_EASE_AFTER) == (90, 30, 240, 5)


@pytest.mark.parametrize("over, fault", [
    ({"CRAWL_DEADLINE_S": 0}, "CRAWL_DEADLINE_S must be > 0"),
    ({"FILES_DEADLINE_S": -1}, "FILES_DEADLINE_S must be > 0"),
    ({"MAPS_DEADLINE_S": 0}, "MAPS_DEADLINE_S must be > 0"),
    ({"FILES_ENGINE_BUDGET": {"bingo": 1}}, "FILES_ENGINE_BUDGET: 'bingo' is not a web engine"),
    ({"FILES_ENGINE_BUDGET": {"bing": -1}}, "FILES_ENGINE_BUDGET['bing'] must be >= 0"),
    ({"SUGGEST_ALPHABET_DEADLINE_S": 0}, "SUGGEST_ALPHABET_DEADLINE_S must be > 0"),
    ({"SUGGEST_ENGINE_DEADLINE_S": -5}, "SUGGEST_ENGINE_DEADLINE_S must be > 0"),
    ({"PACING_MAX_GAP_S": 0}, "PACING_MAX_GAP_S must be > 0"),
    ({"PACING_EASE_AFTER": 0}, "PACING_EASE_AFTER must be a whole number >= 1"),
    ({"PACING_EASE_AFTER": 2.5}, "PACING_EASE_AFTER must be a whole number >= 1"),
    ({"CALL_DEADLINE_S": 0}, "CALL_DEADLINE_S must be > 0"),
    ({"BREAKER_MAX_REST_S": 0}, "BREAKER_MAX_REST_S must be > 0"),
    ({"SEARCH_QUEUE_GRACE_S": -1}, "SEARCH_QUEUE_GRACE_S must be >= 0"),
    ({"DECOY_STRIKES": 0}, "DECOY_STRIKES must be a whole number >= 1"),
    ({"DECOY_STRIKES": 2.5}, "DECOY_STRIKES must be a whole number >= 1"),
    ({"DISCUSSION_ENGINES": {"*": ["redit"], "de": []}}, "DISCUSSION_ENGINES: 'redit' not an engine"),
])
def test_a_deadline_or_budget_out_of_range_is_refused(over, fault):
    assert settings.config_faults(config(**over)) == [fault]


def test_a_budget_of_the_wrong_shape_is_refused(tmp_path):
    (tmp_path / "config.py").write_text('FILES_ENGINE_BUDGET = {"bing": "two"}\n', encoding="utf-8")
    with pytest.raises(settings.ConfigError, match="FILES_ENGINE_BUDGET has the wrong shape"):
        settings.load(tmp_path)


# -- what load() refuses -----------------------------------------------------------------

@pytest.mark.parametrize("line, key", [("TIMEOUT_S = 0", "TIMEOUT_S"), ("SAFE_SEARCH = 'none'", "SAFE_SEARCH"),
                                       ("CACHE_MAX_MB = -1", "CACHE_MAX_MB"),
                                       ("ENGINE_GAPS = {'nosuch': 1.0}", "ENGINE_GAPS"),
                                       ("IMPERSONATE = 'netscape4'", "IMPERSONATE"),
                                       ("FETCH_RESCUE = ['wayback', 'carrier pigeon']", "FETCH_RESCUE"),
                                       ("SEARCH_ESCALATION_GLOBAL_INDEX = 'no'",
                                        "SEARCH_ESCALATION_GLOBAL_INDEX has the wrong shape"),
                                       ("MEMORY_CAP_MB = 4096.0", "MEMORY_CAP_MB must be a whole number"),
                                       ("DISCUSSION_ENGINES = {'en': ['reddit']}",
                                        r'DISCUSSION_ENGINES needs a "\*" entry')])
def test_load_refuses_values_the_tools_cannot_run_with(tmp_path, line, key):
    (tmp_path / "config.py").write_text(line + "\n", encoding="utf-8")
    with pytest.raises(settings.ConfigError, match=key):
        settings.load(tmp_path)


def test_runtime_refuses_a_config_from_elsewhere(tmp_path):
    with pytest.raises(settings.ConfigError, match="SITE_GAP_S must be >= 0"):
        Runtime(config(SITE_GAP_S=-1), tmp_path)


@pytest.mark.parametrize("name", ["local", "docs", "searxng_local"])
@pytest.mark.parametrize("table, value", [("ENGINE_SETS", {"*": ["bing"]}),
                                          ("SITE_ENGINES", ("bing", ["example.org"]))])
def test_search_names_cannot_shadow_user_aliases(tmp_path, table, value, name):
    with pytest.raises(settings.ConfigError, match=rf"{table}.*{name}.*rename"):
        settings.load(tmp_path, {table: {name: value}})


def test_known_profile_names_and_aliases_load(tmp_path):
    (tmp_path / "config.py").write_text("IMPERSONATE = 'chrome124'\nIMPERSONATE_FALLBACKS = ['safari_ios', 'firefox']\n",
                                        encoding="utf-8")
    cfg, _, _ = settings.load(tmp_path)
    assert cfg.IMPERSONATE == "chrome124"


def test_a_set_on_the_command_line_goes_over_config_py_and_is_checked(tmp_path):
    (tmp_path / "config.py").write_text("TORRENTS_AND_ONION = True\n", encoding="utf-8")
    assert settings.load(tmp_path)[0].TORRENTS_AND_ONION is True
    assert settings.load(tmp_path, {"TORRENTS_AND_ONION": False})[0].TORRENTS_AND_ONION is False
    with pytest.raises(settings.ConfigError, match="--set: TORRENT is no setting"):
        settings.load(tmp_path, {"TORRENT": True})
    with pytest.raises(settings.ConfigError, match="TORRENTS_AND_ONION has the wrong shape"):
        settings.load(tmp_path, {"TORRENTS_AND_ONION": "False"})


def test_the_plugin_hands_its_switch_to_the_server_as_json():
    # claude code renders a boolean option as json (false, seen 2026-12-08), which --set reads as a bool
    manifest = json.loads((settings.PACKAGE.parent / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    option = manifest["userConfig"]["torrents_and_onion"]
    assert (option["type"], option["default"]) == ("boolean", False)
    args = manifest["mcpServers"]["weltsuche"]["args"]
    at = args.index("--set")
    assert args[at + 1] == "TORRENTS_AND_ONION=${user_config.torrents_and_onion}" and at < args.index("serve")
    assert app._setting("TORRENTS_AND_ONION=false") == ("TORRENTS_AND_ONION", False)
    assert app._setting("TORRENTS_AND_ONION=true") == ("TORRENTS_AND_ONION", True)
    assert app._parser().parse_args(["--set", "TORRENTS_AND_ONION=true", "serve"]).set == [("TORRENTS_AND_ONION", True)]


# -- the example config ------------------------------------------------------------------

def test_example_config_is_sound(tmp_path):
    cfg, _, unknown = settings.load(tmp_path)
    assert not unknown
    assert cfg.IMPERSONATE_FALLBACKS and cfg.IMPERSONATE not in cfg.IMPERSONATE_FALLBACKS
    assert set(cfg.FETCH_RESCUE) <= set(fetch_mod.RESCUES)
    for name, by_lang in cfg.ENGINE_SETS.items():
        assert "*" in by_lang, name
        for members in by_lang.values():
            for m in members:
                assert m in engines_mod.names(cfg), (name, m)


# -- config checks -----------------------------------------------------------------------

def test_config_faults_name_a_log_level_and_a_default_language_that_cannot_work():
    assert settings.config_faults(config()) == []
    assert settings.config_faults(config(LOG_LEVEL="verbose")) == [
        "LOG_LEVEL is 'verbose'; it takes DEBUG, INFO, WARNING, ERROR, CRITICAL"]
    assert settings.config_faults(config(LOG_LEVEL="warning")) == []
    for lang in ("", "english", "EN", "zh-TW"):
        assert settings.config_faults(config(DEFAULT_LANG=lang)) == [
            f"DEFAULT_LANG is {lang!r}; it takes a lowercase language code like \"en\" or \"de\""]
    assert settings.config_faults(config(DEFAULT_LANG="fil")) == []


def test_config_faults_name_an_escalation_step_named_twice():
    assert settings.config_faults(config(SEARCH_ESCALATION=["deep", "browser", "deep"])) == [
        "SEARCH_ESCALATION: 'deep' named more than once; each step runs once"]
    assert settings.config_faults(config(SEARCH_ESCALATION=["searxng", "deep"])) == []
