"""configuration for weltsuche: every key, its default, and what it does.

on first start weltsuche copies this file to config.py in its data
directory, with every setting commented out: ${CLAUDE_PLUGIN_DATA} when
installed as a claude code plugin (`python -m weltsuche status` prints
where), data/ when run from a checkout. edit that config.py, not this file:
remove the "# " in front of a setting to change it. a setting left commented
keeps the default below, so an update that adds or changes a default needs
no edit, and a key this file does not know is reported by
`python -m weltsuche check`.

there are no environment variables, and no key is needed: the defaults run
as they are. three api keys are optional (MARGINALIA_API_KEY,
SEMANTICSCHOLAR_API_KEY, OPENALEX_API_KEY, near the end).
"""

# ===========================================================================
# engines
# ===========================================================================

# which engines answer a search when the caller gives a language but no engine
# list. keys are iso 639-1 codes, "*" is the fallback for every other
# language. available engines:
#   startpage   google index. pays startpage's anubis proof-of-work toll when
#               asked (the cookie lives minutes); honours language and region
#   google      google index through its custom search element, the json a
#               site's embedded google search box loads (fast, plain target
#               urls; honours site:, filetype:, a date range and a region)
#   ecosia      google's results through ecosia's results page: answered from
#               a vpn address google, startpage, duckduckgo and brave all
#               refused (2026-12-01); filetype: and quotes, no site: (403),
#               no region or time filter
#   duckduckgo  bing index, html.duckduckgo.com, honours a region code
#   brave       own index, honours a country
#   yahoo       bing index ranked yahoo's way, regional sites per country;
#               answers only a safari fingerprint
#   marginalia  own index of the small, text-heavy web (blogs, personal
#               sites, forums, old pages): obscure topics, through its public
#               api (the shared key "public", often rate limited). in no set:
#               its site answered every search with a "wait a moment" page
#               (1% useful answers, 2026-11-27 to 11-30); ask it by name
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
# checked and left out (2026-11-24): mojeek, qwant, presearch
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
#   gitflic      gitflic.ru projects (a russian code host), through the api its
#                search page loads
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
#                and its relevance search often answers 429, when its bulk
#                search answers with the most cited papers holding every
#                word; in no set: ask by name, or add it to "science" with a
#                key of your own in SEMANTICSCHOLAR_API_KEY (below)
#   europepmc    europe pmc: pubmed, pmc full texts, preprints, guidelines,
#                with abstracts
#   dblp         computer science papers and proceedings; every word must
#                appear
#   inspire      high-energy physics (inspire-hep); its own query syntax works
#   zbmath       mathematics (zbmath open): reviews, msc classes
#   datacite     datasets and software with a doi (zenodo among them); in no
#                set, ask by name
#   hal          the french open archive, with its pdfs
#   jstage       japanese journals (j-stage), searched in their full texts
#   cyberleninka russian open-access papers
#   scielo       latin american journals, spanish and portuguese
# medical engines (the medical set; none a default):
#   clinicaltrials  clinicaltrials.gov studies: phase, status, results posted
#   openfda      us drug labels (the spl dailymed shows): boxed warning,
#                indication; 1,000 keyless requests a day per address
#   ema          eu medicines with their epar: status, substance, pathways
#                (ema's daily json report, downloaded twice a day)
#   uniprot      proteins: function, organism, genes
#   ncbi_gene    gene records the query names by symbol, name or disease:
#                symbol, location, aliases, summary
#   chembl       molecules and targets, with the best measured ic50/ki; the
#                first human target with its best measured drugs
#   pubchem      compounds by name: formula, weight, inchikey, smiles
#   iuphar       guide to pharmacology: ligands by name, synonym and brand
#                name, targets by name and gene symbol, strongest affinities
#                (nM and pIC50 ...), approved drugs by the disease their
#                clinical use names; read from its open csv files (20 mb, on
#                the first search of a process, again after 7 days), no key
#   opentargets  targets, diseases, drugs; first target's diseases, first
#                disease's targets, first drug's mechanisms; no key
#   dgidb        drug-gene interactions from 24 sources, approved first
#   clinpgx      pharmacogenomics: guidelines, label pgx levels, clinical
#                annotations; no key, 2 requests a second
#   faers        fda adverse event reports via openfda; shares openfda's
#                1,000 keyless requests a day
#   rxnorm       us drug names (rxnav): the concept a name, brand, misspelling
#                or other source's synonym stands for, with its ingredients,
#                brands, combinations and dose forms; no key
#   rxclass      us drug classes (rxnav): a drug's atc, pharmacologic class,
#                mechanism and the diseases it may treat (med-rt), or the
#                drugs of a class or disease it names; no key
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
#   tiktok       tiktok videos for one of tiktok's own keywords: author,
#                date, length, plays, likes, caption
#   bilibili     chinese videos on bilibili
#   niconico     japanese videos on niconico: views, comments, mylists
#   dailymotion  dailymotion videos: uploader, length, views
#   sepiasearch  peertube videos of the public instances, each on its own
#   odysee       odysee (lbry) videos: channel, length, views
#   rumble       rumble videos: channel, length, views
#   vimeo        vimeo videos: uploader, length, plays, likes
#   bitchute     bitchute videos, the newest first
#   brighteon    brighteon videos
#   bluesky      bluesky posts: author, likes, reposts, replies
#   lemmy        lemmy posts: community, points, comments
#   mastodon     mastodon posts under the query as one hashtag
#   bing_images  images: the page, the image's address and its size
#   openlibrary  books: authors, first year, editions, archive.org scans
#   gdelt        news of every country in 65 languages, searched with english
#                words; its operators pass (sourcelang:german,
#                sourcecountry:austria, domain:); in no set, since it answers
#                most searches with http 429: ask by name
#   tagesschau   the ard's stories and videos of the last 30 days
#   openverse    openly licensed images: licence, creator
#   wikicommons  wikimedia commons images: licence, author, description
#   openlibrary_inside  passages inside scanned books: a quote finds the books
#                that hold it
#   internetarchive  archive.org's texts by catalogue record; mediatype:
#                searches others
#   dnb          the german national library's catalogue (de, at, ch), with
#                online copies
# torrent engines (the torrents set, none a default): name, size, seeders,
# leechers, date and magnet link
#   knaben       torrents of the public trackers, gathered by knaben
#   apibay       torrents on the pirate bay
#   torrentscsv  torrents in the open torrents-csv database
#   bitsearch    torrents bitsearch found in the dht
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
    "*": ["google", "startpage", "ecosia", "duckduckgo", "brave", "yahoo", "wikipedia"],
    "zh": ["baidu", "so360", "google", "startpage", "duckduckgo", "wikipedia"],
    "ru": ["yandex", "google", "startpage", "duckduckgo", "yahoo", "wikipedia"],
    "ko": ["naver", "naver_blog", "daum", "google", "startpage", "wikipedia"],
    "cs": ["seznam", "google", "startpage", "duckduckgo", "yahoo", "wikipedia"],
    "sk": ["seznam", "google", "startpage", "duckduckgo", "yahoo", "wikipedia"],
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
    "code": {"*": ["github", "codeberg", "gitlab"], "zh": ["github", "gitee"],
             "ru": ["github", "gitflic", "codeberg", "gitlab"]},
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
    # papers: medicine and biology (pubmed, europe pmc with its preprints),
    # physics (arxiv, inspire), mathematics (zbmath), computer science
    # (dblp), and every other field through openalex and crossref; the
    # journals of a language's own region where one has an open index.
    # dblp, inspire and zbmath found nothing for a drug query (2026-11-28),
    # so they add no noise to a medical search
    "science": {"*": ["pubmed", "arxiv", "openalex", "crossref", "europepmc", "dblp", "inspire", "zbmath"],
                "ja": ["jstage", "openalex", "crossref", "pubmed"],
                "ru": ["cyberleninka", "openalex", "crossref", "pubmed"],
                "fr": ["hal", "openalex", "crossref", "pubmed", "arxiv"],
                "es": ["scielo", "openalex", "crossref", "pubmed"],
                "pt": ["scielo", "openalex", "crossref", "pubmed"]},
    # medicine: papers, trials, drug labels (us, eu), genes, proteins,
    # compounds, ligand-target pharmacology, drug-disease associations and
    # pharmacogenomics. keywords: a drug, a gene, a condition ("erdafitinib FGFR3")
    "medical": {"*": ["pubmed", "europepmc", "clinicaltrials", "openfda", "ema", "uniprot", "ncbi_gene", "chembl",
                      "pubchem", "iuphar", "opentargets", "clinpgx", "rxclass"]},
    # pharmacology: compound structure, activity, interactions, clinical
    # status, pharmacogenomics and adverse event reports. narrower than
    # "medical", faster for a single compound or drug target. keywords: a
    # compound name, a target, a smiles fragment ("aspirin", "FGFR3",
    # "acetylcholine muscarinic")
    "pharmacology": {"*": ["chembl", "pubchem", "iuphar", "opentargets", "dgidb", "clinpgx", "openfda", "faers",
                           "ema", "rxnorm", "rxclass"]},
    # case law and legislation: us opinions, eu law and its courts, uk and
    # irish judgments, german federal courts
    "legal": {"*": ["courtlistener", "eurlex", "bailii", "rechtsinformationen"],
              "de": ["rechtsinformationen", "eurlex"]},
    # every web engine that serves the language, for questions where the
    # defaults found too little: obscure, poorly indexed or niche topics.
    # slower, and bing, which rests often, is in it. marginalia left it on
    # 2026-11-30: 1% useful answers from this client over 2026-11-27 to 11-30
    # (see its line above); name it to ask it
    "deep": {
        "*": ["startpage", "google", "ecosia", "duckduckgo", "brave", "yahoo", "bing", "wikipedia"],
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
    # news of the language and country; `time` works on all, year everywhere
    # but bing news. tagesschau is the ard's news. gdelt is asked by name only:
    # 11 of 12 requests, then 4 of 4 searches for articles, got http 429
    # (2026-11-28)
    "news": {"*": ["google_news", "bing_news"], "de": ["google_news", "bing_news", "tagesschau"]},
    # video: the platforms with a keyless search api; niconico for japanese,
    # bilibili for chinese queries, where those platforms have the videos
    "video": {"*": ["youtube", "tiktok", "dailymotion", "sepiasearch", "odysee", "rumble", "vimeo", "bitchute",
                    "brighteon"],
              "ja": ["youtube", "niconico", "tiktok", "dailymotion", "sepiasearch", "odysee"],
              "zh": ["youtube", "bilibili", "tiktok", "dailymotion", "sepiasearch", "odysee"]},
    # social: posts on bluesky (its search), lemmy (lemmy.world's, with the
    # instances it federates with) and mastodon (the query as one hashtag)
    "social": {"*": ["bluesky", "lemmy", "mastodon"]},
    "images": {"*": ["bing_images", "openverse", "wikicommons"]},
    # torrents: name, size, peers and magnet link; each hit's address is its
    # .torrent file in itorrents' cache, so a torrent listed by several
    # engines is one hit
    "torrents": {"*": ["knaben", "apibay", "torrentscsv", "bitsearch"]},
    # catalogues and the passages inside scanned books; dnb (the german
    # national library) for german
    "books": {"*": ["openlibrary", "openlibrary_inside", "internetarchive"],
              "de": ["openlibrary", "openlibrary_inside", "internetarchive", "dnb"]},
    # products and second-hand offers; the region picks the store
    "shopping": {"*": ["amazon", "ebay"], "de": ["amazon", "ebay", "kleinanzeigen", "geizhals", "idealo"],
                 "fr": ["amazon", "ebay", "idealo"], "it": ["amazon", "ebay", "idealo"], "es": ["amazon", "ebay", "idealo"]},
}

