"""a late http 401 forgets only the login it was sent with, at every place
that sends the gh login: the github engine, fetch's github reads, find_projects'
core api calls and repo's facts. each request below was sent as fixture-a or
fixture-b while the process already holds fixture-b. no network.
run: uv run --frozen pytest -q tests/test_github_login.py"""

import time
from types import SimpleNamespace

import pytest

from tests.helpers import QueueHttp, config, json_resp, run
from weltsuche import net, projects
from weltsuche import repo as rp
from weltsuche.engines import github
from weltsuche.engines.common import NeedsLogin
from weltsuche.sites import codehosts

# (the login the request was sent with, what the process holds after its 401):
# a stale login's 401 leaves the newer one, the current login's 401 forgets it
CASES = [("fixture-a", {"value": "fixture-b"}), ("fixture-b", {})]


@pytest.fixture
def held(monkeypatch):
    token = {"value": "fixture-b", "at": time.monotonic()}
    monkeypatch.setattr(github, "_token", token)
    return token


def _kept(token):
    return {k: v for k, v in token.items() if k == "value"}


@pytest.mark.parametrize(("sent", "after"), CASES)
def test_the_github_engine_forgets_only_the_rejected_login(held, sent, after):
    http = QueueHttp(json_resp(401, '{"message": "Bad credentials"}'))
    http.config = config(GITHUB_AUTH="gh")
    with github.pinned(sent), pytest.raises(NeedsLogin):
        run(github.search(http, "tiling", "en", "us", 3))
    assert _kept(held) == after


@pytest.mark.parametrize(("sent", "after"), CASES)
def test_a_fetch_of_a_github_page_forgets_only_the_rejected_login(monkeypatch, held, sent, after):
    async def read(rt, api, *args, headers, **kw):
        assert headers["Authorization"] == f"Bearer {sent}"
        raise codehosts.ApiError("http 401", 401)

    monkeypatch.setattr(codehosts, "_json", read)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"))
    with github.pinned(sent), pytest.raises(codehosts.ApiError):
        run(codehosts.github_repo(rt, "https://github.com/demo/project", "en"))
    assert _kept(held) == after


@pytest.mark.parametrize(("sent", "after"), CASES)
def test_find_projects_forgets_only_the_rejected_login(monkeypatch, held, sent, after):
    async def answer(run_, url, **kw):
        return json_resp(401, '{"message": "Bad credentials"}')

    monkeypatch.setattr(projects, "_http", answer)
    found = projects._Run(SimpleNamespace(config=config(GITHUB_AUTH="gh")))
    found.login = sent
    with pytest.raises(net.Blocked):
        run(projects._api(found, "https://api.github.com/repos/demo/project", gh=True))
    assert _kept(held) == after


@pytest.mark.parametrize(("sent", "after"), CASES)
def test_repo_facts_forget_only_the_rejected_login(monkeypatch, held, sent, after):
    async def answer(rt_, method, url, headers=None, **kw):
        assert headers["Authorization"] == f"Bearer {sent}"
        return rp.transport._Resp(401, {}, b'{"message": "Bad credentials"}', url)

    monkeypatch.setattr(rp.transport, "_send", answer)
    rt = SimpleNamespace(config=config(GITHUB_AUTH="gh"))
    with pytest.raises(rp.models._Failed, match="http 401"):
        run(rp.facts._github_api(rt, rp.source.parse_source("demo/project"), sent))
    assert _kept(held) == after
