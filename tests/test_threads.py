"""offline tests of the texts the thread readers build, as research's lead
reads them (research._lead_parts): where a thread's opening post ends, and
where a q&a page's question and answers begin.
run: uv run --frozen pytest -q tests/test_threads.py"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import Http, JsonResp
from weltsuche import forums
from weltsuche import research as research_mod
from weltsuche.sites import hn, reddit, stack_exchange

FORUMS = Path(__file__).parent / "pages" / "forums"


def _forum_text(name, url):
    """the text forums.thread builds of the saved page `name`."""
    read = forums.thread((FORUMS / f"{name}.html").read_text(encoding="utf-8"), url)
    assert read is not None
    return read[0]

# -- reddit ------------------------------------------------------------------------------

# a post page in the markup reddit served on 2026-11-28 (sites/reddit.reddit_thread): a post of two
# paragraphs, a comment with a reply, and a comment
_REDDIT_POST = """<html><body>
<shreddit-post id="t3_abc" post-title="Pump hums at night" author="alice" score="10" comment-count="3"
  created-timestamp="2026-11-24T18:16:46.780000+0000" subreddit-prefixed-name="r/pumps"
  permalink="/r/pumps/comments/abc/pump_hums_at_night/">
  <div slot="text-body"><div id="t3_abc-post-rtjson-content"><p>The pump hums at night.</p>
  <p>It started in May.</p></div></div>
</shreddit-post>
<shreddit-comment thingid="t1_c1" author="dave" score="5" depth="0">
  <div id="t1_c1-comment-rtjson-content"><p>Oil the bearing.</p></div>
  <shreddit-comment thingid="t1_c2" author="carol" score="2" depth="1">
    <div id="t1_c2-comment-rtjson-content"><p>That worked for me.</p></div>
  </shreddit-comment>
</shreddit-comment>
<shreddit-comment thingid="t1_c3" author="erin" score="1" depth="0">
  <div id="t1_c3-comment-rtjson-content"><p>Replace it.</p></div>
