import time

from selectolax.lexbor import LexborHTMLParser

from weltsuche.text import chars_for, cut, outermost, script_chars, strip, tokens, visible_text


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


def test_inline_edges():
    assert visible_text("<p><a>Home</a><!-- c --><a>About</a></p>") == "Home About"
    assert visible_text("<p><em>ser</em>ializing</p>") == "serializing"


def test_noframes_only_in_a_frameset():
    frames = "<html><frameset><frame src='a.html'><noframes><p>no frames here</p></noframes></frameset></html>"
    assert visible_text(frames) == "no frames here"
    assert visible_text("<body><p>page</p><noframes>{\"state\": 1}</noframes></body>") == "page"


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
