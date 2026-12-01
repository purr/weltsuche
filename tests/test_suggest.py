"""offline tests of weltsuche/suggest.py: no network. the answers below are
the live answers of 2026-11-24, trimmed to a few suggestions each.
run: uv run --frozen pytest -q tests/test_suggest.py"""

import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from curl_cffi.requests.exceptions import DNSError

from tests.helpers import config
from weltsuche import net
from weltsuche import suggest as sg

# -- the endpoints' answers, as they came ------------------------------------------

GOOGLE_CHROME = ('["github",["github login","https://github.com/","github copilot"],["","How people build '
                 'software · GitHub",""],[],{"google:suggestrelevance":[650,649,601],"google:verbatimrelevance":1300,'
                 '"google:suggesttype":["QUERY","NAVIGATION","QUERY"],"google:clientdata":{"bpc":false,"tlw":false}}]')


GOOGLE_FIREFOX = ('["espressomaschine",["espressomaschine","espressomaschine siebträger"],[],'
                  '{"google:suggestsubtypes":[[512,433],[512]]}]')


YOUTUBE = ('window.google.ac.h(["espressomaschine",[["espressomaschine",0,[512]],["espressomaschine test",0,[512]],'
           '["espressomaschine entkalken",0,[512]]],{"k":1}])')


BING = ('["espressomaschine",["espressomaschine","espressomaschine siebträger","espressomaschine test"],[],[],'
        '{"google:suggestrelevance":[1300,1299,1298]}]')


BING_QSONHS = ('{"AS":{"Query":"espressomaschine","FullResults":1,"Results":[{"Type":"AS","Suggests":[{"Txt":'
               '"espressomaschine","Type":"AS","Sk":"","HCS":1},{"Txt":"espressomaschine siebträger","Type":"AS",'
               '"Sk":"AS1"}]}]}}')


DDG = '[{"phrase":"espressomaschine"},{"phrase":"espressomaschine siebträger"},{"phrase":"espressomaschine test"}]'


YAHOO = ('{"q":"espressomaschine","l":{"gprid":"BXltM_LrTAy50UYxKTRzUA"},"r":[{"k":"espressomaschinen","m":0},'
         '{"k":"espressomaschine fürs büro","m":0}]}')


BRAVE = ('["tokio",[{"type":"entity","is_entity":true,"q":"tokio hotel","name":"Tokio Hotel","desc":"German band",'
         '"category":"music","img":"https://imgs.search.brave.com/x","logo":true},{"type":"query","is_entity":false,'
         '"q":"tokio rust"}]]')


QWANT = ('{"status":"success","data":{"items":[{"value":"espressomaschine","suggestType":0},{"value":'
         '"espressomaschine test","suggestType":0}],"special":[]}}')


BAIDU = ('{"q":"咖啡机","p":false,"g":[{"type":"sug","sa":"s_1","q":"咖啡机什么牌子好","no_ai_sug":true},'
         '{"type":"sug","sa":"s_2","q":"咖啡机多少钱一台","no_ai_sug":true}],"slid":"247863213515007"}')


BAIDU_SU = 'cb({q:"咖啡机",p:false,s:["咖啡机什么牌子好","咖啡机多少钱一台"]});'


SO360 = ('{"errorcode":0,"ext":"nlpv=test_402","query":"咖啡机","result":[{"face":"","word":"咖啡机全自动研磨一体"},'
         '{"face":"","word":"咖啡机图片"}],"sleep":21600,"version":"revise"}')


YANDEX = ('["кофемашина",["кофемашина","кофемашина купить"],["",""],[],{"google:suggestrelevance":[295,114],'
          '"google:suggesttype":["QUERY","QUERY"],"google:verbatimrelevance":1}]')


NAVER = ('{\n"query" : ["아이폰"],\n"answer" : [],\n"intend" : [],\n"items" : [\n[["아이폰 18프로", "0"],'
         '["아이폰18", "0"]]\n]\n}')


NAVER_OLD = '{\n"query" : ["커피머신"],\n"items" : [\n[["커피머신"],["커피머신기"]]\n]\n}'


DAUM = ('["커피머신",["커피머신","커피머신 추천"],[],["http://search.daum.net/search?w=tot&DA=&q=a",'
        '"http://search.daum.net/search?w=tot&DA=&q=b"]]')


SEZNAM = ('{"source":"standard","id":"x","result":[{"text":[{"text":"kávovar","emphasized":true},{"text":" na kapsle",'
          '"emphasized":false}],"itemType":"ItemType.TEXT","userData":{"_count":885}},{"text":[{"text":"kávovar '
          'delonghi","emphasized":false}],"itemType":"ItemType.TEXT"}]}')


WIKIPEDIA = '["Espressomaschine",["Espressomaschine"],[""],["https://de.wikipedia.org/wiki/Espressomaschine"]]'


AMAZON = ('{"alias":"aps","prefix":"espressomaschine","suffix":"","suggestions":[{"suggType":"KeywordSuggestion",'
          '"type":"KEYWORD","value":"espressomaschine siebträger","refTag":"nb_sb_ss_i_2_16"},{"suggType":'
          '"WidgetSuggestion","type":"WIDGET","value":"a store page"}],"responseId":"10A1WY0YHFR24"}')


AMAZON_EMPTY = ('{"alias":"aps","prefix":"espressomaschine","suffix":null,"suggestions":[],"predictiveText":null,'
                '"responseId":"2WX03K3ADYG36","shuffled":false}')


EBAY = ('/**/vjo.darwin.domain.finding.autofill.AutoFill._do({"prefix":"machine &agrave; caf&eacute;","dict":"0",'
        '"res":{"sug":["machine à café","machine à café grain"],"categories":[[38250,"Café"]]}})')


TAOBAO = '{"result":[["咖啡机家用小型","100"],["咖啡机置物架","100"]],"tmall":"咖啡机"}'


BILIBILI = ('{"exp_str":"","code":0,"result":{"tag":[{"value":"咖啡机使用教程","term":"咖啡机使用教程","ref":0,'
            '"name":"<em class=\\"suggest_high_light\\">咖啡机</em>使用教程","spid":5}]},"stoken":"1"}')


TRENDS = (')]}\',\n{"default":{"topics":[{"mid":"/m/01vk_m","title":"Espressomaschine","type":"K\\u00fcchenger\\u00e4t"},'
          '{"mid":"/g/11p2kk9dts","title":"Ninja Luxe Caf\\u00e9 Pro Espressomaschine es701eub","type":'
          '"Espressomaschine"}]}}')


