"""offline tests of text.py: visible text, excerpts, tokens and cuts.
run: uv run --frozen pytest -q tests/test_text.py"""

import json
import time

import pytest
from selectolax.lexbor import LexborHTMLParser

from weltsuche.text import chars_for, cut, excerpt, outermost, script_chars, strip, tokens, visible_text


def test_nested_junk_is_stripped_once():
    started = time.monotonic()
    assert visible_text("<body><nav>a<nav>b</nav></nav><p>keep</p></body>") == "keep"
    assert time.monotonic() - started < 1


def test_outermost_over_deep_nesting():
    # 2,000 matches under 2,000 wrappers inside one outer match: a walk per
    # match up to the scope costs 2,000 x 2,000 steps
    depth = 2000
    html = ("<body><div class=m>" + "<span>" * depth + "<div class=m>x</div>" * 2000
            + "</span>" * depth + "</div></body>")
    tree = LexborHTMLParser(html)
    matches = tree.body.css("div.m")
    started = time.monotonic()
    outer = outermost(matches, tree.body)
    assert time.monotonic() - started < 1
    assert len(matches) == 2001
    assert len(outer) == 1
    assert outer[0].parent.tag == "body"


def test_strip_sibling_and_nested_matches():
    tree = LexborHTMLParser("<body><p>one</p><nav>n1<footer>f1</footer></nav><p>two</p>"
                            "<footer>f2</footer><div><nav>n2<nav>n3</nav></nav><p>three</p></div></body>")
    strip(tree.body, "nav, footer")
    assert tree.body.text(separator=" ", strip=True) == "one two three"


def test_script_chars_counts_runnable_code_only():
    html = '<script>abc</script><script type="application/ld+json">{}</script><script type="module">de</script>'
    assert script_chars(html) == 5


def test_tokens_and_chars_for():
    assert tokens("中文") == 2
    assert tokens("a" * 16) == 4
    assert chars_for("中" * 100, 10) == 10
    assert chars_for("word " * 100, 10) == 40


def test_cut():
    assert cut("a" * 10 + "\n\n" + "b" * 10, 0, 20) == 12
    assert cut("short", 0, 100) == 5
    assert cut("x" * 50, 0, 20) == 20
    # a token budget tighter than the limit: 10 han characters cost 10 tokens
    assert cut("中" * 30, 0, 100, budget=10) == 10


def test_outermost_leaves_out_a_scope_that_matches_itself():
    # lexbor's css matches the scope too; strip() would decompose it
    tree = LexborHTMLParser("<body><div class=x><p>keep</p><div class=x>inner</div></div></body>")
    scope = tree.css_first("div.x")
    assert [n.text() for n in outermost(scope.css("div.x"), scope)] == ["inner"]


def test_a_pages_own_stand_in_marks_are_kept():
    html = "<body><pre>x</pre><p>&#xE000;7&#xE001; y</p></body>"
    assert visible_text(html) == "\nx\n\n\ue0007\ue001 y"


# -- visible text ------------------------------------------------------------------------

@pytest.mark.parametrize("html, text", [
    ("<p>Serde is a framework for <em>ser</em>ializing and <em>de</em>serializing</p>",
     "Serde is a framework for serializing and deserializing"),
    ("<p>use <code>serde</code>::Serialize; see <a href='x'>the docs</a>.</p>", "use serde::Serialize; see the docs."),
    ("<p>H<sub>2</sub>O and E=mc<sup>2</sup>, ser<wbr>ializing</p>", "H2O and E=mc2, serializing"),
    ("<p><b>Python</b>-приложение и <b>爬虫</b>的进阶</p>", "Python-приложение и 爬虫的进阶"),
    # real words in touching elements stay apart; cjk runs on
    ("<div><a>Home</a><a>About</a><!-- --><a>Blog</a></div>", "Home About Blog"),
    ("<p><a>Home</a><!-- c --><a>About</a></p>", "Home About"),
    ("<p><span>中文</span><span>文本</span></p>", "中文文本"),
    ("<table><tr><td>a</td><td>b</td></tr></table><p><button>Yes</button><button>No</button></p>", "a b\nYes No"),
    ("<div>intro<div>block</div>tail</div>", "intro\nblock\ntail"),
])
def test_visible_text_inline_markup(html, text):
    assert visible_text(html) == text


def test_visible_text_noframes():
    state = json.dumps({"apiary": "x" * 500})
    assert visible_text(f"<html><body><noframes data-apiary='patch'>{state}</noframes><p>the article</p></body></html>") == "the article"
    # in a frameset document it is the only text there is
    assert visible_text("<html><frameset><frame src='a'><noframes><p>no <b>fr</b>ames text</p></noframes></frameset></html>") == "no frames text"


def test_visible_text_keeps_pre_layout():
    assert visible_text("<div>intro<pre>  code <b>x</b>\n  line2</pre>after <i>it</i></div>") == "intro\n  code x\n  line2\nafter it"


def test_visible_text_nested_inline_linear():
    # deeply nested inline elements with inline siblings at every level was O(n²)
    # before the _touching cache fix (measured: 20,000 nested spans took 31 s).
    # structure: span0 contains span1 … spanN, each span_i has an <em> sibling,
    # which is exactly the worst case for the quadratic pattern.
    n = 20_000
    html = ("<div>"
            + "".join(f"<span>w{i}" for i in range(n))
            + "x"
            + "".join("</span><em>s</em>" for _ in range(n))
            + "</div>")
    started = time.monotonic()
    result = visible_text(html)
    assert time.monotonic() - started < 2, "visible_text took too long: the quadratic walk may be back"
    assert "w0" in result  # top-level span text present


def test_visible_text_spaces_inline_neighbours_only_where_letters_or_digits_meet():
    # the cache of each element's text ends once kept its last and first
    # letter instead of its last and first character, so "foo.bar" across two
    # links read "foo .bar" and "x-y" read "x -y" (2026-11-28)
    assert visible_text("<p><a>Home</a><a>About</a></p>") == "Home About"
    assert visible_text("<p><a>foo</a><a>.bar</a></p>") == "foo.bar"
    assert visible_text("<p><em>x</em><em>-y</em></p>") == "x-y"
    assert visible_text("<p><a>x</a><a>(y)</a></p>") == "x(y)"
    assert visible_text("<p><b><i>a</i></b><b><i>b</i></b></p>") == "a b"
    assert visible_text("<p><a>日本</a><a>語</a></p>") == "日本語"


# -- excerpts ----------------------------------------------------------------------------

def test_excerpt_is_one_line_cut_at_a_space():
    assert excerpt("  a\n b  ") == "a b"
    assert excerpt("word " * 100, 20) == "word word word word …"
    assert excerpt("") == ""
