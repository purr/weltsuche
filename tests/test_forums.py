"""offline tests of forums.py against saved forum threads.
run: uv run --frozen pytest -q tests/test_forums.py"""

import time
from pathlib import Path

from selectolax.parser import HTMLParser

from weltsuche import forums

# synthetic pages built from each platform's markup, tracked (tests/fixtures/ holds
# real captures and is gitignored)
FIXTURES = Path(__file__).parent / "pages" / "forums"


FIRST = ("The first post explains the problem in detail: the filter clogs after two weeks, the pump hums at "
         "night, and the manual says nothing about either of them. Has anyone seen this before?")


# the first 160 characters, cut back to a word
EXCERPT = ("The first post explains the problem in detail: the filter clogs after two weeks, the pump hums at "
           "night, and the manual says nothing about either of them. Has …")


REPLY = "Same here, I rinse it every week now."


def _read(name, url):
    return forums.thread((FIXTURES / f"{name}.html").read_text(encoding="utf-8"), url)


def test_xenforo():
    text, meta, notes = _read("xenforo", "https://forum.example.com/threads/filter-clogs-after-two-weeks.1/")
    assert text == (f"Forums › Pumps and filters\n\npage 1 of 3\n\n"
                    f"#1 · alice · 2025-04-04 · 3 reactions (Like)\n{FIRST}\n\n"
                    f"#2 · dave · 2025-04-05\n> alice: (#1 above) {EXCERPT}\n{REPLY}")
    assert notes == ["read as a forum thread (xenforo): 2 posts, oldest first, each opened with its number, author, "
                     "date and reactions; page 1 of 3; the next page is "
                     "https://forum.example.com/threads/filter-clogs-after-two-weeks.1/page-2"]
    assert meta == {"title": "Filter clogs after two weeks", "author": "alice", "date": "2025-04-04",
                    "sitename": "Example Forum", "description": ""}


def test_discourse_links_quotes_of_this_topic_only():
    text, meta, notes = _read("discourse", "https://discuss.example.com/t/filter-clogs-after-two-weeks/123")
    assert text == (f"#1 · alice · 2025-04-04\n{FIRST}\n\n"
                    f"#2 · dave · 2025-04-05\n> alice: (#1 above) {EXCERPT}\n\n{REPLY}\n\n"
                    "> carol: Rinse the filter weekly.")
    assert notes == ["read as a forum thread (discourse): 2 posts, oldest first, each opened with its number, author "
                     "and date; the next page is https://discuss.example.com/t/filter-clogs-after-two-weeks/123?page=2"]
    assert (meta["author"], meta["date"], meta["sitename"]) == ("alice", "2025-04-04", "Example Discourse")


def test_ipb3_skips_ad_slots():
    text, meta, notes = _read("ipb3", "https://board.example.com/topic/123-filter-clogs-after-two-weeks/")
    assert text == (f"Example Board › Pumps and filters\n\npage 1 of 3\n\n"
                    f"#1 · alice · 2025-04-04\n{FIRST}\n\n"
                    f"#2 · dave · 2025-04-05\n> alice: (#1 above) {EXCERPT}\n\n{REPLY}")
    assert notes == ["read as a forum thread (invision power board 3): 2 posts, oldest first, each opened with its "
                     "number, author and date; page 1 of 3; the next page is "
                     "https://board.example.com/topic/123-filter-clogs-after-two-weeks/page-20"]
    assert meta["title"] == "Filter clogs after two weeks - Example Board"


def test_phpbb_numbers_from_start():
    text, meta, notes = _read("phpbb", "https://phpbb.example.com/viewtopic.php?t=7&start=20")
    assert text == (f"Board index › Pumps and filters\n\npage 2 of 3\n\n"
                    f"#21 · alice · 2025-04-04\n{FIRST}\n\n"
                    f"#22 · dave · 2025-04-05\n> alice: (#21 above) {EXCERPT}\n{REPLY}")
    assert notes == ["read as a forum thread (phpbb): 2 posts, oldest first, each opened with its number, author and "
                     "date; page 2 of 3; the next page is https://phpbb.example.com/viewtopic.php?t=7&start=40"]
    # a later page names no first post of the thread
    assert (meta["title"], meta["author"], meta["date"]) == ("Filter clogs after two weeks", "", "")