@pytest.mark.parametrize("parse, text, items", [
    (sg.parse_google, GOOGLE_CHROME, ["github login", "github copilot"]),
    (sg.parse_google, GOOGLE_FIREFOX, ["espressomaschine", "espressomaschine siebträger"]),
    (sg.parse_opensearch, GOOGLE_FIREFOX, ["espressomaschine", "espressomaschine siebträger"]),
    (sg.parse_youtube, YOUTUBE, ["espressomaschine", "espressomaschine test", "espressomaschine entkalken"]),
    (sg.parse_opensearch, BING, ["espressomaschine", "espressomaschine siebträger", "espressomaschine test"]),
    (sg.parse_bing_qsonhs, BING_QSONHS, ["espressomaschine", "espressomaschine siebträger"]),
    (sg.parse_duckduckgo, DDG, ["espressomaschine", "espressomaschine siebträger", "espressomaschine test"]),
    (sg.parse_yahoo, YAHOO, ["espressomaschinen", "espressomaschine fürs büro"]),
    (sg.parse_yahoo, '{"gossip":{"qry":"x","results":[{"key":"x y"}]}}', ["x y"]),
    (sg.parse_brave, BRAVE, ["tokio hotel", "tokio rust"]),
    (sg.parse_qwant, QWANT, ["espressomaschine", "espressomaschine test"]),
    (sg.parse_baidu, BAIDU, ["咖啡机什么牌子好", "咖啡机多少钱一台"]),
    (sg.parse_baidu, '{"q":"zzqxv","p":false,"slid":"1"}', []),
    (sg.parse_baidu_su, BAIDU_SU, ["咖啡机什么牌子好", "咖啡机多少钱一台"]),
    (sg.parse_so360, SO360, ["咖啡机全自动研磨一体", "咖啡机图片"]),
    (sg.parse_opensearch, YANDEX, ["кофемашина", "кофемашина купить"]),
    (sg.parse_naver, NAVER, ["아이폰 18프로", "아이폰18"]),
    (sg.parse_naver, NAVER_OLD, ["커피머신", "커피머신기"]),
    (sg.parse_opensearch, DAUM, ["커피머신", "커피머신 추천"]),
    (sg.parse_seznam, SEZNAM, ["kávovar na kapsle", "kávovar delonghi"]),
    (sg.parse_wikipedia, WIKIPEDIA, ["Espressomaschine"]),
    (sg.parse_amazon, AMAZON, ["espressomaschine siebträger"]),
    (sg.parse_amazon, AMAZON_EMPTY, []),
    (sg.parse_ebay, EBAY, ["machine à café", "machine à café grain"]),
    (sg.parse_ebay, '/**/vjo.darwin.domain.finding.autofill.AutoFill._do({"prefix":"zzqxv","dict":"0"})', []),
    (sg.parse_taobao, TAOBAO, ["咖啡机家用小型", "咖啡机置物架"]),
    (sg.parse_bilibili, BILIBILI, ["咖啡机使用教程"]),
    (sg.parse_bilibili, '{"code":0,"result":[]}', []),
    (sg.parse_trends, TRENDS, ["Espressomaschine", "Ninja Luxe Café Pro Espressomaschine es701eub"]),
])
def test_parsers(parse, text, items):
    assert parse(text).items == items


def test_entities_of_the_parsers():
    nav = sg.parse_google(GOOGLE_CHROME).entities
    assert nav == [{"name": "How people build software · GitHub", "kind": "site", "url": "https://github.com/"}]
    assert sg.parse_brave(BRAVE).entities == [{"name": "Tokio Hotel", "kind": "music", "description": "German band"}]
    wiki = sg.parse_wikipedia(WIKIPEDIA).entities[0]
    assert wiki["url"] == "https://de.wikipedia.org/wiki/Espressomaschine" and wiki["kind"] == "wikipedia article"
    assert sg.parse_trends(TRENDS).entities[0] == {"name": "Espressomaschine", "kind": "Küchengerät"}


@pytest.mark.parametrize("parse, text", [
    (sg.parse_opensearch, "<html><body>Error 400</body></html>"),
    (sg.parse_google, '{"a": 1}'),
    (sg.parse_qwant, '{"status":"error","data":{"error_code":24}}'),
    (sg.parse_bilibili, '{"code":-412,"message":"request was banned"}'),
    (sg.parse_baidu_su, "cb({q:\"x\",p:false});"),
    (sg.parse_amazon, '{"alias":"aps"}'),
])
def test_drift_is_a_parse_error(parse, text):
    with pytest.raises(sg.ParseError):
        parse(text)


def test_decode_by_declared_charset():
    gbk = BAIDU_SU.encode("gbk")
    assert sg.decode(gbk, "text/javascript; charset=gbk") == BAIDU_SU
    assert sg.decode(gbk, "text/javascript", fallback="gbk") == BAIDU_SU       # no charset named
    assert sg.decode("ä".encode(), "application/json; charset=nonsense") == "ä"  # unknown charset
    # mislabelled bytes are replaced, not raised
    assert sg.decode("ä".encode("latin-1"), "", fallback="utf-8") == "\ufffd"


def test_unwrap_jsonp_and_clean():
    assert sg._json('window.google.ac.h(["a",[]])') == ["a", []]
    assert sg._json('/**/a.b._do({"x":1});') == {"x": 1}
    assert sg._json('["plain"]') == ["plain"]
    # clean only collapses whitespace, the ideographic space too
    assert sg.clean(" kettle 　 descaler\n") == "kettle descaler"
    assert sg.clean("machine &agrave; caf&eacute; <em>x</em>") == "machine &agrave; caf&eacute; <em>x</em>"
    # google's spaced-out chinese, closed up; latin, japanese and korean spacing kept
    assert sg.close_han("降 噪 耳机 排行 榜 10 强", "zh") == "降噪耳机排行榜 10 强"
    assert sg.close_han("降噪耳机推荐 sony", "zh") == "降噪耳机推荐 sony"
    assert sg.close_han("ロボット掃除機 おすすめ", "zh") == "ロボット掃除機 おすすめ"
    assert sg.close_han("로봇청소기 추천", "ko") == "로봇청소기 추천"
    assert sg.close_han("東京 天気", "ja") == "東京 天気"                  # kanji only, still japanese


def test_text_key():
    assert sg.text_key("Espresso  Machine") == sg.text_key("espresso machine")
    assert sg.text_key("ＩＰＨＯＮＥ 15") == sg.text_key("iphone 15")
    assert sg.text_key("咖啡机 全自动") == sg.text_key("咖啡机全自动")
    assert sg.text_key("tokio hotel") != sg.text_key("tokiohotel")


# -- ranking ---------------------------------------------------------------------------

def test_merge_counts_relays_as_one_voice():
    lists = [("google", ["a b", "a c"]),
             ("bing", ["a d", "a c"]),
             ("duckduckgo", ["a d", "a c"]),
             ("yahoo", ["a e"])]
    merged = sg.merge(lists)
    texts = [s.text for s in merged]
    # "a c": google and bing (duckduckgo relays bing): two voices, first.
    # "a d" has two engines but one voice (bing's), so it does not outrank
    # google's own first suggestion by count, only by rank
    assert texts[0] == "a c"
    assert merged[0].engines == ["google", "bing", "duckduckgo"]
    assert set(texts) == {"a b", "a c", "a d", "a e"}
    assert texts.index("a d") > 0 and len(merged) == 4


def test_merge_entities_joins_names():
    o1 = sg.Outcome("wikipedia", entities=[{"name": "Espressomaschine", "kind": "wikipedia article",
                                            "url": "https://de.wikipedia.org/wiki/Espressomaschine"}])
    o2 = sg.Outcome("google_trends", entities=[{"name": "espressomaschine", "kind": "Küchengerät"},
                                               {"name": "Ninja Luxe", "kind": "Espressomaschine"}])
    out = sg.merge_entities([o1, o2])
    assert out[0].name == "Espressomaschine" and out[0].engines == ["wikipedia", "google_trends"]
    assert out[0].url.startswith("https://de.wikipedia.org/") and out[1].name == "Ninja Luxe"


# -- engines per language ----------------------------------------------------------------

def test_default_engines_per_language():
    assert sg.pick_engines("de", "de")[0] == ["google", "bing", "duckduckgo", "yahoo"]
    assert sg.pick_engines("en", "us")[0] == ["google", "bing", "duckduckgo", "yahoo"]
    assert sg.pick_engines("zh", "cn")[0] == ["google", "baidu", "so360", "bing", "duckduckgo"]
    assert "yahoo" in sg.pick_engines("zh", "tw")[0]               # yahoo taiwan
    assert sg.pick_engines("ru", "ru")[0] == ["google", "yandex", "bing", "duckduckgo"]
    assert sg.pick_engines("ko", "kr")[0] == ["google", "naver", "daum", "bing", "duckduckgo"]
    assert sg.pick_engines("cs", "cz")[0] == ["google", "seznam", "bing", "duckduckgo"]
    assert sg.pick_engines("ja", "jp")[0] == ["google", "yahoo_japan", "bing", "duckduckgo"]
    assert sg.pick_engines("ja", "us")[0] == ["google", "bing", "duckduckgo"]  # yahoo japan is japan's
    assert sg.pick_engines("ja", "us", ["yahoo_japan"])[1] == [
        "yahoo_japan: yahoo japan serves japan only: asked search.yahoo.co.jp (japanese suggestions)"]


