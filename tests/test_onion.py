"""tor and onion search offline: the bundle's download check and unpacking,
tor's command line, the abuse list and the csam filter on results, the
onion engines' parsers and how engines.run guards their queries. no network
and no tor: downloads, the child process and tor's session are stand-ins."""

import asyncio
import hashlib
import io
import json
import tarfile
import time
from types import SimpleNamespace

import pytest

from tests.helpers import config, run
from weltsuche import engines, net, onion, proc, settings, state, tor
from weltsuche.engines import ahmia, darksearch, notevil
from weltsuche.models import Hit

FLAGGED = "f" * 56 + ".onion"


CLEAN = "c" * 56 + ".onion"


def _bundle_archive():
    """a .tar.gz laid out as the expert bundle is: tor/tor.exe (tor/tor) and data/geoip."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in ((f"tor/{'tor.exe' if tor.os.name == 'nt' else 'tor'}", b"program"),
                           ("data/geoip", b"geo"), ("data/geoip6", b"geo6")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _bundle(tmp_path, monkeypatch, archive, pinned):
    monkeypatch.setattr(tor, "BUNDLES", {tor.platform_key(): ("test-x86_64", pinned)})
    bundle = tor.Bundle(config(), tmp_path / "tor", SimpleNamespace(headers=lambda lang: {}))

    async def download(name, path):
        path.write_bytes(archive)
        return "https://dist.torproject.org/torbrowser/x/" + name, len(archive)

    monkeypatch.setattr(bundle, "_download", download)
    return bundle


def test_a_bundle_that_does_not_match_its_pinned_sha256_is_never_unpacked(tmp_path, monkeypatch):
    archive = _bundle_archive()
    bundle = _bundle(tmp_path, monkeypatch, archive, "0" * 64)
    with pytest.raises(tor.Refusal) as e:
        run(bundle.ensure())
    assert str(e.value).startswith(f"refused: the tor bundle from https://dist.torproject.org/torbrowser/x/"
                                   f"tor-expert-bundle-test-x86_64-{tor.BUNDLE_VERSION}.tar.gz does not match its "
                                   f"pinned sha256 (got {hashlib.sha256(archive).hexdigest()}, want {'0' * 64})")
    assert sorted(p.name for p in (tmp_path / "tor").iterdir()) == []
    assert bundle.program() is None


def test_a_checked_bundle_is_unpacked_recorded_and_used_again(tmp_path, monkeypatch):
    archive = _bundle_archive()
    sha = hashlib.sha256(archive).hexdigest()
    bundle = _bundle(tmp_path, monkeypatch, archive, sha)
    exe, note = run(bundle.ensure())
    program = "tor.exe" if tor.os.name == "nt" else "tor"
    assert exe == tmp_path / "tor" / tor.BUNDLE_VERSION / "tor" / program
    assert exe.read_bytes() == b"program"
    assert note.startswith(f"first use: downloaded the tor expert bundle {tor.BUNDLE_VERSION} (0.0 mb, sha256 "
                           f"checked) from https://dist.torproject.org/torbrowser/x/")
    record = json.loads((tmp_path / "tor" / "bundle.json").read_text(encoding="utf-8"))
    assert {k: record[k] for k in ("version", "bundle", "file", "sha256", "bytes")} == {
        "version": 1, "bundle": tor.BUNDLE_VERSION, "file": f"tor-expert-bundle-test-x86_64-{tor.BUNDLE_VERSION}.tar.gz",
        "sha256": sha, "bytes": len(archive)}
    # the second use downloads nothing
    monkeypatch.setattr(bundle, "_download", None)
    assert run(bundle.ensure()) == (exe, "")


def test_every_bundle_platform_has_a_sha256_and_this_one_is_known():
    assert set(tor.BUNDLES) == {("windows", "x86_64"), ("linux", "x86_64"), ("linux", "aarch64"),
                                ("macos", "x86_64"), ("macos", "aarch64")}
    assert all(len(sha) == 64 and int(sha, 16) >= 0 for _, sha in tor.BUNDLES.values())
    assert tor.BUNDLES[("windows", "x86_64")] == (
        "windows-x86_64", "b70cabe2b93b5b1fd144466e42afaabe7a1a470228912657b3b5776e9cb7a9f1")
    assert tor.platform_key("win32", "AMD64") == ("windows", "x86_64")
    assert tor.platform_key("darwin", "arm64") == ("macos", "aarch64")
    assert tor.platform_key("linux", "x86_64") == ("linux", "x86_64")


def test_tor_setup_shapes():
    assert tor.setup_fault({}) == ""
    assert tor.setup_fault({"socks": "127.0.0.1:9150"}) == ""
    assert tor.setup_fault({"command": ["tor.exe", "--quiet"]}) == ""
    assert tor.setup_fault({"socks": "192.0.2.7:9050"}) == (
        "TOR's socks is '192.0.2.7:9050'; it takes a loopback address and port of a tor on this machine")
    assert tor.setup_fault({"command": []}) == "TOR's command is []; it takes a list of strings, the program first"
    assert tor.setup_fault({"path": "x"}).startswith("TOR is {'path': 'x'}; it takes {}")
    assert settings.config_faults(config(TOR={"socks": "192.0.2.7:9050"}))[-1:] == [
        "TOR's socks is '192.0.2.7:9050'; it takes a loopback address and port of a tor on this machine"]


def test_tor_takes_onion_services_only_and_dies_with_weltsuche(tmp_path, monkeypatch):
    started = []

    class Child:
        returncode = None
        stdout = None

    async def exec_(*argv, **kw):
        started.append((argv, kw))
        return Child()

    async def reader(self, child, ready):
        return None

    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setattr(tor.Tor, "_read_output", reader)
    monkeypatch.setattr(proc, "child_options", lambda: {"tied": True})
    t = tor.Tor(config(), tmp_path, SimpleNamespace(headers=lambda lang: {}))

    async def start():
        await t._start(["tor.exe"], bundled=False)
        session = t._session
        await session.close()
        return t._port, session

    port, session = run(start())
    argv, kw = started[0]
    assert argv[argv.index("--SocksPort") + 1] == f"127.0.0.1:{port} OnionTrafficOnly"
    assert argv[argv.index("--DataDirectory") + 1] == str(tmp_path / "tor" / "data")
    assert argv[argv.index("--ClientOnly") + 1] == "1"
    assert kw["tied"] is True
    # socks5h: the name goes to tor, never to this machine's resolver
    assert session.proxies == {"all": f"socks5h://127.0.0.1:{port}"}


def test_tor_is_not_started_when_it_could_outlive_weltsuche(tmp_path, monkeypatch):
    def no_tie():
        raise OSError("this process is in no job")

    async def exec_(*argv, **kw):
        raise AssertionError("tor was started without a tie to weltsuche")

    monkeypatch.setattr(proc, "child_options", no_tie)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    t = tor.Tor(config(), tmp_path, SimpleNamespace(headers=lambda lang: {}))
    with pytest.raises(tor.Refusal) as e:
        run(t._start(["tor.exe"], bundled=False))
    assert str(e.value) == "refused: tor is not started, it would outlive weltsuche: this process is in no job"


def _onion_with_list(tmp_path, hashes=(hashlib.md5(FLAGGED.encode()).hexdigest(),)):
    """an Onion whose abuse list is in hand: ABUSE_MIN_ENTRIES made-up hashes plus `hashes`."""
    filler = [hashlib.md5(f"filler{i}".encode()).hexdigest() for i in range(onion.ABUSE_MIN_ENTRIES)]
    state.write_json_atomic(tmp_path / onion.ABUSE_FILE, {"version": onion.ABUSE_VERSION, "fetched": time.time(),
                                                          "hashes": filler + list(hashes)})
    return onion.Onion(config(), tmp_path, SimpleNamespace(headers=lambda *a, **k: {}))


def test_the_screen_drops_flagged_and_csam_onion_hits_and_masks_flagged_addresses(tmp_path):
    site = _onion_with_list(tmp_path)
    hits = [Hit(title="flagged", url=f"http://{FLAGGED}/"),
            Hit(title="jailbait links", url=f"http://{CLEAN}/x"),
            Hit(title="a privacy guide", url=f"http://{CLEAN}/guide", snippet=f"mirror of {FLAGGED} here"),
            Hit(title="clear web", url="https://example.com/jailbait")]
    kept, note = run(site.screen(hits, onion_engine=True))
    assert [(h.title, h.snippet) for h in kept] == [
        ("a privacy guide", f"mirror of {onion.FLAGGED_MARK}.onion here")]
    # an onion engine's hit is judged whatever its url: a clear-web url from
    # ahmia's redirect_url once skipped the screen (review 2026-11-25)
    assert note == ("3 onion results left out: on ahmia's abuse list or matching the filter for child sexual abuse "
                    "material; 1 onion addresses on ahmia's abuse list replaced by "
                    "[onion address on ahmia's abuse list, left out]")


def test_an_onion_engine_refuses_its_hits_without_a_usable_list(tmp_path, monkeypatch):
    site = onion.Onion(config(), tmp_path, SimpleNamespace(headers=lambda *a, **k: {}))

    async def refresh(via_tor):
        site.abuse._fail("tor is starting", via_tor)

    monkeypatch.setattr(site.abuse, "_refresh", refresh)
    with pytest.raises(tor.Refusal) as e:
        run(site.screen([Hit(title="x", url=f"http://{CLEAN}/")], onion_engine=True))
    assert str(e.value).startswith("network error: no usable abuse list (ahmia's list of onion addresses that carry "
                                   "child sexual abuse material): fetching the list through tor from ahmia's onion "
                                   "address failed: tor is starting;")


def test_flagged_and_gateway_addresses_are_refused_before_tor(tmp_path, monkeypatch):
    site = _onion_with_list(tmp_path)

    def no_tor(*a, **k):
        raise AssertionError("tor was asked")

    monkeypatch.setattr(site.tor, "use", no_tor)
    with pytest.raises(tor.Refusal) as e:
        run(site.check(f"http://{FLAGGED}/"))
    assert str(e.value) == ("refused: the address is on ahmia's list of onion addresses that carry child sexual abuse "
                            "material; never read, do not try to reach it another way")
    with pytest.raises(tor.Refusal) as e:
        run(site.check(f"https://{CLEAN}.ly/"))
    assert str(e.value).startswith("refused: the host holds an onion address but is no onion host")
    with pytest.raises(tor.Refusal) as e:
        run(site.check(f"http://{CLEAN}/jailbait"))
    assert str(e.value) == onion.ADDRESS_REFUSED


def test_an_onion_redirect_off_onion_is_not_followed(tmp_path):
    site = _onion_with_list(tmp_path)
    asked = []

    class Session:
        async def get(self, url, **kw):
            asked.append(url)
            return SimpleNamespace(status_code=302, headers={"location": "https://example.com/"})

    with pytest.raises(tor.Refusal) as e:
        run(site._hops(Session(), f"http://{CLEAN}/", {}, False))
    assert str(e.value) == ("refused: an onion page redirected off .onion, to example.com: an onion page is followed "
                            "to onion pages only; read the clear-web address on its own")
    assert asked == [f"http://{CLEAN}/"]


def test_an_onion_engine_never_sends_a_query_the_filter_refuses():
    async def search(*a, **k):
        raise AssertionError("the query went out")

    breakers = SimpleNamespace(status=None)
    hits, status = run(engines.run("ahmia", SimpleNamespace(), breakers, None, config(), "jailbait", "en", "us", 10))
    assert hits == [] and status.ok is False
    assert status.note == ("refused: the query matches weltsuche's filter for child sexual abuse material; nothing was "
                           "searched on onion services")
    assert onion.query_refused("privacy guide") == ""


def test_onion_engines_are_a_set_and_not_in_the_defaults():
    cfg = config()
    assert cfg.ENGINE_SETS["onion"] == {"*": ["ahmia", "darksearch", "notevil"]}
    assert all(engines.is_onion(n) for n in cfg.ENGINE_SETS["onion"]["*"])
    assert not any(engines.is_onion(n) for names in cfg.ENGINES_BY_LANG.values() for n in names)
    assert not engines.is_onion("duckduckgo")


def test_ahmia_parses_results_and_its_token():
    html = ('<ol><li class="result"><h4><a href="/search/redirect?search_term=x&redirect_url=http://'
            + CLEAN + '/guide?a=1&b=2">Privacy guide</a></h4><p>how to stay private</p></li></ol>')
    assert ahmia.parse(html) == [{"title": "Privacy guide", "url": f"http://{CLEAN}/guide?a=1&b=2",
                                  "snippet": "how to stay private"}]
    assert ahmia.parse('<div id="noResults">none</div>') == []
    token = ahmia._TOKEN.search('<input type="hidden" name="6e5f9d" value="2ffa44">')
    assert token.groups() == ("6e5f9d", "2ffa44")


def test_darksearch_and_notevil_parse_their_results():
    assert darksearch.parse(f'<div class="single-res"><span class="title">Guide</span><span class="onion">{CLEAN}'
                            f'</span><p class="desc">privacy</p></div>') == [
        {"title": "Guide", "url": f"http://{CLEAN}/", "snippet": "privacy"}]
    assert notevil.parse(f'<div class="custom-result-item"><div class="custom-result-title">Guide</div>'
                         f'<div class="custom-result-url">{CLEAN}/a</div>'
                         f'<div class="custom-result-description">privacy</div></div>') == [
        {"title": "Guide", "url": f"http://{CLEAN}/a", "snippet": "privacy"}]


def test_a_reply_slice_of_an_onion_page_is_judged_on_its_own():
    from weltsuche.models import FetchReply
    reply = FetchReply(url=f"http://{CLEAN}/", text="free jailbait pics", chars_total=18, offset=0,
                       chars_returned=18, truncated=False)
    judged = onion.judged_reply(reply)
    assert (judged.text, judged.error) == ("", onion.PAGE_REFUSED)
    fine = reply.model_copy(update={"text": "a privacy guide"})
    assert onion.judged_reply(fine) is fine


def test_media_from_an_onion_server_is_refused_whatever_its_type():
    assert onion.shows_media(b"<html>\x00\x89PNG") is True
    assert onion.shows_media(b"%PDF-1.7\x00binary") is False
    assert onion._binary(b"\x89PNG\r\n\x1a\n\x00\x00") is True
    assert onion._binary(b"<html>hello</html>") is False


def test_net_still_refuses_onion_addresses_on_the_clear_web_path():
    with pytest.raises(net.UnsafeUrl):
        run(net.vet_url(f"http://{CLEAN}/"))


def test_a_failed_onion_engine_gets_no_site_hint():
    from weltsuche import search
    from weltsuche.models import EngineStatus
    failed = [EngineStatus(engine="notevil", ok=False, count=0, note="network error, resting 120s")]
    assert search._site_hint(config(), "en", "us", failed) == ""


# -- an onion engine's hits are screened whatever their url ------------------------------

def test_an_onion_engines_clear_web_hit_is_screened(tmp_path):
    filler = [hashlib.md5(f"filler{i}".encode()).hexdigest() for i in range(onion.ABUSE_MIN_ENTRIES)]
    state.write_json_atomic(tmp_path / onion.ABUSE_FILE, {"version": onion.ABUSE_VERSION, "fetched": time.time(),
                                                          "hashes": filler})
    site = onion.Onion(config(), tmp_path, SimpleNamespace(headers=lambda *a, **k: {}))
    hits = [Hit(title="jailbait links", url="https://ahmia.example/search/redirect?id=1"),
            Hit(title="a privacy guide", url="https://ahmia.example/search/redirect?id=2")]
    kept, note = asyncio.run(site.screen(hits, onion_engine=True))
    assert [h.title for h in kept] == ["a privacy guide"]
    assert note == "1 onion results left out: on ahmia's abuse list or matching the filter for child sexual abuse material"