# the discussion lane: engines a search of the default engines (no `engines`
# named, no file type, no sites but the engine's own) asks too, with the same query and within the
# same deadlines, per language ("*" is the fallback). its first results keep
# 2 discussions, a quarter of a longer list (reddit, hacker news, stack
# exchange, forum threads), when the lane found any. the default engines gave shops and vendor guides for
# "semax oxytocin nasal spray", and reddit's own search had the thread that
# tested ten peptide nasal sprays 4th (2026-12-01). research's "experience"
# angle asks these engines too. [] for a language, or {"*": []}, turns it off.
DISCUSSION_ENGINES = {"*": ["reddit"]}

# a search that reads (read=N) and whose query names a manual or datasheet in
# its language's words or in english (Handbuch, руководство, 说明书) is asked
# with filetype:pdf as well, on the fast web engines
ANGLE_PDF = True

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
    # clinical guidelines and drug information (uk)
    # nice: national institute for health and care excellence guidelines,
    # technology appraisals, quality standards, and the bnf (british national
    # formulary) for prescribing information and drug monographs
    "nice": ("startpage", ["nice.org.uk", "bnf.nice.org.uk"]),
    # nhs: conditions, symptoms, medicines, treatments and nhs choices pages
    "nhs": ("startpage", ["nhs.uk"]),
    # cochrane: systematic reviews and meta-analyses (the highest tier of
    # clinical evidence); also the central register of controlled trials
    "cochrane": ("startpage", ["cochranelibrary.com"]),
    # who: world health organisation guidelines, fact sheets, reports,
    # the iris repository and essential medicines
    "who": ("startpage", ["who.int", "iris.who.int"]),
    # examine: evidence-based supplement and compound summaries, with effect
    # size ratings, study quality grades and human trial counts
    "examine": ("startpage", ["examine.com"]),
    # medlineplus: us national library of medicine plain-language drug and
    # condition pages, referenced to medlineplus medical encyclopedia
    "medlineplus": ("startpage", ["medlineplus.gov"]),
    # drug reference sites: drugbank (mechanism, pharmacokinetics,
    # interactions, transporters), drugs.com (monographs, interactions,
    # side effects), rxlist (prescribing info), prescriber's digital reference
    "drugs": ("startpage", ["drugbank.com", "drugs.com", "rxlist.com", "pdr.net"]),
    # emcdda: european monitoring centre for drugs and drug addiction;
    # drug profiles, best practice, prevalence data
    "emcdda": ("startpage", ["emcdda.europa.eu"]),
    # mhra: uk medicines and healthcare products regulatory agency;
    # product information, public assessment reports, yellow card
    # (products.mhra.gov.uk, yellowcard.mhra.gov.uk). its guidance on gov.uk
    # sits under a path, which a site engine cannot name: "gov.uk/mhra" made
    # `check` fail and matched no host (2026-11-28)
    "mhra": ("startpage", ["mhra.gov.uk"]),
    # dailymed: us national library of medicine structured product labels
    # (the full fda-approved prescribing information for every us drug)
    "dailymed": ("startpage", ["dailymed.nlm.nih.gov"]),
    # drug-related harms, effects and psychoactive compounds (factual, not
    # for encouraging use): erowid experience vault and vaults, tripsit
    # factsheets and combo chart, psychonaut wiki substance pages
    "compounds": ("startpage", ["erowid.org", "tripsit.me", "psychonautwiki.org"]),
}