def test_sets_names_and_aliases():
    shop, _ = sg.pick_engines("de", "de", ["shopping"])
    assert shop[-2:] == ["amazon", "ebay"] and shop[0] == "google"
    assert sg.pick_engines("zh", "cn", ["shopping"])[0][-1] == "taobao"
    assert sg.pick_engines("zh", "cn", ["video"])[0][-2:] == ["youtube", "bilibili"]
    assert sg.pick_engines("en", "us", ["all"])[0] == list(sg.ENGINES)
    assert sg.pick_engines("en", "us", ["ddg", "so", "yt", "Amazon", "amazon"])[0] == ["duckduckgo", "so360",
                                                                                      "youtube", "amazon"]
    assert sg.pick_engines("en", "us", "google, bing")[0] == ["google", "bing"]


def test_sets_leave_out_what_does_not_serve_the_region():
    names, notes = sg.pick_engines("ko", "kr", ["shopping"])
    assert "amazon" not in names and "ebay" not in names and "naver" in names
    assert "amazon (amazon has no store for kr" in notes[0] and "name the engine" in notes[0]
    # by name it is asked, and the reply says how
    names, notes = sg.pick_engines("ko", "kr", ["amazon"])
    assert names == ["amazon"] and notes == ["amazon: amazon has no store for kr: asked amazon.com"]
    assert "amazon" in sg.pick_engines("ko", "kr", ["all"])[0]
    names, notes = sg.pick_engines("de", "ch", ["shopping"])
    assert names[-2:] == ["amazon", "ebay"] and not notes             # amazon.de serves switzerland


def test_unknown_engines_are_named_and_defaults_asked():
    names, notes = sg.pick_engines("de", "de", ["nonsense"])
    assert names == sg.default_engines("de", "de")
    assert "'nonsense'" in notes[0] and "defaults" in notes[1]
    names, notes = sg.pick_engines("de", "de", ["bing", "nonsense"])
    assert names == ["bing"] and len(notes) == 1


def test_region_maps():
    assert sg.amazon_store("de")[1] == "A1PA6795UKMFR9" and sg.amazon_store("ch") == sg.amazon_store("de")
    assert sg.amazon_store("xx") == sg.AMAZON["us"]
    hosts = [urlsplit(a.url).hostname for a in sg._plan_amazon("x", "de", "de")]
    assert hosts == ["completion.amazon.de", "completion.amazon.co.uk"]
    # completion.amazon.in answered 502; the eu service answers for india
    assert urlsplit(sg._plan_amazon("x", "en", "in")[0].url).hostname == "completion.amazon.co.uk"
    assert [urlsplit(a.url).hostname for a in sg._plan_yahoo("x", "en", "gb")] == ["uk.search.yahoo.com",
                                                                                   "search.yahoo.com"]
    assert sg.region_code("en", "gb") == "uk-en" and sg.region_code("de", "de") == "de-de" and sg.region_code("x", "") == "wt-wt"
    assert sg.google_hl("zh", "tw") == "zh-TW" and sg.google_hl("zh", "cn") == "zh-CN" and sg.google_hl("de", "de") == "de"


# -- the alphabet --------------------------------------------------------------------------

def test_alphabet_probes_per_script():
    latin, notes = sg.alphabet_probes("espressomaschine", "de")
    assert latin == list("abcdefghijklmnopqrstuvwxyz0123456789") and not notes
    zh, _ = sg.alphabet_probes("咖啡机", "zh")
    assert zh[:5] == ["评测", "推荐", "价格", "怎么样", "区别"] and zh[-1] == "9" and len(zh) <= sg.ALPHABET_MAX
    ru, notes = sg.alphabet_probes("кофемашина", "ru")
    assert ru[:3] == ["отзывы", "купить", "сравнение"] and len(ru) == 36 and not notes
    ko, _ = sg.alphabet_probes("커피머신", "ko")
    assert ko[:3] == ["후기", "추천", "비교"] and "ㄱ" in ko
    ja, notes = sg.alphabet_probes("コーヒーメーカー", "ja")
    assert ja[:3] == ["評価", "比較", "おすすめ"] and len(ja) == sg.ALPHABET_MAX
    assert "not asked" in notes[0]                                 # the kana that did not fit are named
    # a language without a table: the query's own script
    sr, _ = sg.alphabet_probes("кафе апарат", "xx")
    assert sr[0] == "а"
    none, notes = sg.alphabet_probes("กาแฟ", "th")
    assert none == [] and "nothing extra" in notes[0]


def test_script_of():
    assert sg.script_of("iphone 15") == "latin"
    assert sg.script_of("東京 ラーメン") == "kana"
    assert sg.script_of("咖啡机") == "cjk"
    assert sg.script_of("123") == ""


# -- the whole call, against a fake runtime ---------------------------------------------------

class Headers(dict):
    def get(self, key, default=None):
        return super().get(key.lower(), default)


class Resp:
    def __init__(self, status, body, url, ctype="application/json; charset=utf-8", headers=None):
        self.status_code = status
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.url = url
        self.headers = Headers({"content-type": ctype, **{k.lower(): v for k, v in (headers or {}).items()}})

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")