</shreddit-comment>
</body></html>"""

_REDDIT_HEAD = ("r/pumps · u/alice · score 10 · 3 comments · 2026-11-24\nPump hums at night\nThe pump hums at night.\n"
                "It started in May.")


def test_a_reddit_post_page_leads_with_its_post_up_to_its_comments():
    post, comments, _ = reddit.reddit_thread(_REDDIT_POST)
    text = reddit._reddit_text(post, comments, archived=False)
    assert research_mod._lead_parts("comments", text) == [(0, len(_REDDIT_HEAD))]
    assert text.startswith(f"{_REDDIT_HEAD}\n\ncomments:\n- u/dave (5): Oil the bearing.")


def test_an_archived_reddit_post_leads_with_its_post_and_one_without_comments_with_none():
    # the arctic shift and pullpush archives' text (sites/reddit.reddit_arctic, reddit_pullpush)
    post = {"subreddit": "pumps", "author": "alice", "score": 10, "num_comments": 1, "date": "2026-11-24",
            "title": "Pump hums at night", "selftext": "The pump hums at night."}
    text = reddit._reddit_text(post, [(0, {"author": "dave", "score": 5, "body": "Oil the bearing."})])
    head = "r/pumps · u/alice · score 10 · 1 comments · 2026-11-24\nPump hums at night\nThe pump hums at night."
    assert research_mod._lead_parts("comments", text) == [(0, len(head))] and text.startswith(head + "\n\ncomments:\n")
    # without comments the post is the page
    for archived in (True, False):
        assert research_mod._lead_parts("comments", reddit._reddit_text(post, [], archived=archived)) == []


# -- hacker news -------------------------------------------------------------------------

def _item(children):
    return {"title": "Ask HN: pump hums at night", "points": 5, "author": "alice", "created_at": "2020-01-01",
            "text": "<p>The pump hums at night.<p>It started in May.", "children": children}


_HN_HEAD = "Ask HN: pump hums at night\n5 points · by alice · 2020-01-01\n\nThe pump hums at night.\nIt started in May."


@pytest.mark.parametrize("first", [
    {"author": "dave", "created_at": "2020-01-02", "text": "Oil the bearing.", "children": []},
    # a first comment with no text left: hn_text writes its replies, indented, after the comments line
    {"author": None, "created_at": "2020-01-02", "text": None,
     "children": [{"author": "carol", "created_at": "2020-01-03", "text": "Oil the bearing.", "children": []}]},
])
def test_a_hacker_news_item_leads_with_its_story_up_to_its_comments(first):
    text, _ = hn.hn_text(_item([first]))
    assert research_mod._lead_parts("comments", text) == [(0, len(_HN_HEAD))]
    assert text.startswith(f"{_HN_HEAD}\n\ncomments:\n")


def test_a_hacker_news_item_without_comments_has_no_lead():
    text, _ = hn.hn_text(_item([]))
    assert text.endswith("\n\nno comments") and research_mod._lead_parts("comments", text) == []


# -- stack exchange ----------------------------------------------------------------------

def test_a_stack_exchange_question_leads_with_its_first_passage_then_its_answers_best_first():
    question = {"items": [{"title": "Pump hums at night", "body": "<p>My pump hums at night. Why?</p>", "score": 5,
                           "tags": ["pumps"], "answer_count": 2, "owner": {"display_name": "alice"},
                           "creation_date": 1735689600}]}
    answers = {"items": [{"score": 9, "is_accepted": True, "body": "<p>Oil the bearing.</p>"},
                         {"score": 2, "body": "<p>Replace the pump.</p>"}], "quota_remaining": 280}
    http = Http(lambda url: JsonResp(answers if url.endswith("/answers") else question))
    page = asyncio.run(stack_exchange.stackexchange(SimpleNamespace(http=http), "https://superuser.com/questions/7/x",
                                                    "en"))
    text = page.text
    head = "question (score 5; tags: pumps)\n\nMy pump hums at night. Why?\n\n"
    best = "answer (score 9; accepted)\n\nOil the bearing.\n\n"
    assert text == f"{head}{best}answer (score 2)\n\nReplace the pump."
    assert research_mod._lead_parts("q&a", text) == [(0, len(head)), (len(head), len(head + best)),
                                                    (len(head + best), len(text))]
    # best-scored first: the order the api answers in when asked so
    assert http.sent[1][1]["params"]["sort"] == "votes" and http.sent[1][1]["params"]["order"] == "desc"


def test_a_stack_exchange_question_without_answers_has_no_lead():
    text = "question (score 5; tags: pumps)\n\nMy pump hums at night. Why?"
    assert research_mod._lead_parts("q&a", text) == []


# -- forums ------------------------------------------------------------------------------

@pytest.mark.parametrize("name, url", [
    ("xenforo", "https://forum.example.com/threads/filter-clogs-after-two-weeks.1/"),
    ("discourse", "https://discuss.example.com/t/filter-clogs-after-two-weeks/123"),
    ("ipb3", "https://board.example.com/topic/123-filter-clogs-after-two-weeks/"),
    ("invision", "https://community.example.com/topic/123-filter-clogs-after-two-weeks/"),
])
def test_a_forum_threads_first_page_leads_with_its_first_post(name, url):
    text = _forum_text(name, url)
    end = text.index("\n\n#2 · dave")
    assert research_mod._lead_parts("forum", text) == [(0, end)]
    assert text[:end].endswith("#1 · alice · 2025-04-04" + (" · 3 reactions (Like)" if name in ("xenforo", "invision")
                                                             else "") + "\nThe first post explains the problem in "
                               "detail: the filter clogs after two weeks, the pump hums at night, and the manual says "
                               "nothing about either of them. Has anyone seen this before?")


@pytest.mark.parametrize("query, first", [
    # phpbb numbers a later page's posts from the url's offset, and none without it
    ("?t=7&start=20", "#21 · alice · 2025-04-04"), ("?t=7", "alice · 2025-04-04")])
def test_a_forum_threads_later_page_has_no_opening_post(query, first):
    text = _forum_text("phpbb", f"https://forum.example.com/viewtopic.php{query}")
    assert text.startswith(f"Board index › Pumps and filters\n\npage 2 of 3\n\n{first}\n")
    assert research_mod._lead_parts("forum", text) == []


def test_the_stack_exchange_fixture_is_the_readers_layout():
    # tests/pages/stackexchange/question-69692842.txt: the reader's text of 2026-11-28, as research reads it
    text = (Path(__file__).parent / "pages" / "stackexchange" / "question-69692842.txt").read_text(encoding="utf-8")
    parts = research_mod._lead_parts("q&a", text)
    assert len(parts) == 21 and parts[1][0] == 1485 and text[1485:].startswith("answer (score 3060; accepted)\n\n")
    assert json.dumps(parts[:3]) == "[[0, 544], [1485, 3374], [3374, 5078]]"