# minimum seconds between two site: queries on one carrier (a site engine's,
# its fallback's, or a search with `sites`), before its own ENGINE_GAP_S
# spacing. a burst of eight site: queries at ENGINE_GAP_S got startpage to
# answer with its captcha and duckduckgo with its anomaly page (2026-09-29);
# 15 s is four a minute.
SITE_GAP_S = 15.0

# safe search on the engines that have it (brave, bing, bing_images, yahoo,
# startpage, yandex, openverse) and on the searxng step of SEARCH_ESCALATION: "off",
# "moderate" or "strict". "off" asks them for unfiltered results and has
# redlib show nsfw posts, "strict" asks for the strict filter. "moderate" is
# each engine's own default; searxng instances are asked for their moderate
# filter.
SAFE_SEARCH = "moderate"

# "gh" uses the GitHub CLI login for named GitHub engines, direct GitHub
# fetches, repo and find_projects. the token stays in memory and goes only
# to api.github.com. automatic catalog searches, extra queries and pages
# chosen by search stay anonymous. "none" disables the login everywhere.
GITHUB_AUTH = "gh"

# results returned per search after merging engines, and how many each engine
# is asked for.
MAX_RESULTS = 10
PER_ENGINE_RESULTS = 10

# the longest one engine may take for one search, its queue behind other
# searches included, seconds. past it the engine answers "timed out" and the
# others carry the query: a search never hangs on its slowest engine.
SEARCH_ENGINE_DEADLINE_S = 60

