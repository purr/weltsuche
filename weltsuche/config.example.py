"""configuration for weltsuche: every key, its default, and what it does.

on first start weltsuche copies this file to config.py in its data
directory, with every setting commented out: ${CLAUDE_PLUGIN_DATA} when
installed as a claude code plugin (`python -m weltsuche status` prints
where), data/ when run from a checkout. edit that config.py, not this file:
remove the "# " in front of a setting to change it. a setting left commented
keeps the default below, so an update that adds or changes a default needs
no edit, and a key this file does not know is reported by
`python -m weltsuche check`.

there are no secrets and no environment variables; the defaults run as they
are.
"""

# ===========================================================================
# engines
# ===========================================================================

# which engines answer a search when the caller gives a language but no engine
# list. keys are iso 639-1 codes, "*" is the fallback for every other
# language. available engines:
#   startpage   google index. pays startpage's anubis proof-of-work toll when
#               asked (the cookie lives minutes); honours language and region
#   google      google directly, as an old opera mini phone sees it (the one
#               client google still serves without javascript). NOT a
#               default: google throttles it per ip (http 403 for minutes
#               after a few searches); in the "deep" set
#   duckduckgo  bing index, html.duckduckgo.com, honours a region code
#   brave       own index, honours a country
#   yahoo       bing index ranked yahoo's way, regional sites per country;
#               answers only a safari fingerprint
#   marginalia  own index of the small, text-heavy web (blogs, personal
#               sites, forums, old pages): obscure topics. NOT a default: it
#               rests often while bots crowd it; in the "deep" set
#   baidu       china
#   so360       360 search (so.com), china's second index
#   yandex      russia; captchas sometimes, the breaker handles it
#   naver       korea's own search engine (web results)
#   naver_blog  naver's blog results: korean reviews and experience reports
#   daum        korea's second engine: tistory blogs, cafes, dcinside threads
#   seznam      czech index: czech and slovak pages
#   wikipedia   the language edition's search api, structured and reliable;
#               as a default only for queries of up to 4 words, since it
#               finds only articles holding every word (name it to ask it
#               anyway)
#   bing       bing index directly. NOT a default: serves decoy results to
#               clients it distrusts; the decoy check drops them
# checked and left out (2026-11-24): mojeek, ecosia, qwant, presearch
# (javascript challenges or captchas for every plain client), sogou (captcha),
# mullvad leta (gone), metager (key needed), yep (api moved), coc coc (only
# obfuscated redirect links). public searxng instances are asked only as the
# last step of SEARCH_ESCALATION below: most limiters refuse this client,
# and format=json is off on nearly all
# code and developer engines (json apis, none is a default; reach them by
# name or through ENGINE_SETS below):
#   github       repositories; takes github qualifiers (topic:, language:,
#                stars:>100, pushed:>2026-01-01)
#   github_code  code on github (needs the github login, see GITHUB_AUTH)
#   grepapp      exact code search over a million github repositories
#   codeberg     codeberg.org repositories
#   gitlab       gitlab.com projects
#   npm          npm packages (javascript, typescript)
#   crates       rust crates on crates.io
#   hackernews   hacker news stories, through algolia
#   stackexchange stack overflow questions; ru, ja, pt and es search their
#                own stack overflow edition
#   qiita, zenn  japanese developer articles
#   juejin, csdn chinese developer articles
#   v2ex         chinese developer forum, through sov2ex
#   habr         russian developer articles
#   velog        korean developer blogs
#   pubmed       biomedical and life-science papers (english titles)
#   arxiv        preprints: physics, mathematics, computer science
#   openalex     250 million scholarly works of every field and language,
#                citation counts, open-access links; without a key about
#                100 searches a day per ip address
#   crossref     every doi a publisher registered: articles, chapters,
#                reports; text match only
#   semanticscholar  ai2's paper index; the keyless api shares one rate pool
#                and often answers 429, so it is in no set: ask by name
#   europepmc    europe pmc: pubmed, pmc full texts, preprints, guidelines
# medical engines (the medical set; none a default):
#   clinicaltrials  clinicaltrials.gov studies: phase, status, results posted
#   openfda      us drug labels (the spl dailymed shows): boxed warning,
#                indication; 1,000 keyless requests a day per address
#   ema          eu medicines with their epar: status, substance, pathways
#                (ema's daily json report, downloaded twice a day)
#   uniprot      proteins: function, organism, genes
#   ncbi_gene    gene records: symbol, location, aliases, summary
#   chembl       molecules and targets, with the best measured ic50/ki
#   pubchem      compounds by name: formula, weight, inchikey, smiles
# legal engines (the legal set; none a default):
#   courtlistener  us court opinions, federal and state
#   eurlex       eu law and the eu courts' case law, in the 24 eu languages
#   bailii       uk, irish and echr case law
#   rechtsinformationen  german federal court decisions (the neuris api)
# news, video, image and book engines (the news, video, images and books
# sets; none a default):
#   google_news  google news of the language and country; links are google
#                redirects (fetch reads one as the publisher's page), the
#                snippet names the publisher
#   bing_news    bing news, with the publishers' own links
#   youtube      youtube videos: channel, duration, views, upload age
#   bilibili     chinese videos on bilibili
#   bing_images  images: the page, the image's address and its size
#   openlibrary  books: authors, first year, editions, archive.org scans
# shop and stay engines (none a default; they take `params`: prices, sort,
# condition, sold, place, dates, guests; the search tool lists them):
#   amazon       the store of the region (de: amazon.de, gb: amazon.co.uk)
#   ebay         the site of the region; `sold` for what things sold for
#   kleinanzeigen  germany's classifieds; `location` and `radius_km`
#   geizhals     price comparison, germany and austria (at: geizhals.at):
#                lowest price, offers, rating
#   idealo       price comparison of the region (de, at, fr, it, es, gb)
#   airbnb       stays; the query is the place
# plus the site engines of SITE_ENGINES.
ENGINES_BY_LANG = {
    "*": ["startpage", "duckduckgo", "brave", "yahoo", "wikipedia"],
    "zh": ["baidu", "so360", "startpage", "duckduckgo", "wikipedia"],
    "ru": ["yandex", "startpage", "duckduckgo", "yahoo", "wikipedia"],
    "ko": ["naver", "naver_blog", "daum", "startpage", "wikipedia"],
    "cs": ["seznam", "startpage", "duckduckgo", "yahoo", "wikipedia"],
    "sk": ["seznam", "startpage", "duckduckgo", "yahoo", "wikipedia"],
}