class FakeHttp:
    """answers by host and path; a route is a function (params, kw) -> (status, body[, ctype, headers])."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def profiles(self):
        return ["chrome", "safari", "firefox"]

    async def get(self, name, url, **kw):
        parts = urlsplit(url)
        self.calls.append((name, parts.hostname + parts.path, kw))
        route = self.routes.get(parts.hostname + parts.path)
        if route is None:
            raise AssertionError(f"unexpected request to {url}")
        status, body, *rest = route(kw.get("params") or {}, kw)
        return Resp(status, body, url, *rest)


class Breakers:
    def __init__(self):
        self.open_ = {}

    async def status(self, name):
        return (True, self.open_[name][1], self.open_[name][0]) if name in self.open_ else (False, "", 0)

    async def open(self, name, seconds, reason):
        self.open_[name] = (seconds, reason)


class Cache:
    def __init__(self):
        self.data = {}

    async def get(self, key, ttl):
        return json.loads(self.data[key]) if key in self.data else None

    async def put(self, key, value):
        self.data[key] = json.dumps(value)


def runtime(routes):
    return SimpleNamespace(config=config(), http=FakeHttp(routes), breakers=Breakers(), cache=Cache())


def ok(body, ctype="application/json; charset=utf-8"):
    return lambda params, kw: (200, body, ctype)


GOOGLE_DE = json.dumps(["espressomaschine", ["espressomaschine siebträger", "espressomaschine test",
                                             "espressomaschine klein"], ["", "", ""], [],
                        {"google:suggesttype": ["QUERY", "QUERY", "QUERY"]}], ensure_ascii=False)


BING_DE = json.dumps(["espressomaschine", ["espressomaschine", "espressomaschine siebträger", "espressomaschine kaufen"]],
                     ensure_ascii=False)


DDG_DE = json.dumps([{"phrase": p} for p in ("espressomaschine", "espressomaschine siebträger", "espressomaschine kaufen")],
                    ensure_ascii=False)


YAHOO_US = json.dumps({"q": "espressomaschine", "r": [{"k": "espressomaschine test"}, {"k": "espressomaschine aldi"}]})


def de_routes():
    return {
        "suggestqueries.google.com/complete/search": ok(GOOGLE_DE, "text/javascript; charset=UTF-8"),
        "api.bing.com/osjson.aspx": ok(BING_DE),
        "duckduckgo.com/ac/": ok(DDG_DE, "application/javascript; charset=UTF-8"),
        "de.search.yahoo.com/sugg/gossip/gossip-de-ura/": lambda p, kw: (429, "", "text/html"),
        "search.yahoo.com/sugg/gossip/gossip-us-ura/": ok(YAHOO_US),
    }


def test_suggest_merges_falls_back_and_caches():
    rt = runtime(de_routes())
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de"))
    assert (r.lang, r.region, r.error) == ("de", "de", "")
    assert [s.text for s in r.suggestions] == ["espressomaschine siebträger", "espressomaschine test",
                                               "espressomaschine aldi", "espressomaschine klein",
                                               "espressomaschine kaufen"]
    assert r.suggestions[0].engines == ["google", "bing", "duckduckgo"]
    assert list(r.per_engine) == ["google", "bing", "duckduckgo", "yahoo"]
    notes = " | ".join(r.notes)
    # yahoo germany's 429 rested its host and the us host answered: both said
    assert "yahoo: answered by search.yahoo.com/sugg/gossip/gossip-us-ura/ after de.search.yahoo.com" in notes
    assert rt.breakers.open_["suggest:de.search.yahoo.com"][0] == rt.config.BREAKER_RATE_LIMIT_S
    assert "'espressomaschine' itself is a suggestion of bing, duckduckgo" in notes
    # every request is spaced per host at GAP_S, json accepted, a session per engine
    for name, where, kw in rt.http.calls:
        assert name.startswith("suggest_") and kw["gap"] == sg.GAP_S and kw["document"] is False
        assert kw["bucket"] == "suggest:" + where.split("/")[0] and kw["check"] is False
    # yahoo's answer came from its fallback (the us site for a german query):
    # not cached, the others are
    assert sorted(k.split("|")[2] for k in rt.cache.data) == ["bing", "duckduckgo", "google"]

    # the same call again: google, bing and duckduckgo from the cache; yahoo
    # asked again (its german host still resting), the fallback said again
    before = len(rt.http.calls)
    again = asyncio.run(sg.suggest(rt, "espressomaschine", "de"))
    assert [where for _, where, _ in rt.http.calls[before:]] == ["search.yahoo.com/sugg/gossip/gossip-us-ura/"]
    assert [s.text for s in again.suggestions] == [s.text for s in r.suggestions]
    assert "from the cache (up to a day old): google, bing, duckduckgo" in again.notes
    assert any(n.startswith("yahoo: answered by search.yahoo.com/sugg/gossip/gossip-us-ura/ after "
                            "de.search.yahoo.com/sugg/gossip/gossip-de-ura/ resting") for n in again.notes)
    # fresh skips it
    before = len(rt.http.calls)
    asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["google"], fresh=True))
    assert len(rt.http.calls) == before + 1


def test_refusal_is_asked_again_under_other_profiles():
    def amazon(params, kw):
        if kw["impersonate"] == "chrome":
            return 403, "<html>forbidden</html>", "text/html"
        return 200, AMAZON
    rt = runtime({"completion.amazon.de/api/2017/suggestions": amazon})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["amazon"]))
    assert r.per_engine == {"amazon": ["espressomaschine siebträger"]} and not r.error
    tries = [(kw["impersonate"], kw["spaced"]) for _, _, kw in rt.http.calls]
    assert tries == [("chrome", True), ("safari", False)]
    assert rt.http.calls[0][2]["params"]["mid"] == "A1PA6795UKMFR9"


def test_wall_on_every_profile_rests_the_host_and_tries_the_next_endpoint():
    def wall(p, kw):
        return 200, "<html><title>Just a moment...</title></html>", "text/html"

    rt = runtime({"completion.amazon.de/api/2017/suggestions": wall,
                  "completion.amazon.co.uk/api/2017/suggestions": ok(AMAZON)})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["amazon"]))
    assert r.per_engine["amazon"] == ["espressomaschine siebträger"]
    assert rt.breakers.open_["suggest:completion.amazon.de"][0] == rt.config.BREAKER_BLOCK_S
    assert any("refused under every browser profile" in n for n in r.notes)
    assert sum(1 for _, where, _ in rt.http.calls if where.startswith("completion.amazon.de")) == 3


def test_google_403_is_a_throttle_without_rotation():
    rt = runtime({"suggestqueries.google.com/complete/search": lambda p, kw: (403, "<html>403</html>", "text/html")})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["google"]))
    assert len(rt.http.calls) == 1                         # no other profile, no second client on the resting host
    assert rt.breakers.open_["suggest:suggestqueries.google.com"][0] == sg.GOOGLE_REST_S
    assert r.error.startswith("no suggestions: every engine failed")
    assert any("google throttles this address" in n for n in r.notes) and not rt.cache.data


def test_drift_and_bugs_are_notes_not_failures():
    def broken(params, kw):
        raise RuntimeError("boom")
    rt = runtime({"api.bing.com/osjson.aspx": ok("<html><body>" + "x" * 30000 + "</body></html>", "text/html"),
                  "api.bing.com/qsonhs.aspx": ok(BING_QSONHS),
                  "duckduckgo.com/ac/": broken})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["bing", "duckduckgo"]))
    assert r.per_engine == {"bing": ["espressomaschine", "espressomaschine siebträger"]}
    notes = " | ".join(r.notes)
    assert "unreadable answer" in notes and "answered by api.bing.com/qsonhs.aspx" in notes
    assert "duckduckgo: internal error" in notes and not r.error


def test_nothing_found_and_empty_query():
    rt = runtime({"completion.amazon.de/api/2017/suggestions": ok(AMAZON_EMPTY)})
    r = asyncio.run(sg.suggest(rt, "zzqxv kkjq", "de", engines=["amazon"]))
    assert r.suggestions == [] and "no engine knows a completion" in r.error
    assert not rt.cache.data                               # an empty answer is not remembered
    r = asyncio.run(sg.suggest(rt, "   ", "de"))
    assert r.error.startswith("empty query") and len(rt.http.calls) == 1


def test_caps_are_named():
    many = json.dumps(["kettle", [f"kettle {i}" for i in range(15)], [""] * 15, [], {}])
    rt = runtime({"suggestqueries.google.com/complete/search": ok(many)})
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], max_per_engine=10))
    assert len(r.per_engine["google"]) == 10 and "capped at max_per_engine=10: google had 15" in r.notes
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], max_per_engine=500))
    assert any("out of range" in n for n in r.notes) and len(r.per_engine["google"]) == 15


def test_entities_and_navigation_come_apart():
    rt = runtime({"suggestqueries.google.com/complete/search": ok(GOOGLE_CHROME),
                  "de.wikipedia.org/w/api.php": ok(WIKIPEDIA)})
    r = asyncio.run(sg.suggest(rt, "github", "de", engines=["google", "wikipedia"]))
    assert [s.text for s in r.suggestions] == ["github login", "github copilot"]   # no wikipedia titles, no urls
    assert {e.url for e in r.entities} == {"https://github.com/", "https://de.wikipedia.org/wiki/Espressomaschine"}
    assert r.per_engine["wikipedia"] == ["Espressomaschine"]


def test_alphabet_run_dedupes_and_counts(monkeypatch):
    monkeypatch.setattr(sg, "ALPHABET_JITTER_S", (0.0, 0.0))

    def google(params, kw):
        q = params["q"]
        # every probe brings one completion of its own, one shared by all,
        # and the probe itself
        return 200, json.dumps([q, [q, f"{q}x", "kettle descaler"], ["", "", ""], [], {}])
    rt = runtime({"suggestqueries.google.com/complete/search": google})
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], alphabet=True))
    asked = [kw["params"]["q"] for _, _, kw in rt.http.calls]
    assert len(asked) == 1 + 36 and asked.count("kettle") == 1 and "kettle z" in asked and "kettle 9" in asked
    assert r.per_engine["google"] == ["kettle", "kettlex", "kettle descaler"]
    assert "kettle ax" in r.expanded and "kettle descaler" not in r.expanded and "kettle a" not in r.expanded
    assert len(r.expanded) == 36
    # the probe itself ("kettle a") is left out of `expanded`, and said so
    assert any(n.startswith("alphabet: 36 probes on google") and "the first 10 suggestions of each" in n
               and "36 that were the probe itself ('kettle' + letter) left out" in n for n in r.notes)


def test_alphabet_run_stops_at_the_first_failure(monkeypatch):
    monkeypatch.setattr(sg, "ALPHABET_JITTER_S", (0.0, 0.0))

    def google(params, kw):
        if params["q"] == "kettle c":
            return 429, "", "text/html"
        return 200, json.dumps([params["q"], [params["q"] + "1"]])
    rt = runtime({"suggestqueries.google.com/complete/search": google})
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], alphabet=True))
    asked = [kw["params"]["q"] for _, _, kw in rt.http.calls]
    assert "kettle d" not in asked                         # a rate-limited google is not asked on
    assert r.expanded == ["kettle a1", "kettle b1"]
    # "c" was asked and failed: unanswered, not "not asked"
    assert any("stopped after 2 of 36 probes" in n and "unanswered: c d" in n for n in r.notes)


def test_a_failing_cache_or_breaker_never_raises():
    class Broken:
        async def get(self, key, ttl):
            raise OSError("disk gone")

        async def put(self, key, value):
            raise OSError("disk gone")

    rt = runtime(de_routes())
    rt.cache = Broken()
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["google"]))
    assert "internal error" in r.notes[0] and r.error


def test_cached_texts_are_cleaned_again_and_labels_stay_short():
    rt = runtime({})
    key = sg._cache_key("google", "降噪耳机", "zh", "cn")
    rt.cache.data[key] = json.dumps({"items": ["降噪耳机 英文", "降噪耳机英文", 7], "entities": [], "via": "x"})
    hit = asyncio.run(sg._cached(rt, "google", "降噪耳机", "zh", "cn"))
    assert hit.items == ["降噪耳机英文"] and hit.cached
    assert sg._plan_trends("降噪 耳机", "zh", "cn")[0].label == "trends.google.com/trends/api/autocomplete/..."
    assert sg._plan_google("x", "de", "de")[0].label == "suggestqueries.google.com/complete/search"


def test_waf_challenge_is_a_refusal():
    ask = sg._plan_amazon("x", "de", "de")[0]
    resp = Resp(202, "", ask.url, "text/html", {"x-amzn-waf-action": "challenge"})
    with pytest.raises(net.Blocked):
        sg.read_answer(resp, ask, "x")
    # a suggestion that reads like a wall phrase is no wall
    resp = Resp(200, json.dumps(["just a", ["just a moment", "are you a robot"]]), ask.url)
    assert sg.read_answer(resp, sg.Ask(ask.url, {}, sg.parse_opensearch), "just a").items == ["just a moment",
                                                                                               "are you a robot"]


# -- regressions: what the review of 2026-11-24 broke --------------------------------------

def google_answer(params, kw):
    """google's chrome client: the probe and one completion of it."""
    return 200, json.dumps([params["q"], [params["q"] + "1"], [""], [], {}], ensure_ascii=False)