# a search answers once every engine it asked is done or still waits for its
# turn behind other searches; it waits this many seconds more for those, then
# answers without them. such an engine's status says it was still queued; its
# run goes on into the cache. brave's 15 s gap made it the last engine of 173
# search_many calls (2026-11-27 to 11-30), and 88% of engine time was spent
# waiting for turns
SEARCH_QUEUE_GRACE_S = 6
# When independent web engines have filled a simple search, wait this
# many seconds for slower providers before returning. 0 waits for all.
SEARCH_FAST_GRACE_S = 0.35

# the same for an onion engine (the "onion" set), which answers through tor:
# its requests cross two circuits, and on first use tor itself downloads
# (19 to 34 mb by platform) and bootstraps (about 20 s)
ONION_SEARCH_DEADLINE_S = 120

# every tool call answers within this many seconds. claude code moves a call
# past 120 s to the background, and 20 of the 25-32 calls moved there were
# never read (log, 2026-11-30). each tool's own limits (FETCH_DEADLINE_S,
# FETCH_MANY_DEADLINE_S, CRAWL_DEADLINE_S, FILES_DEADLINE_S, MAPS_DEADLINE_S,
# SUGGEST_ALPHABET_DEADLINE_S, REPO_DEADLINE_S, ONION_SEARCH_DEADLINE_S) are
# cut to it less 5 s for the reply, and a call still running 5 s past it
# answers with an error
CALL_DEADLINE_S = 110