def test_phpbb_post_link_on_a_later_page_stays_unnumbered():
    text, _, notes = _read("phpbb", "https://phpbb.example.com/viewtopic.php?p=123")
    assert text == (f"Board index › Pumps and filters\n\npage 2 of 3\n\n"
                    f"alice · 2025-04-04\n{FIRST}\n\n"
                    f"dave · 2025-04-05\n> alice: {FIRST}\n{REPLY}")
    assert notes[0].startswith("read as a forum thread (phpbb): 2 posts, oldest first, each opened with its author "
                               "and date; page 2 of 3")


def test_invision_community():
    # the live markup writes data-pageController with a capital c
    text, meta, notes = _read("invision", "https://community.example.com/topic/123-filter-clogs-after-two-weeks/")
    assert text == (f"page 1 of 3\n\n"
                    f"#1 · alice · 2025-04-04 · 3 reactions (Like)\n{FIRST}\n\n"
                    f"#2 · dave · 2025-04-05\n> alice: (#1 above) {EXCERPT}\n\n{REPLY}")
    assert notes == ["read as a forum thread (invision community): 2 posts, oldest first, each opened with its "
                     "number, author, date and reactions; page 1 of 3; the next page is "
                     "https://community.example.com/topic/123-filter-clogs-after-two-weeks/page/2/"]
    assert meta["sitename"] == "Example Community"


def test_an_article_is_not_a_thread():
    html = ("<html><head><title>Pumps</title></head><body><article><h1>Pumps</h1>"
            "<p>A pump moves water.</p><blockquote>quoted</blockquote></article></body></html>")
    assert forums.thread(html, "https://example.com/pumps") is None


def test_a_page_without_signs_is_passed_at_once():
    html = "<html><body>" + "<div class='post'><p>word word word</p></div>" * 50_000 + "</body></html>"
    assert len(html) > 2_000_000
    started = time.monotonic()
    assert forums.thread(html, "https://example.com/big") is None
    assert time.monotonic() - started < 0.1


XF_URL = "https://forum.example.com/threads/filter-clogs-after-two-weeks.1/"


def _fixture(name):
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


def test_a_posts_own_quote_marks_are_kept():
    html = _fixture("xenforo").replace("Same here", "&#xE002;9&#xE003; Same here")
    text, _, _ = forums.thread(html, XF_URL)
    assert text.endswith(f"> alice: (#1 above) {EXCERPT}\n\ue0029\ue003 {REPLY}")


def test_reactions_count_skips_an_ellipsis():
    html = _fixture("xenforo").replace("</bdi>", "</bdi> and ... others", 1)
    text, _, _ = forums.thread(html, XF_URL)
    assert "#1 · alice · 2025-04-04 · 3 reactions (Like)\n" in text


def test_odd_digits_in_page_numbers_are_ignored():
    # "²" is a digit to str.isdigit and raised in int()
    text, _, _ = forums.thread(_fixture("phpbb"), "https://phpbb.example.com/viewtopic.php?t=7&start=%C2%B2")
    assert text.startswith(f"Board index › Pumps and filters\n\npage 2 of 3\n\nalice · 2025-04-04\n{FIRST}")
    text, _, _ = forums.thread(_fixture("discourse"), "https://discuss.example.com/t/x/123?page=%C2%B2")
    assert text.startswith("#1 · alice · 2025-04-04\n")
    html = _fixture("invision").replace('data-pages="3"', 'data-pages="²"')
    text, _, _ = forums.thread(html, "https://community.example.com/topic/123-filter-clogs-after-two-weeks/")
    assert text.startswith("#1 · alice · 2025-04-04 · 3 reactions (Like)\n")


def test_discourse_post_without_a_number_is_left_out():
    html = _fixture("discourse").replace('id="post_2"', 'id="post_"')
    text, _, notes = forums.thread(html, "https://discuss.example.com/t/filter-clogs-after-two-weeks/123")
    assert text == f"#1 · alice · 2025-04-04\n{FIRST}"
    assert notes[0].startswith("read as a forum thread (discourse): 1 post, oldest first")


def test_forum_reaction_counts_with_a_unit():
    assert forums._count("1.2K") == 1200 and forums._count("1,234") == 1234 and forums._count("3M") == 3_000_000
    post = HTMLParser('<article><div class="reactionsBar"><bdi>alice</bdi> and 1.2K others</div></article>').css_first("article")
    assert forums._xf_reactions(post) == "1201 reactions"