class Recording(FakeHttp):
    """answers every request with `body`, recording the hosts asked."""

    def __init__(self, body):
        super().__init__({})
        self.body = body

    async def get(self, name, url, **kw):
        self.calls.append((name, urlsplit(url).hostname, kw))
        return Resp(200, self.body, url)


@pytest.mark.parametrize("lang", ["0/x", "ab?", "a#b", "x.y", "中文", "e n"])
def test_a_lang_never_names_a_host(lang):
    # the wikipedia host was made from lang: "0/x" asked the host "0"
    # (0.0.0.0, this machine on linux), "ab?" and "a#b" a name on the local
    # network
    rt = runtime({})
    rt.http = Recording(WIKIPEDIA)
    r = asyncio.run(sg.suggest(rt, "kaffee", lang, engines=["wikipedia"]))
    assert [host for _, host, _ in rt.http.calls] == ["en.wikipedia.org"] and r.lang == "en"
    assert any(n.startswith(f"lang {lang!r} is no language code") for n in r.notes)
    assert sg._plan_wikipedia("x", "0/x", "") == []        # the plan refuses it on its own too


def test_suggestion_texts_are_kept_as_written():
    # clean() decoded entities and dropped tags for every engine: these came
    # back as "", "html", "& in url", "tag", "vector c++"
    def answer(q, items):
        return json.dumps([q, items, [""] * len(items), [], {}])
    assert sg.parse_google(answer("&nbsp", ["&nbsp;", "&nbsp; html", "&amp; in url"])).items == [
        "&nbsp;", "&nbsp; html", "&amp; in url"]
    assert sg.parse_google(answer("<br", ["<br> tag", "<br/> vs <br>", "vector<int> c++"])).items == [
        "<br> tag", "<br/> vs <br>", "vector<int> c++"]
    # ebay alone writes its accents as entities, and decodes them
    assert sg.parse_ebay(EBAY).items == ["machine à café", "machine à café grain"]


def test_japanese_keeps_its_spaces_and_chinese_is_closed_up():
    # kanji-only japanese ("東京 天気") lost its space: the text alone has no kana to tell
    ja = json.dumps(["東京 天", ["東京 天気", "東京 天気 1時間"], ["", ""], [], {}], ensure_ascii=False)
    zh = json.dumps(["降噪耳机 ", ["降 噪 耳机 推荐", "降噪耳机 sony"], ["", ""], [], {}], ensure_ascii=False)
    rt = runtime({"suggestqueries.google.com/complete/search": lambda p, kw: (200, ja if p["hl"] == "ja" else zh)})
    r = asyncio.run(sg.suggest(rt, "東京 天", "ja", engines=["google"]))
    assert r.per_engine["google"] == ["東京 天気", "東京 天気 1時間"]
    assert asyncio.run(sg._cached(rt, "google", "東京 天", "ja", r.region)).items == ["東京 天気", "東京 天気 1時間"]
    r = asyncio.run(sg.suggest(rt, "降噪耳机", "zh", engines=["google"]))
    assert r.per_engine["google"] == ["降噪耳机推荐", "降噪耳机 sony"]


def test_a_refusal_raised_by_the_request_rotates_profiles_too():
    # a toll net could not pay raises Blocked from the request itself: that
    # skipped the other profiles, rested both amazon hosts an hour and said
    # "refused under every browser profile" after one
    class Tolled(FakeHttp):
        async def get(self, name, url, **kw):
            self.calls.append((name, urlsplit(url).hostname, kw))
            if kw["impersonate"] == "chrome":
                raise net.Blocked("anubis toll again right after paying it")
            return Resp(200, AMAZON, url)
    rt = runtime({})
    rt.http = Tolled({})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["amazon"]))
    assert [kw["impersonate"] for _, _, kw in rt.http.calls] == ["chrome", "safari"]
    assert r.per_engine == {"amazon": ["espressomaschine siebträger"]} and not rt.breakers.open_


def test_googles_captcha_redirect_is_one_request_and_said_so():
    class Sorry(FakeHttp):
        async def get(self, name, url, **kw):
            self.calls.append((name, urlsplit(url).hostname, kw))
            return Resp(200, "<html>sorry</html>", "https://www.google.com/sorry/index?continue=x", "text/html")
    rt = runtime({})
    rt.http = Sorry({})
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"]))
    assert len(rt.http.calls) == 1
    assert rt.breakers.open_["suggest:suggestqueries.google.com"][0] == rt.config.BREAKER_BLOCK_S
    assert "refused under chrome (google's hosts throttle by address; another profile is not tried)" in r.notes[0]