# what a web search of the search, search_many and research tools does when
# every web engine it asked failed (rested, refused, timed out), in this order
# until one step finds something, each step stopped at the end of
# SEARCH_ENGINE_DEADLINE_S; each step is listed in the reply's engines and
# summary. the searches other tools plan (dork_search, find_files) and a
# search of an onion engine go on to none of them. each step once; remove a
# step to leave it out, [] for none:
#   "browser"  the results page of one web engine in the real browser (the
#              first of the language's defaults, then of its deep set, whose
#              own run did not try the browser already and whose page neither
#              rests nor is rendered for another search at the time)
#   "deep"     the engines of the "deep" set that were not asked yet; passed
#              over when every one of them rests
# the browser goes first: it gave usable results in 82 to 88% of its runs,
# the deep step in 5% at a median 22 s, which left the browser no time in
# 408 searches (2026-11-27 to 11-30)
#   "searxng"  public searxng instances from searx.space's list (cached a
#              day); an instance that refuses or rate-limits rests like a
#              public frontend, one the search ran out of time for does not
SEARCH_ESCALATION = ["browser", "deep", "searxng"]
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
# Optional private SearXNG JSON endpoint at http://127.0.0.1:PORT/search.
# Set its port to add it alongside ordinary web engines. 0 disables it.
LOCAL_SEARXNG_PORT = 0


# ===========================================================================
# politeness / anti-block
# ===========================================================================

# minimum seconds between two requests to the same engine, and between two
# page fetches from the same host, shared across every running weltsuche
# process through state.db in the data directory. fetches from different
# hosts do not wait for each other.
ENGINE_GAP_S = 5.0
# engines that need a wider gap between two of their searches, seconds, on
# top of ENGINE_GAP_S and the jitter (only wider: a smaller value changes
# nothing). brave answered http 429 after four to eight searches in a row at
# ENGINE_GAP_S (2026-10-12), 5 times in 70 answers (2026-10-30), and after
# two or three searches 45 to 90 s apart, each opening six redirects
# (2026-11-24). the cause (2026-11-30): brave flags the address for a captcha
# after 25 to 55 requests to search.brave.com within minutes to an hour, and
# every redirect it resolved was one; the engine no longer resolves them, so a
# search is one request. 15 s keeps a burst of searches under that count. google news answered two of
# four feed requests 7 s apart with its 429 "sorry" page (2026-11-26). gdelt
# answered 11 of 12 requests 20 s to 3 minutes apart with http 429, and 4 of
# 4 searches for articles 60 s apart (2026-11-28).
ENGINE_GAPS = {"brave": 15.0, "google_news": 15.0, "gdelt": 30.0}
# api engines with a published limit space themselves by it instead, without
# jitter: github 2 s signed in (30 searches a minute), 6 s anonymous and for
# code search (10 a minute). see weltsuche/engines/github.py.

