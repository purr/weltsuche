"""offline tests of the cross-module follow-ups of the 2026-11-25 review:
config keys the code reads that the example did not know."""

from types import SimpleNamespace

import pytest

from weltsuche import settings


def config(**over):
    return SimpleNamespace(**{**settings._keys(settings.EXAMPLE), **over})


def test_the_deadline_and_budget_keys_the_code_reads_are_known(tmp_path):
    (tmp_path / "config.py").write_text('CRAWL_DEADLINE_S = 60\nFILES_DEADLINE_S = 70\nMAPS_DEADLINE_S = 80\n'
                                        'FILES_ENGINE_BUDGET = {"bing": 3}\n', encoding="utf-8")
    cfg, _, unknown = settings.load(tmp_path)
    assert unknown == []
    assert (cfg.CRAWL_DEADLINE_S, cfg.FILES_DEADLINE_S, cfg.MAPS_DEADLINE_S, cfg.FILES_ENGINE_BUDGET) == \
        (60, 70, 80, {"bing": 3})


@pytest.mark.parametrize("over, fault", [
    ({"CRAWL_DEADLINE_S": 0}, "CRAWL_DEADLINE_S must be > 0"),
    ({"FILES_DEADLINE_S": -1}, "FILES_DEADLINE_S must be > 0"),
    ({"MAPS_DEADLINE_S": 0}, "MAPS_DEADLINE_S must be > 0"),
    ({"FILES_ENGINE_BUDGET": {"bingo": 1}}, "FILES_ENGINE_BUDGET: 'bingo' is not a web engine"),
    ({"FILES_ENGINE_BUDGET": {"bing": -1}}, "FILES_ENGINE_BUDGET['bing'] must be >= 0"),
])
def test_a_deadline_or_budget_out_of_range_is_refused(over, fault):
    assert settings.config_faults(config(**over)) == [fault]


def test_a_budget_of_the_wrong_shape_is_refused(tmp_path):
    (tmp_path / "config.py").write_text('FILES_ENGINE_BUDGET = {"bing": "two"}\n', encoding="utf-8")
    with pytest.raises(settings.ConfigError, match="FILES_ENGINE_BUDGET has the wrong shape"):
        settings.load(tmp_path)