def test_the_alphabet_run_ends_by_its_deadline(monkeypatch):
    # scaled down: a 1 s run whose fourth probe hangs. checked only between
    # probes, the run waited out the hanging probe's own 45 s, so a call
    # could take 165 s
    monkeypatch.setattr(sg, "ALPHABET_JITTER_S", (0.0, 0.0))
    monkeypatch.setattr(sg, "ALPHABET_MIN_LEFT_S", 0.05)

    class Hanging(FakeHttp):
        async def get(self, name, url, **kw):
            await asyncio.sleep(30 if kw["params"]["q"] == "kettle d" else 0.1)
            return await super().get(name, url, **kw)
    rt = runtime({})
    rt.config.SUGGEST_ALPHABET_DEADLINE_S = 1.0
    rt.http = Hanging({"suggestqueries.google.com/complete/search": google_answer})
    started = time.monotonic()
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], alphabet=True))
    assert time.monotonic() - started < 2.5
    assert r.expanded == ["kettle a1", "kettle b1", "kettle c1"]
    assert any("google failed on 'kettle d': no answer before the run's 1.0s limit" in n and "unanswered: d e" in n
               for n in r.notes)


def test_a_hanging_engine_is_cut_at_its_deadline():
    class Hanging(FakeHttp):
        async def get(self, name, url, **kw):
            if "bing" in url:
                await asyncio.sleep(30)
            return await super().get(name, url, **kw)
    rt = runtime({})
    rt.config.SUGGEST_ENGINE_DEADLINE_S = 0.3
    rt.http = Hanging(de_routes())
    started = time.monotonic()
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["google", "bing"]))
    assert time.monotonic() - started < 2
    assert "google" in r.per_engine and any(n.startswith("bing: no answer within 0.3s (SUGGEST_ENGINE_DEADLINE_S)")
                                            for n in r.notes)
    assert not any("|bing|" in k for k in rt.cache.data)    # a failure is not cached


def test_a_cancelled_call_stops_at_once():
    # the client gave up: no engine and no alphabet probe may go on, and the
    # cancellation is not swallowed into a reply
    class Hanging(FakeHttp):
        async def get(self, name, url, **kw):
            self.calls.append(url)
            await asyncio.sleep(30)

    async def run():
        rt = runtime({})
        rt.http = Hanging({})
        task = asyncio.create_task(sg.suggest(rt, "kettle", "en", engines=["google", "bing"], alphabet=True))
        await asyncio.sleep(0.1)
        task.cancel()
        started = time.monotonic()
        with pytest.raises(asyncio.CancelledError):
            await task
        return time.monotonic() - started, rt
    took, rt = asyncio.run(run())
    assert took < 1 and not rt.cache.data and not rt.breakers.open_


def test_a_fault_in_the_alphabet_run_keeps_the_engines_answers(monkeypatch):
    # a fault in the run (here the cache) failed the whole call, the engines'
    # answers with it
    monkeypatch.setattr(sg, "ALPHABET_JITTER_S", (0.0, 0.0))

    class FlakyCache(Cache):
        async def get(self, key, ttl):
            if key.endswith("|kettle a"):
                raise OSError("disk gone")
            return await super().get(key, ttl)
    rt = runtime({"suggestqueries.google.com/complete/search": google_answer, "api.bing.com/osjson.aspx": ok(BING_DE)})
    rt.cache = FlakyCache()
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google", "bing"], alphabet=True))
    assert not r.error and list(r.per_engine) == ["google", "bing"] and r.expanded == []
    assert any(n.startswith("alphabet: stopped after 0 of 36 probes") and "internal error" in n for n in r.notes)
    # and a fault outside the probes
    monkeypatch.setattr(sg, "alphabet_probes", lambda q, lang: 1 / 0)
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google", "bing"], alphabet=True, fresh=True))
    assert not r.error and list(r.per_engine) == ["google", "bing"]
    assert any(n.startswith("alphabet: internal error") and n.endswith("nothing was added") for n in r.notes)


def test_every_engine_that_does_not_serve_the_region_is_named():
    # "all" asked amazon.com, ebay.com and yahoo's us site for korea unnamed
    names, notes = sg.pick_engines("ko", "kr", ["all"])
    assert names == list(sg.ENGINES)
    assert "amazon: amazon has no store for kr: asked amazon.com" in notes
    assert "ebay: ebay has no site for kr: asked ebay.com" in notes
    assert "yahoo: yahoo has no site for kr: asked search.yahoo.com (us suggestions)" in notes
    # a set leaves amazon out, the caller names it too: asked, and not "left out"
    names, notes = sg.pick_engines("ko", "kr", ["shopping", "amazon"])
    assert "amazon" in names and "ebay" not in names
    assert any("ebay (ebay has no site for kr)" in n and "amazon (" not in n for n in notes)


def test_wrong_types_cost_no_requests(monkeypatch):
    monkeypatch.setattr(sg, "ALPHABET_JITTER_S", (0.0, 0.0))
    rt = runtime({"suggestqueries.google.com/complete/search": google_answer})
    # the string "false" was true: 36 more requests to google
    r = asyncio.run(sg.suggest(rt, "kettle", "en", engines=["google"], alphabet="false", fresh="no"))
    assert len(rt.http.calls) == 1 and not r.expanded
    rt = runtime(de_routes())
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=5))      # was an internal error
    assert r.notes[0] == "engines=5 is no list of engine names: the defaults were asked" and "google" in r.per_engine
    for bad in (True, float("inf"), "many"):
        r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["google"], max_per_engine=bad))
        assert f"max_per_engine={bad!r} is no number: 10 used" in r.notes


def test_region_codes():
    rt = runtime({"api.bing.com/osjson.aspx": ok(BING_DE)})
    r = asyncio.run(sg.suggest(rt, "kettle", "en", "uk", engines=["bing"]))
    assert r.region == "gb" and rt.http.calls[-1][2]["params"]["market"] == "en-GB"
    for bad in ("ää", "usa"):                                # "usa" was dropped without a word
        r = asyncio.run(sg.suggest(rt, "kettle", "en", bad, engines=["bing"]))
        assert r.region == "" and any(n.startswith(f"region {bad!r} is no country code") for n in r.notes)
        assert "market" not in rt.http.calls[-1][2]["params"]


def test_yahoo_hosts_as_measured():
    # be answered http 404 and ie an empty list (2026-11-24): no longer a
    # default voice there, and asked by name they go to the us site, said so
    assert "yahoo" not in sg.default_engines("fr", "be") and "yahoo" not in sg.default_engines("en", "ie")
    assert sg.pick_engines("en", "ie", ["yahoo"])[1] == ["yahoo: yahoo has no site for ie: asked search.yahoo.com "
                                                          "(us suggestions)"]
    # the hosts the builder assumed, measured since
    for cc in ("se", "ch", "sg", "ph", "id", "vn", "th", "nz", "dk", "no", "fi", "pe", "co", "cl", "ve", "ar"):
        assert sg._plan_yahoo("x", "en", cc)[0].host == f"{cc}.search.yahoo.com"


def test_trends_never_sends_a_dot_segment():
    # curl resolves "." and ".." in a path: /autocomplete/.. asked /trends/api/
    assert sg._plan_trends("..", "de", "de")[0].url.endswith("/autocomplete/%2E%2E")
    assert sg._plan_trends(".", "de", "de")[0].url.endswith("/autocomplete/%2E")
    assert sg._plan_trends("a/../b", "de", "de")[0].url.endswith("/autocomplete/a%2F..%2Fb")