# default region (iso 3166-1 alpha-2, lowercase) per language, for engines that
# take one. a caller can always pass `region` explicitly. a language not
# listed is searched without a region (every country).
REGION_BY_LANG = {
    "en": "us", "de": "de", "zh": "cn", "ru": "ru", "he": "il", "ja": "jp",
    "ko": "kr", "fr": "fr", "es": "es", "it": "it", "pt": "br", "ar": "sa",
    "tr": "tr", "pl": "pl", "nl": "nl", "uk": "ua", "cs": "cz", "sv": "se",
    "vi": "vn", "th": "th", "id": "id", "hi": "in", "fa": "ir", "el": "gr",
    "hu": "hu", "ro": "ro", "fi": "fi", "da": "dk", "nb": "no", "bg": "bg",
    "et": "ee", "ms": "my", "sk": "sk", "hr": "hr", "sr": "rs", "sl": "si",
    "lt": "lt", "lv": "lv", "bn": "bd", "ur": "pk",
}

# the language of a search whose caller gives none and whose script does not
# tell: a lowercase iso 639 code of 2 or 3 letters ("en", "de"); anything
# else stops the start with a config error.
DEFAULT_LANG = "en"

# engine sets: a name the caller can pass in `engines` instead of engine
# names, expanded by the search language ("*" is the fallback). engines:
# ["code"] with lang="zh" asks github and gitee. code, package and paper
# indexes match keywords, not sentences: 2 to 4 words work best.
ENGINE_SETS = {
    # repositories and projects
    "code": {"*": ["github", "codeberg", "gitlab"], "zh": ["github", "gitee"]},
    # exact code: identifiers, calls, error messages
    "codesearch": {"*": ["github_code", "grepapp"]},
    # what developers write and discuss, in their own language
    "dev": {
        "*": ["hackernews", "stackexchange"],
        "zh": ["juejin", "csdn", "v2ex"],
        "ja": ["qiita", "zenn", "stackexchange"],
        "ko": ["velog"],
        "ru": ["habr", "stackexchange"],
        "pt": ["stackexchange"],
        "es": ["stackexchange"],
    },
    # libraries in the package registries
    "packages": {"*": ["npm", "crates"]},
    # papers: medicine and biology, physics, mathematics, computer science,
    # and every other field through openalex and crossref
    "science": {"*": ["pubmed", "arxiv", "openalex", "crossref"]},
    # medicine: papers, trials, drug labels (us, eu), genes, proteins and
    # compounds. keywords: a drug, a gene, a condition ("erdafitinib FGFR3")
    "medical": {"*": ["pubmed", "europepmc", "clinicaltrials", "openfda", "ema", "uniprot", "ncbi_gene", "chembl",
                      "pubchem"]},
    # case law and legislation: us opinions, eu law and its courts, uk and
    # irish judgments, german federal courts
    "legal": {"*": ["courtlistener", "eurlex", "bailii", "rechtsinformationen"],
              "de": ["rechtsinformationen", "eurlex"]},
    # every web engine that serves the language, for questions where the
    # defaults found too little: obscure, poorly indexed or niche topics.
    # slower, and the ones that rest often (marginalia, bing) are in it
    "deep": {
        "*": ["startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "marginalia", "wikipedia"],
        "zh": ["baidu", "so360", "startpage", "google", "duckduckgo", "yahoo", "bing", "wikipedia"],
        "ru": ["yandex", "startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"],
        "ko": ["naver", "naver_blog", "daum", "startpage", "google", "duckduckgo", "yahoo", "wikipedia"],
        "cs": ["seznam", "startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"],
        "sk": ["seznam", "startpage", "google", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"],
    },
    # what people say: reddit threads and hacker news discussions
    "forums": {"*": ["reddit", "hackernews"]},
    # onion services, through tor (TOR below): ahmia's index and two onion
    # search engines. their results pass ahmia's abuse list and a filter for
    # child sexual abuse material; nothing else is filtered
    "onion": {"*": ["ahmia", "darksearch", "notevil"]},
    # news of the language and country; `time` works on both, year on google
    # news only
    "news": {"*": ["google_news", "bing_news"]},
    # videos; bilibili for chinese
    "video": {"*": ["youtube"], "zh": ["youtube", "bilibili"]},
    "images": {"*": ["bing_images"]},
    "books": {"*": ["openlibrary"]},
    # products and second-hand offers; the region picks the store
    "shopping": {"*": ["amazon", "ebay"], "de": ["amazon", "ebay", "kleinanzeigen", "geizhals", "idealo"],
                 "fr": ["amazon", "ebay", "idealo"], "it": ["amazon", "ebay", "idealo"], "es": ["amazon", "ebay", "idealo"]},
}

# site engines: one site, or a group of sites, searched through a web
# engine's index with site: restrictions, for sites whose own search is
# closed to plain clients. name -> (carrying engine, [domains]). a group is
# one request (site:a OR site:b query); keep it to about eight domains,
# google reads only 32 words of a query. the carrier's spacing, rest and
# filters apply; when it rests or fails, or answers with no hit on the
# sites (it ignored site:), the other web engines carry the query. every
# site engine costs a carrier request: bursts of site: queries get
# startpage and duckduckgo to answer with captchas, and baidu captchas
# site: queries outright, so group sites rather than add engines.
SITE_ENGINES = {
    "gitee": ("startpage", ["gitee.com"]),      # china's largest code host
    "gitcode": ("startpage", ["gitcode.com"]),  # csdn's code host, many mirrors
    # reddit's own search is behind a javascript bot check, and every redlib
    # instance now sits behind anubis or gandalf (2026-11-24); duckduckgo's
    # index of reddit carries the search, fetch reads the threads
    "reddit": ("duckduckgo", ["reddit.com"]),
}

# minimum seconds between two site: queries on one carrier (a site engine's,
# its fallback's, or a search with `sites`), before its own ENGINE_GAP_S
# spacing. a burst of eight site: queries at ENGINE_GAP_S got startpage to
# answer with its captcha and duckduckgo with its anomaly page (2026-09-29);
# 15 s is four a minute.
SITE_GAP_S = 15.0

# safe search on the engines that have it (brave, bing, bing_images, yahoo,
# startpage, yandex) and on the searxng step of SEARCH_ESCALATION: "off",
# "moderate" or "strict". "off" asks them for unfiltered results and has
# redlib show nsfw posts, "strict" asks for the strict filter. "moderate" is
# each engine's own default; searxng instances are asked for their moderate
# filter.
SAFE_SEARCH = "moderate"

# the github login the github engines use. "gh" borrows the github cli's
# login (`gh auth token`, read once per process, kept in memory, sent to
# api.github.com only): 30 searches a minute and code search. "none" stays
# anonymous: 10 a minute, no code search.
GITHUB_AUTH = "gh"

# results returned per search after merging engines, and how many each engine
# is asked for.
MAX_RESULTS = 10
PER_ENGINE_RESULTS = 10

# the longest one engine may take for one search, its queue behind other
# searches included, seconds. past it the engine answers "timed out" and the
# others carry the query: a search never hangs on its slowest engine.
SEARCH_ENGINE_DEADLINE_S = 60

# the same for an onion engine (the "onion" set), which answers through tor:
# its requests cross two circuits, and on first use tor itself downloads
# (about 24 mb) and bootstraps (about 20 s)
ONION_SEARCH_DEADLINE_S = 120

# what a web search of the search, search_many and research tools does when
# every web engine it asked failed (rested, refused, timed out), in this order
# until one step finds something, each step stopped at the end of
# SEARCH_ENGINE_DEADLINE_S; each step is listed in the reply's engines and
# summary. the searches other tools plan (dork_search, find_files) and a
# search of an onion engine go on to none of them. each step once; remove a
# step to leave it out, [] for none:
#   "deep"     the engines of the "deep" set that were not asked yet
#   "browser"  the results page of one web engine in the real browser (the
#              first of the language's defaults, then of its deep set, whose
#              own run did not try the browser already and whose page neither
#              rests nor is rendered for another search at the time)
#   "searxng"  public searxng instances from searx.space's list (cached a
#              day); an instance that refuses or rate-limits rests like a
#              public frontend, one the search ran out of time for does not
SEARCH_ESCALATION = ["deep", "browser", "searxng"]
# the same steps when the engines of the global index a search asked (the
# deep set's engines for every language, "*", wikipedia aside) all failed
# while other web engines answered, or found nothing while other web
# engines found something (baidu and so360 for zh, or wikipedia): "deep" and
# "browser" then ask the global index only, and what they find is merged
# with the hits the search had. it adds requests to google and the other
# engines of the global index on searches that have results already.
# False: only a search on which every web engine failed goes on
SEARCH_ESCALATION_GLOBAL_INDEX = True
# the most searxng instances one search asks, one after the other
SEARXNG_MAX_INSTANCES = 3


# ===========================================================================
# politeness / anti-block
# ===========================================================================

# minimum seconds between two requests to the same engine, and between two
# page fetches from the same host, shared across every running weltsuche
# process through data/state.json. fetches from different hosts do not wait
# for each other.
ENGINE_GAP_S = 5.0
# engines that need a wider gap between two of their searches, seconds, on
# top of ENGINE_GAP_S and the jitter (only wider: a smaller value changes
# nothing). brave answered http 429 after four to eight searches in a row at
# ENGINE_GAP_S (2026-10-12), 5 times in 70 answers (2026-10-30), and after
# two or three searches 45 to 90 s apart, each opening six redirects
# (2026-11-24): 15 s is a floor, not a fix. google news answered two of
# four feed requests 7 s apart with its 429 "sorry" page (2026-11-26).
ENGINE_GAPS = {"brave": 15.0, "google_news": 15.0}
# api engines with a published limit space themselves by it instead, without
# jitter: github 2 s signed in (30 searches a minute), 6 s anonymous and for
# code search (10 a minute). see weltsuche/engines/github.py.

# random extra wait before every request, seconds (min, max). a person does not
# fire requests at exact intervals.
JITTER_S = (0.4, 1.6)

# how long an engine stays off after a 429 / rate-limit signal, and after a
# captcha or challenge page that every browser profile ran into
# (IMPERSONATE_FALLBACKS); the other engines carry the query meanwhile.
BREAKER_RATE_LIMIT_S = 600
BREAKER_BLOCK_S = 3600
# how long an engine stays off after a network error (timeout, dns, reset):
# long enough that a dead engine does not add TIMEOUT_S to every search,
# short enough that a passing fault is soon forgotten
BREAKER_NETWORK_S = 120

# search results and fetched pages are cached this long, seconds. readers
# with a ttl of their own (geocodes, a site's search method) keep theirs.
CACHE_TTL_S = 86400
# the most the cache may hold on disk, megabytes; past it the oldest entries
# go first, checked at start and while running. every weltsuche process
# sharing the data directory keeps to it. nothing is deleted by age alone.
CACHE_MAX_MB = 200

# per-request timeout, seconds. a download is cut only when its server sends
# nothing for this long: while data keeps coming it goes on.
TIMEOUT_S = 25

# the most memory one weltsuche process may commit, mb, held by the kernel
# (a job object on windows, RLIMIT_DATA on linux, none on macos). c code that
# runs away then fails the one call with a MemoryError instead of taking the
# machine's memory.
MEMORY_CAP_MB = 4096

# curl_cffi browser profile. "chrome" is the newest chrome the library knows.
# other values: "chrome124", "safari", "firefox", "edge".
IMPERSONATE = "chrome"

# when a site or engine answers IMPERSONATE with a challenge page, captcha or
# 403, the same request goes out again at once under each of these profiles
# (each with its own cookie jar) before anything counts as blocked. a site
# that walls one fingerprint off often lets another through.
IMPERSONATE_FALLBACKS = ["safari", "firefox", "chrome_android", "safari_ios", "edge"]

# -- tolls and warm-up (net.py, tolls.py) --
# an interstitial a browser gets past on its own (anubis, akamai's
# bm-verify, amazon's "continue shopping" button, a javascript cookie, a meta
# refresh or javascript redirect) is answered on every engine and api
# request, and the request goes out again. a session that still runs into a
# wall (a challenge page, a captcha, a 403) first opens the site's front
# page, as a person who lands on a wall does, keeps the cookies it is given
# there, and asks once more, before the next profile is tried. one session
# warms up on one host at most this often, seconds (remembered per process).
WARM_UP_EVERY_S = 1800

# the longest a meta refresh's own delay is waited out before its target is
# loaded, seconds. a browser waits what the page names, and some walls check
# that it did (anubis's challenge for clients without javascript wants 0.8 s
# per point of difficulty); a page that names longer is followed after this.
TOLL_WAIT_MAX_S = 10


# ===========================================================================
# fetch
# ===========================================================================

# default number of characters of extracted text a fetch returns; the caller
# pages with `offset`. it counts latin-script characters: a page in a dense
# script (chinese, japanese, korean) gets as many characters as cost the
# same tokens, about a quarter.
FETCH_MAX_CHARS = 12000

# the download stops at this many bytes. an html page is read up to the cut;
# a pdf past it is refused, since a cut pdf cannot be parsed. datasheets and
# papers run to 20 or 30 mb.
FETCH_MAX_BYTES = 32_000_000

# the largest pdf fetch downloads, bytes. a pdf is kept on disk and read page
# by page, so its size costs disk and time, not memory; one past this is
# refused, since a cut pdf cannot be parsed. scanned books run to hundreds of
# mb.
PDF_MAX_BYTES = 2_000_000_000

# the most page reads one weltsuche process runs at once; more wait their
# turn, and past four times this many waiting a new read is refused for a
# while. a client gone wrong cannot open hundreds of loads.
PAGES_IN_FLIGHT = 8

# a page that cannot be read directly (bot wall, 403, 401, 451, 999,
# javascript-only page or a few lines of one, dead site, a link sent to a
# front page, every site route failed) is not given up: these rescues run in
# order, each failure listed in `tried`. a server failure (a 5xx without a
# wall) and a dead host go to the archives first.
#   "warmup"    the site's front page first (its cookies kept, its tolls
#               answered), then the page again: a site that refuses a deep
#               link to a client it has never seen lets in one that came from
#               its front page. only for a refusal (a wall, 401, 403, 451),
#               never for the front page itself
#   "profiles"  the page again under IMPERSONATE_FALLBACKS, for a refusal
#   "wayback"   the newest web.archive.org copy the site served with http
#               200 (an older one when that copy is the site's own wall),
#               original markup
#   "jina"      r.jina.ai, a public reader that renders javascript and returns
#               text; it sees the url you read (nothing else). remove it to
#               keep every read between you and the site or the archive.
#   "browser"   a real headless browser (camoufox, a hardened firefox): runs
#               the page's javascript with a human fingerprint, from this
#               machine. slowest (first start about 10 s), most thorough.
#   "archive_today"  archive.today's newest snapshot (often captcha-walled
#               itself), through the first of its names (archive.ph, .li,
#               .md, ...) that resolves here
FETCH_RESCUE = ["warmup", "profiles", "jina", "browser", "wayback", "archive_today"]

# seconds a page gets in the browser after it loaded, for its scripts
BROWSER_WAIT_S = 4

# -- browser: challenges and warm-up (browser.py) --
# seconds the browser waits on a page that still looks like a javascript
# challenge (cloudflare's "just a moment", akamai's bm-verify, zhihu's 403
# that sets __zse_ck and reloads, anubis) for its script to solve it and
# load the page. a wall still standing then is warmed up for: the site's
# front page in the same browser context, then the page again. a captcha
# meant for a person is not waited on.
BROWSER_CHALLENGE_S = 20

# hard upper bound for one fetch, every route and rescue included, seconds.
# a fetch past it answers with what was tried and why it stopped, instead of
# hanging the tool call.
FETCH_DEADLINE_S = 120

# hard upper bound for one fetch_many or research call, seconds: pages still
# loading then come back as "not finished", with every finished page
FETCH_MANY_DEADLINE_S = 240

# hard upper bound for one crawl call, seconds: about 18 pages of one site
# fit in it. pages not read by then are named in the reply, and a second
# crawl goes further from the cache.
CRAWL_DEADLINE_S = 115

# hard upper bound for one find_files call, seconds, its reads (read>0)
# included. it ran 200 s of discovery and then up to fetch_many's 240 s of
# reads before it had one (2026-11-24).
FILES_DEADLINE_S = 115

# hard upper bound for one places, place_details, route or distance_matrix
# call, seconds. each request takes what is left of it; a places call with
# every source down took about six minutes before (2026-11-25).
MAPS_DEADLINE_S = 100

# the most file dorks find_files sends one engine in one call. bursts of
# filetype: and site: queries draw captchas: brave answered a call's second
# dork with http 429 and bing served its decoy page to both of a call's
# dorks (2026-11-24). an engine not named here gets 1.
FILES_ENGINE_BUDGET = {"startpage": 2, "google": 1, "duckduckgo": 2, "brave": 1, "bing": 1, "yahoo": 2, "yandex": 2,
                       "baidu": 2, "so360": 1}


# ===========================================================================
# tor
# ===========================================================================

# the tor that onion addresses and the onion engines go through. {}:
# weltsuche's own, the official tor expert bundle, which it downloads on first
# use from dist.torproject.org (about 24 mb, its sha256 checked against the
# release's signed list), unpacks into tor/ in the data directory and starts
# as its own child, listening on 127.0.0.1 for onion services only. nothing
# to install. or a tor of your own:
#   {"command": ["C:/tor/tor/tor.exe"]}   weltsuche starts this program
#   {"socks": "127.0.0.1:9150"}           a tor already running on this
#                                         machine (tor browser's port)
TOR = {}


# ===========================================================================
# frontends
# ===========================================================================

# public frontend instances to try first, per libredirect frontend key
# ("redlib" for reddit, "nitter" for x, "invidious" for youtube, "kittygram"
# for instagram, "libMedium" for medium, "quetre" for quora, "libremdb" for
# imdb). the rest come from libredirect's daily list; see
# weltsuche/frontends.py. both named here pay an anubis proof of work
# (difficulty 1 and 4) and read (2026-11-24); most others sat behind
# cloudflare or go-away then
FRONTENDS_PREFERRED = {
    "redlib": ["https://redlib.catsarch.com"],
    "nitter": ["https://nitter.tiekoetter.com"],
}


# ===========================================================================
# logging
# ===========================================================================

# DEBUG, INFO, WARNING, ERROR or CRITICAL (any other value stops the start
# with a config error). logs go to weltsuche.log in the data
# directory; `serve` also writes them to stderr (stdout is the mcp channel),
# other commands only with --debug.
LOG_LEVEL = "INFO"
