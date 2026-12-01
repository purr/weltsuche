import pytest

from weltsuche.engines import common


def _hits(*titles):
    return [common.Hit(title=t, url="https://example.com/a", snippet="") for t in titles]


@pytest.mark.parametrize("query, title", [
    # by substrings the decoy check threw the inflected and unaccented ones away (2026-11-30);
    # a compound and hangul keep matching as substrings
    ("лечение сахарного диабета", "Сахарный диабет: лечения и профилактика"),
    ("Mietminderung Schimmel", "Mietminderungen wegen Schimmelbefall"),
    ("Kündigungsfrist Mietvertrag Wohnung", "Kündigungsfristen für Mietverträge"),
    ("leczenia cukrzycy", "Cukrzyca: objawy i leczenie"),
    ("léčby cukrovky", "Cukrovka a její léčba"),
    ("lecba cukrovky", "Cukrovka a její léčba"),
    ("diabeteksen hoito", "Diabetes ja sen hoidon periaatteet"),
    ("θεραπείες διαβήτου", "Θεραπεία του διαβήτη"),
    ("당뇨병 치료", "당뇨병 치료 방법"),
])
def test_an_inflected_or_unaccented_word_of_the_query_still_matches(query, title):
    assert common.looks_relevant(query, _hits(title))


@pytest.mark.parametrize("query, titles", [
    ("лечение сахарного диабета", ["Погода в Москве на неделю", "Лечебница доктора Айболита: новости"]),
    ("plain text accounting beancount importer", ["Play Plain Game - Free Daily Guessing Game"]),
    ("Mietminderung Schimmel", ["Mietspiegel Berlin 2026", "Schimpfwörter im Alltag"]),
])
def test_a_decoy_that_shares_no_stem_with_the_query_is_still_one(query, titles):
    assert not common.looks_relevant(query, _hits(*titles))


def test_tokens_shown_counts_an_inflected_word():
    tokens = common.query_tokens("лечение сахарного диабета")
    assert common.tokens_shown(tokens, "сахарный диабет: лечения и профилактика") == 3
    assert common.tokens_shown(tokens, "лечебница доктора айболита") == 0