# pacing: an engine's searches go out at least its ENGINE_GAPS entry apart
# (else its own api gap, else ENGINE_GAP_S), and every rate limit (a 429,
# duckduckgo's anomaly page) or block (a captcha, a challenge) doubles that
# gap, up to PACING_MAX_GAP_S seconds, shared by every weltsuche process
# through state.db. every PACING_EASE_AFTER searches without one halve it
# again, but not below twice a gap that struck after searches had gone
# through at it: that gap was too short for this address. google refused a
# vpn address 80 minutes long, then took 37 searches in 8 minutes while ten
# in a row halved its gap from 16 s to 2 s, and struck again (2026-12-01). a
# strike on the first search after a rest teaches nothing: the address was
# refused, whatever the gap. every PACING_SETTLE_AFTER searches without a
# strike at that learned gap halve it once more, for an address that changed
# (a new vpn exit). the rest after a rate limit is still the server's
# Retry-After, else BREAKER_RATE_LIMIT_S; pacing sets how far apart the searches go after it.
# `python -m weltsuche status` lists the engines paced wider than their
# floor. github is not paced: its api sends the quota left with every
# answer, and an engine or host whose quota headers say it is spent rests
# until their reset, before the 429 comes
PACING_MAX_GAP_S = 300
PACING_EASE_AFTER = 10
PACING_SETTLE_AFTER = 100

# random extra wait before every request, seconds (min, max). a person does not
# fire requests at exact intervals.
JITTER_S = (0.4, 1.6)

# how long an engine stays off after a 429 / rate-limit signal, and after a
# captcha or challenge page that every browser profile ran into
# (IMPERSONATE_FALLBACKS); the other engines carry the query meanwhile.
BREAKER_RATE_LIMIT_S = 600
BREAKER_BLOCK_S = 3600
# a rate limit or block that comes again in a row (within the length of the
# last rest after it ended, with no answer between) doubles the rest, up to
# this many seconds. fixed rests had brave draw a 429 every ten minutes for
# hours (2026-11-28/29), each request keeping its limit alive. counted per
# weltsuche process; the longest rest any process opened holds for all
BREAKER_MAX_REST_S = 14400
# an engine that answered this many times in a row with decoys (results that
# none mention the query) rests BREAKER_RATE_LIMIT_S as for a block: bing
# served 702 decoys on 2026-11-29 and was never rested
DECOY_STRIKES = 3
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

# Public documentation only. Each directory maps to (format, language,
# distinctive query words). "pages" indexes direct reads without looking
# for a publisher index. Use {} to turn off collection and lookup.
LOCAL_SOURCES = {
    "https://docs.python.org/3/": ("sphinx", "en", ["python", "asyncio", "pathlib", "functools"]),
    "https://numpy.org/doc/stable/": ("sphinx", "en", ["numpy", "ndarray"]),
    "https://docs.pytest.org/en/stable/": ("sphinx", "en", ["pytest", "monkeypatch"]),
}
# The full text database is separate from cached publisher indexes.
LOCAL_INDEX_MB = 64
LOCAL_INDEX_DAYS = 30

# room weltsuche leaves free on the drive of its data folder, in mb: below it
# the cache stores nothing, the browser does not start and its install does
# not download (a download of the download tool keeps DOWNLOAD_KEEP_FREE_MB).
# 0 checks nothing
DISK_KEEP_FREE_MB = 2000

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

# whether http_request(storage_state=path) may import a playwright login file
# of your own into a session (request.py); off unless set here. such a session
# sends to its login's sites alone, pays no toll, warms up nowhere and masks
# the login's values in its replies, but a page the model reads can still
# talk the model into logged-in requests on those sites (2026-11-29). a value
# its answers hand out under a secret's name (access_token, id_token, jwt,
# code, ticket, a csrf field or meta tag, ...) shows as {withheld:NAME}, in
# that reply and the session's later ones (2026-12-01)
LOGIN_IMPORT = False

