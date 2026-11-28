"""offline checks of tests/helpers.py: the shared doubles take what the code
passes them, and the timing check measures the call, not the machine.
run: uv run --frozen pytest -q tests/test_helpers.py"""

import time
from types import SimpleNamespace

from tests.helpers import Http, quick, run
from weltsuche.sites import common as sites_common


def test_quick_counts_the_calls_cpu_not_a_busy_machines_clock():
    # a call that waits uses no cpu, as a loaded machine makes a parser wait
    assert quick(time.sleep, 1.1) is None


def test_the_http_double_takes_a_cookie_checks_domain():
    # sites/common.py passes the domain as the third argument, amazon.py as domain=
    rt = SimpleNamespace(http=Http(None))
    assert run(sites_common._warm(rt, "https://www.example.com/", "sid", "example.com", "en")) is False
    assert run(Http(None).has_cookie("amazon", "session-id", domain="amazon.de")) is True
