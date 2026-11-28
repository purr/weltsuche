"""the shapes of site_search: its reply, a search method and the outcome of one try."""

from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from ..models import FetchReply, NextCall

class SiteHit(BaseModel):
    """one result of a site's own search, in the site's order. `snippet`
    starts with what the site says about it (author, replies, price), then
    its text; `date` is yyyy-mm-dd where the site gives one."""
    title: str
    url: str
    snippet: str = ""
    date: str = ""


class SiteSearchReply(BaseModel):
    """`how` names the method that answered (a json api, a local index, an
    html results page, or the web engines with site:), `search_url` the
    results page to open; `total` what the site reports; `suggestions` the
    site's own spelling suggestions when it found little; `tried` every
    method that failed before, with its reason; `pages` the top results
    read when asked (read>0); `next` the calls worth making when it found
    nothing."""
    site: str
    query: str
    how: str = ""
    search_url: str = ""
    total: int | None = None
    results: list[SiteHit] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    tried: list[str] = Field(default_factory=list)
    error: str = ""
    cached: bool = False
    next: list[NextCall] = Field(default_factory=list)
    pages: list[FetchReply] = Field(default_factory=list)


# -- methods ----------------------------------------------------------------------------

@dataclass
class Method:
    """one way to search a site. `kind` picks the reader of the answer,
    `family` is the name `method=` forces it by, `url` a template (or, for a
    local index, the index), `human` the results page a person would open."""
    kind: str
    family: str
    label: str
    url: str = ""
    priority: int = 50
    encoding: str = ""
    human: str = ""
    extra: dict = field(default_factory=dict)

    def ident(self):
        return (self.kind, self.url, self.extra.get("app_id", ""), self.extra.get("index", ""))


# gitlab's project search for a guest: by stars (see detect)
GITLAB_SEARCH = "api/v4/projects?search={searchTerms}&per_page={count}&order_by=star_count&sort=desc&simple=true"

# the most results one request asks each api for (their documented limits)
_COUNT_CAP = {"mediawiki": 100, "wp_posts": 100, "wp_search": 100, "woo_store": 100, "lemmy": 50, "mastodon": 40,
              "gitea": 50, "gitlab": 100, "flarum": 50, "algolia": 100, "rss": 100, "json": 100, "html": 100}


@dataclass
class Outcome:
    """what one method did. `ok`: it answered (with hits, or a json api's
    or a local index's definite "nothing found"); else `reason` says why
    not. `walled` and `js`: an html page a real browser may still read;
    `pause`: the site asked for a pause (429) or rests, so no more tries go
    to it."""
    ok: bool = False
    hits: list = field(default_factory=list)
    reason: str = ""
    total: int | None = None
    notes: list = field(default_factory=list)
    suggestions: list = field(default_factory=list)
    search_url: str = ""
    walled: bool = False
    js: bool = False
    pause: bool = False
    dead: bool = False  # the host did not answer at all: no more tries go to it
    browser: bool = False  # read in the real browser: the next search goes there at once
    # the method is not there (404, another platform's answer, a page that
    # ignores the query): no retry will change that, unlike a wall or a 5xx
    definitive: bool = False


# statuses that mean "no such search here". 401: the search needs an
# account, which a guest never has (nodebb's api, 2026-11-24)
_NOT_THERE = {400, 401, 404, 405, 410, 501}
# what the browser module calls a page that sends a guest to sign in
SIGN_IN = "a sign-in page"


class _Drift(Exception):
    """an answer that is not what the method expects (another platform, a
    changed api): the method does not work here."""