def test_lone_surrogates_and_long_queries():
    rt = runtime({"suggestqueries.google.com/complete/search": google_answer})
    # a lone surrogate failed every engine as a weltsuche bug (no url or cache key takes it)
    r = asyncio.run(sg.suggest(rt, "kaffee \ud800", "de", engines=["google"]))
    assert not r.error and r.query == "kaffee �" and "lone surrogates" in r.notes[0]
    r.model_dump_json()
    # 5599 characters went to every engine as they were
    r = asyncio.run(sg.suggest(rt, "kaffee " * 800, "de", engines=["google"]))
    sent = rt.http.calls[-1][2]["params"]["q"]
    assert len(sent) <= sg.MAX_QUERY_CHARS and sent.endswith("kaffee") and r.query == sent
    assert r.notes[0].startswith(f"query cut to its first {len(sent)} of 5599 characters")
    # a word that ends at the limit is kept whole; one word longer than it is cut there
    r = asyncio.run(sg.suggest(rt, "a" * sg.MAX_QUERY_CHARS + " b", "de", engines=["google"]))
    assert r.query == "a" * sg.MAX_QUERY_CHARS
    r = asyncio.run(sg.suggest(rt, "降噪耳机" * 100, "zh", engines=["google"]))
    assert len(r.query) == sg.MAX_QUERY_CHARS
    # a word cut that keeps less than half falls back to the hard cut ("a " and 300 letters was "a")
    r = asyncio.run(sg.suggest(rt, "a " + "b" * 300, "de", engines=["google"]))
    assert r.query == "a " + "b" * 198


def test_a_wikipedia_that_does_not_resolve_rests_nothing():
    class NoDns(FakeHttp):
        async def get(self, name, url, **kw):
            raise DNSError(f"Could not resolve host: {urlsplit(url).hostname}")
    rt = runtime({})
    rt.http = NoDns({})
    r = asyncio.run(sg.suggest(rt, "kaffee", "xx", engines=["wikipedia"]))
    # "there is no xx.wikipedia.org" was also said when dns was down here
    assert r.notes[0].startswith("wikipedia: xx.wikipedia.org does not resolve: no wikipedia in this language, "
                                 "or dns failed here")
    assert not rt.breakers.open_


def test_a_redirect_is_named_and_a_private_address_is_not_read():
    consent = "https://consent.yahoo.com/v2/collectConsent?sessionId=1"

    class Redirected(FakeHttp):
        async def get(self, name, url, **kw):
            self.calls.append((name, urlsplit(url).hostname, kw))
            if "de.search" in url:                           # a consent page: named, not "drift"
                return Resp(200, "<html><body>We value your privacy</body></html>", consent, "text/html")
            # the us host's answer, as if it came from yahoo malaysia's new host
            return Resp(200, YAHOO, "https://malaysia.search.yahoo.com/sugg/gossip/gossip-my-ura/?x=1")
    rt = runtime({})
    rt.http = Redirected({})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["yahoo"]))
    notes = " | ".join(r.notes)
    assert f"de.search.yahoo.com/sugg/gossip/gossip-de-ura/: redirected to {consent}, which is no suggestion list" in notes
    assert "format may have changed" not in notes
    # read, and named: "answered by" the host that answered, the redirect said
    assert r.per_engine["yahoo"] == ["espressomaschinen", "espressomaschine fürs büro"]
    assert ("answered by malaysia.search.yahoo.com/sugg/gossip/gossip-my-ura/ after" in notes
            and "search.yahoo.com/sugg/gossip/gossip-us-ura/ redirected there" in notes)
    assert not rt.cache.data                                 # neither a fallback's nor another host's answer
    assert urlsplit(sg._plan_yahoo("kopi", "ms", "my")[0].url).hostname == "malaysia.search.yahoo.com"

    class Local(FakeHttp):
        async def get(self, name, url, **kw):
            resp = Resp(200, YAHOO, url)
            resp.primary_ip = "127.0.0.1"                    # a hosts file pointing the host here
            return resp
    rt = runtime({})
    rt.http = Local({})
    r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["yahoo"]))
    assert not r.per_engine and "answered from 127.0.0.1, which is no public address" in " | ".join(r.notes)
    assert rt.breakers.open_["suggest:de.search.yahoo.com"][0] == rt.config.BREAKER_NETWORK_S
    ask = sg._plan_yahoo("x", "de", "de")[0]
    resp = Resp(200, YAHOO, ask.url)
    resp.primary_ip = "8.8.8.8"
    assert sg.read_answer(resp, ask, "x").items             # a public address is read


def test_a_huge_answer_is_not_read_and_a_big_one_is_read_aside(monkeypatch):
    # a 3.5 mb list was read whole on the event loop, 1.5 s
    ask = sg.Ask("https://api.bing.com/osjson.aspx", {}, sg.parse_opensearch)
    big = json.dumps(["x", [f"x {i}" for i in range(20000)]])
    assert sg.THREAD_READ_BYTES < len(big) < sg.MAX_ANSWER_BYTES
    threads = []
    real = asyncio.to_thread

    async def spy(fn, *args):
        threads.append(fn.__name__)
        return await real(fn, *args)
    monkeypatch.setattr(asyncio, "to_thread", spy)
    assert len(asyncio.run(sg._read_answer(Resp(200, big, ask.url), ask, "x")).items) == 20000
    assert threads == ["read_answer"]
    monkeypatch.setattr(sg, "MAX_ANSWER_BYTES", 100_000)
    with pytest.raises(sg.ParseError, match="not read"):
        sg.read_answer(Resp(200, big, ask.url), ask, "x")


@pytest.mark.parametrize("parse, text", [
    (sg.parse_bing_qsonhs, '{"AS":{"Results":{"a":1}}}'),
    (sg.parse_so360, '{"result": 5}'),
    (sg.parse_seznam, '{"result":[{"text":[{"text":5}]}]}'),
    (sg.parse_bilibili, '{"code":0,"result":{"tag":7}}'),
    (sg.parse_google, '["x",["x a"],[""],[],{"google:suggesttype":{"0":"QUERY"}}]'),
    (sg.parse_qwant, '{"status":"success","data":[]}'),
    (sg.parse_ebay, '{"prefix":"x","res":["a"]}'),
])
def test_json_of_another_shape_is_drift_not_a_bug(parse, text):
    # five parsers raised TypeError, AttributeError or KeyError on these, read
    # as "internal error, a weltsuche bug"; qwant's read as "no suggestions"
    ask = sg.Ask("https://api.example.org/x", {}, parse)
    with pytest.raises(sg.ParseError):
        sg.read_answer(Resp(200, text, ask.url), ask, "x")


def test_drift_of_shape_is_named_as_drift():
    rt = runtime({"sug.so.360.cn/suggest": ok('{"result": 5}')})
    r = asyncio.run(sg.suggest(rt, "咖啡机", "zh", engines=["so360"]))
    assert r.notes[0].startswith("so360: sug.so.360.cn/suggest: unreadable answer, the format may have changed: "
                                 "json of an unexpected shape (TypeError")


def test_what_a_parser_leaves_out_is_named():
    assert sg.parse_amazon(AMAZON).skipped == "left out 1 that is no search ('a store page' WIDGET)"
    rt = runtime({"completion.amazon.de/api/2017/suggestions": ok(AMAZON)})
    for _ in range(2):                                       # asked, then from the cache: said both times
        r = asyncio.run(sg.suggest(rt, "espressomaschine", "de", engines=["amazon"]))
        assert "amazon: left out 1 that is no search ('a store page' WIDGET)" in r.notes
    assert len(rt.http.calls) == 1


# -- yahoo japan: an application id read from its page --------------------------------