# the login files storage_state may name besides those in the data folder's
# logins/ folder (made on the first storage_state call; a relative path is
# taken there), each a full path. any other path is refused before anything
# is opened, the same way whether a file lies there or not (2026-12-01)
LOGIN_FILES = []

# the methods a session that holds a login (LOGIN_IMPORT) may send; any other
# is refused before it goes out. a page the model reads could talk it into a
# logged-in POST or DELETE on the login's own sites (2026-11-30)
LOGIN_METHODS = ["GET", "HEAD", "OPTIONS"]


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

# maximum active page reads per process, including cleanup. once active
# and queued reads together reach four times this limit, new reads are
# refused until some finish. a queued read waits while a read would still
# have TIMEOUT_S (at most a quarter of FETCH_DEADLINE_S) left, then is refused.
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

# the rescue that read a refused page is tried first for the next refused
# page of the same host, for this many seconds after its last read; a learned
# rescue that runs and fails is forgotten at once. walls change, so it does not last: 0 learns nothing.
# fetch's route argument forces one way regardless
FETCH_LEARN_TTL_S = 7 * 86400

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

# -- browse (browse.py) --
# sessions open at once, and tabs in one session; a popup past the tabs is
# closed and named
BROWSE_SESSIONS = 3
BROWSE_TABS = 6
# a session unused this long, seconds, is closed by the next browse call
BROWSE_IDLE_S = 900
# seconds one click, key or fill may take, and one page load
BROWSE_ACTION_S = 15
BROWSE_NAV_S = 45
# characters of a page's snapshot in one reply; next_offset reads on
BROWSE_SNAPSHOT_CHARS = 30000
# whether browse may type into a password field. off: a login is yours
# to do, in your own browser
BROWSE_PASSWORDS = False

# hard upper bound for one fetch, every route and rescue included, seconds.
# a fetch past it answers with what was tried and why it stopped, instead of
# hanging the tool call.
FETCH_DEADLINE_S = 120

# hard upper bound for one fetch_many or research call, seconds: pages still
# loading then come back as "not finished", with every finished page
FETCH_MANY_DEADLINE_S = 240

# hard upper bound for one walk of links with depth, seconds: about 18 pages
# of one site fit in it, about 16 in a tool call, which cuts it to CALL_DEADLINE_S less 5 s. pages not read by then are named in the reply, and
# the same call again goes further from the cache.
CRAWL_DEADLINE_S = 115

# hard upper bound for one find_files call, seconds, its reads (read>0)
# included. it ran 200 s of discovery and then up to fetch_many's 240 s of
# reads before it had one (2026-11-24).
FILES_DEADLINE_S = 115

# hard upper bound for one places, place_details, route or distance_matrix
# call, seconds. each request takes what is left of it; a places call with
# every source down took about six minutes before (2026-11-25).
MAPS_DEADLINE_S = 100

# hard upper bound for one suggest call with alphabet=true, seconds, counted
# from its start; the probe in flight is cut there too (checked only between
# probes, a call ran 165 s, 2026-11-24). each engine of a suggest call gets
# SUGGEST_ENGINE_DEADLINE_S, every endpoint and browser profile included.
SUGGEST_ALPHABET_DEADLINE_S = 100
SUGGEST_ENGINE_DEADLINE_S = 45

# hard upper bound for one repo call, seconds; claude code gives a tool call
# about two minutes. within it, one download takes at most
# REPO_DOWNLOAD_DEADLINE_S (a fetch too slow for it on a host that can leave
# files out is listed by a tree-only fetch, which keeps 30 s for itself), a
# grep REPO_GREP_DEADLINE_S (its child process is stopped 2 s after it), and
# reading a pdf's text REPO_PDF_DEADLINE_S; each takes what is left of the
# call when that is less.
REPO_DEADLINE_S = 110
REPO_DOWNLOAD_DEADLINE_S = 75
REPO_GREP_DEADLINE_S = 60
REPO_PDF_DEADLINE_S = 40