# the live answer of 2026-11-24 for ロボット掃除機, trimmed to three; its
# session id (@id, and ai= in each url) replaced by a placeholder
YAHOO_JAPAN = json.dumps({"@query": "ロボット掃除機", "@id": "00000000-0000-4000-8000-000000000000",
                          "@totalResultsReturned": 3, "Result": [
                              {"Mark": "web_short_raw", "Suggest": "ロボット掃除機 比較",
                               "Url": "https://search.yahoo.co.jp/search?ei=UTF-8&p=x&ai=00000000-0000-4000-8000-"
                                      "000000000000&at=s"},
                              {"Mark": "web_long_raw", "Suggest": "ロボット掃除機 水拭き", "Url": ""},
                              {"Mark": "web_search_trend", "Suggest": "ロボット掃除機 日本製", "Url": ""}]},
                         ensure_ascii=False)


YAHOO_JAPAN_EMPTY = json.dumps({"@query": "zzqxv", "@id": "00000000-0000-4000-8000-000000000000",
                                "@totalResultsReturned": 0, "Result": []})


# search.yahoo.co.jp's page cut to the search box config of its next.js
# data; the appid, logging ids and session id replaced by placeholders
APPID = "dj0zaiZpPWV4YW1wbGUmcz1jb25zdW1lcnNlY3JldCZ4PTAw"


YAHOO_JAPAN_PAGE = ('<!DOCTYPE html><html lang="ja"><head><title>Yahoo!検索</title></head><body>'
                    '<script id="__NEXT_DATA__" type="application/json">{"props":{"searchBox":{"query":"",'
                    '"nextFormParams":{"ei":"UTF-8","fr":"sfp_as"},"isAssistSearchEnable":true,"config":{"page":'
                    '"web_search","options":{"appid":"' + APPID + '","device":"pc","gen":2,"pq":""},"log":'
                    '{"spaceid":"0","sessionId":"00000000-0000-4000-8000-000000000000"}}}}}</script></body></html>')


YJ_API = "n-assist-search.yahooapis.jp/SuggestSearchService/V5/webassistSearch"


def test_parse_yahoo_japan():
    assert sg.parse_yahoo_japan(YAHOO_JAPAN).items == ["ロボット掃除機 比較", "ロボット掃除機 水拭き",
                                                       "ロボット掃除機 日本製"]
    assert sg.parse_yahoo_japan("cb(" + YAHOO_JAPAN + ");").items[0] == "ロボット掃除機 比較"   # its page asks jsonp
    assert sg.parse_yahoo_japan(YAHOO_JAPAN_EMPTY).items == []
    with pytest.raises(sg.ParseError):
        sg.parse_yahoo_japan('{"Error":{"Message":"x"}}')


def yahoo_japan_routes(page=YAHOO_JAPAN_PAGE, valid=(APPID,)):
    def api(params, kw):
        if params.get("appid") not in valid:
            return 403, '{"Error":{"Message":"Your Request was Forbidden"}}', "application/json"
        return 200, YAHOO_JAPAN if params["query"] == "ロボット掃除機" else YAHOO_JAPAN_EMPTY
    return {"search.yahoo.co.jp/": lambda p, kw: (200, page, "text/html; charset=utf-8"), YJ_API: api}


def asked(rt, where):
    return [kw for _, w, kw in rt.http.calls if w == where]


def test_yahoo_japan_reads_the_appid_from_its_page_once_a_day():
    rt = runtime(yahoo_japan_routes())
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert r.per_engine == {"yahoo_japan": ["ロボット掃除機 比較", "ロボット掃除機 水拭き", "ロボット掃除機 日本製"]}
    assert not r.error
    page, api = asked(rt, "search.yahoo.co.jp/"), asked(rt, YJ_API)
    assert len(page) == 1 and page[0]["document"] is True and page[0]["bucket"] == "suggest:search.yahoo.co.jp"
    assert api[0]["params"] == {"query": "ロボット掃除機", "device": "pc", "gen": "2", ".src": "srcht", "appid": APPID}
    assert api[0]["referer"] == "https://search.yahoo.co.jp/"
    # another query: the id comes from the cache, the page is not asked again
    asyncio.run(sg.suggest(rt, "zzqxv", "ja", engines=["yahoo_japan"]))
    assert len(asked(rt, "search.yahoo.co.jp/")) == 1 and len(asked(rt, YJ_API)) == 2


def test_yahoo_japan_page_without_an_appid_is_a_named_failure():
    rt = runtime(yahoo_japan_routes(page="<html><title>Yahoo!検索</title><body>メンテナンス中</body></html>"))
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert r.error.startswith("no suggestions: every engine failed")
    note = next(n for n in r.notes if n.startswith("yahoo_japan: "))
    assert "search.yahoo.co.jp/ (the page that carries the application id)" in note
    assert "no application id in it" in note
    assert not asked(rt, YJ_API) and not rt.cache.data and not rt.breakers.open_


def test_yahoo_japan_page_refused_rests_its_host():
    rt = runtime({"search.yahoo.co.jp/": lambda p, kw: (429, "", "text/html")})
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert rt.breakers.open_["suggest:search.yahoo.co.jp"][0] == rt.config.BREAKER_RATE_LIMIT_S
    assert any("rate limited" in n and n.startswith("yahoo_japan: search.yahoo.co.jp/") for n in r.notes)
    # resting: the page is not asked again, and the reply says why
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert len(rt.http.calls) == 1 and any("resting" in n for n in r.notes)


def test_yahoo_japan_reads_a_new_appid_when_the_cached_one_is_refused():
    rt = runtime(yahoo_japan_routes())
    rt.cache.data["suggest|v2|yahoo_japan|appid"] = json.dumps({"appid": "dj0zaiZpPW9sZCZzPTAw"})
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert r.per_engine["yahoo_japan"][0] == "ロボット掃除機 比較" and not r.error
    assert [kw["params"]["appid"] for kw in asked(rt, YJ_API)] == ["dj0zaiZpPW9sZCZzPTAw", APPID]
    assert len(asked(rt, "search.yahoo.co.jp/")) == 1
    assert json.loads(rt.cache.data["suggest|v2|yahoo_japan|appid"]) == {"appid": APPID}
    # a refusal of the id is no wall: one try, no other profile, no rest
    assert not rt.breakers.open_


def test_yahoo_japan_refusing_the_id_just_read_is_named_and_rests_the_endpoint():
    rt = runtime(yahoo_japan_routes(valid=()))
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert len(asked(rt, YJ_API)) == 1 and len(asked(rt, "search.yahoo.co.jp/")) == 1
    assert any("http 403 from n-assist-search.yahooapis.jp, its application id refused" in n for n in r.notes)
    # an id read a moment ago and refused is no stale id: asking again (the
    # cached id, the page, the new id) would only repeat three requests a call
    assert rt.breakers.open_["suggest:n-assist-search.yahooapis.jp"][0] == rt.config.BREAKER_BLOCK_S
    r = asyncio.run(sg.suggest(rt, "おすすめ", "ja", engines=["yahoo_japan"]))
    assert len(rt.http.calls) == 2 and any("resting" in n for n in r.notes)


def test_yahoo_japan_page_that_is_a_wall_rests_its_host():
    wall = "<html><head><title>Just a moment...</title></head><body>checking your browser</body></html>"
    rt = runtime(yahoo_japan_routes(page=wall))
    r = asyncio.run(sg.suggest(rt, "ロボット掃除機", "ja", engines=["yahoo_japan"]))
    assert rt.breakers.open_["suggest:search.yahoo.co.jp"][0] == rt.config.BREAKER_BLOCK_S
    assert any("refused" in n and "just a moment" in n for n in r.notes)
    assert not asked(rt, YJ_API)


# -- baidu's su answer -------------------------------------------------------------------

def test_baidu_su_reads_a_suggestion_with_a_bracket():
    # the pattern stopped at the first ] before a comma: '["a],'
    text = 'window.baidu.sug({q:"a",p:false,s:["a],b","c"]});'
    assert sg.parse_baidu_su(text).items == ["a],b", "c"]