# the most file dorks find_files sends one engine in one call. bursts of
# filetype: and site: queries draw captchas: brave answered a call's second
# dork with http 429 and bing served its decoy page to both of a call's
# dorks (2026-11-24). an engine not named here gets 1.
FILES_ENGINE_BUDGET = {"startpage": 2, "google": 2, "duckduckgo": 2, "brave": 1, "bing": 1, "yahoo": 2, "yandex": 2,
                       "baidu": 2, "so360": 1}

# marginalia's api key. "public" is the key its api page shares with everyone,
# which answered http 429 to every probe of 2026-11-30. a key of your own is
# free for non-commercial use: ask contact@marginalia-search.com (about.
# marginalia-search.com/article/api), put it here and add "marginalia" to a set
MARGINALIA_API_KEY = "public"

# semantic scholar's api key, sent as x-api-key. "" asks keyless, in the pool
# every keyless client shares, which answered http 429 on 2026-11-28 and
# 2026-11-30. a key of your own is free through the form on semanticscholar.org/
# product/api and gives 1 request a second (api tutorial, read 2026-11-30); put
# it here and add "semanticscholar" to a set
SEMANTICSCHOLAR_API_KEY = ""

# openalex's api key, sent as "Authorization: Bearer". "" asks keyless: one
# $0.10 daily budget shared by everyone on this ip address, about 100 searches.
# a free key from openalex.org/settings/api has $1 a day of its own (help.
# openalex.org/api/authentication, read 2026-11-30)
OPENALEX_API_KEY = ""


# ===========================================================================
# torrents and onion
# ===========================================================================

# False: no magnet link or torrent is downloaded, the torrents and onion
# engines answer nothing, no onion address is read and tor never starts; an
# http download stays. True: all of these. torrent peers see this machine's
# ip address, as bittorrent never goes through tor. as a claude code plugin,
# the plugin's own setting "torrents and onion" (/config) decides: it reaches
# weltsuche as --set TORRENTS_AND_ONION=... and wins over this file
TORRENTS_AND_ONION = False


# ===========================================================================
# tor
# ===========================================================================

# the tor that onion addresses and the onion engines go through. {}:
# weltsuche's own, the official tor expert bundle, which it downloads on first
# use from dist.torproject.org (19 to 34 mb by platform, its sha256 checked against the
# release's signed list), unpacks into tor/ in the data directory and starts
# as its own child, listening on 127.0.0.1 for onion services only. nothing
# to install. or a tor of your own:
#   {"command": ["C:/tor/tor/tor.exe"]}   weltsuche starts this program
#   {"socks": "127.0.0.1:9150"}           a tor already running on this
#                                         machine (tor browser's port)
TOR = {}


# ===========================================================================
# downloads (the download tool, downloads.py)
# ===========================================================================

# where a download goes when the caller picks no folder, one folder per
# download: "" is weltsuche/ in your downloads folder (~/Downloads/weltsuche)
DOWNLOAD_DIR = ""
# the most one download may hold, in mb: a torrent past it is held before any
# byte of content, an http file past it stopped once its length is known
DOWNLOAD_MAX_MB = 20000
# room a download must leave free on its drive, in mb
DOWNLOAD_KEEP_FREE_MB = 2000
# seeding: 0 uploads nothing once a torrent is complete; 1.0 seeds until as
# much was uploaded as downloaded (aria2c's --seed-ratio)
DOWNLOAD_SEED_RATIO = 0.0
# upload limit while a torrent downloads, in kb/s (peers trade pieces; 0 is
# no limit)
DOWNLOAD_UPLOAD_KBPS = 200
# a torrent with no byte coming for this long is stopped (a dead swarm)
DOWNLOAD_STALL_S = 600
# connections to one server for an http download, 1 to 16
DOWNLOAD_CONNECTIONS = 8
# open trackers asked for every torrent's peers: the magnet links the torrent
# engines hand out carry none, and the dht alone is slower to find them (the
# file list of a debian netinst came in 2 s with these, 2026-12-04)
DOWNLOAD_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
]
# aria2c: [] is weltsuche's own, downloaded on first use (2.5 to 5.8 mb,
# sha256 checked) into aria2/ in the data directory on windows and linux,
# the aria2c on PATH on macos (brew install aria2). or a program of your
# own: ["/usr/bin/aria2c"]
ARIA2_COMMAND = []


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
