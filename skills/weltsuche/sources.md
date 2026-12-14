# where answers live

starting points by topic, for when the engines' results are not enough. most
have no engine in weltsuche: search them with `site:domain` (through `search`;
WebSearch when every engine failed), or `fetch` the site's own search page
and then its pages.
a site marked walled refuses plain clients: reach it through `site:` on a
search engine instead. this list is a start, not a limit; the results of a
first search usually show which sites a field trusts, and plain searches
with no site in them belong to every research.

| topic | sites |
|---|---|
| prices and products | engines: `["shopping"]` (amazon, ebay; de adds kleinanzeigen, geizhals, idealo; fr, it, es add idealo), `airbnb`; while ebay rests, `site:ebay.de`; no engine: kakaku.com (ja), smzdm.com (zh), danawa.com (ko), pricespy |
| electronic parts | the maker (ti.com, st.com, analog.com, microchip.com), octopart.com, alldatasheet.com, lcsc.com, mouser.com, digikey.com, eevblog.com (forum) |
| audio | audiosciencereview.com (measurements), head-fi.org (walled since 2026-10: a bot challenge, still on 2026-11-25), erji.net (zh), kakaku.com reviews (ja), ixbt.com (ru) |
| medicine | engines: `["medical"]` (clinicaltrials.gov, openfda labels, ema, uniprot, ncbi gene, chembl, pubchem, the guide to pharmacology, open targets, clinpgx, pubmed, europe pmc), `["pharmacology"]` (chembl, pubchem, the guide to pharmacology, open targets, dgidb, clinpgx, openfda labels and adverse event reports, ema); no engine: cochranelibrary.com, gelbe-liste.de (de), rlsnet.ru (ru), dxy.cn (zh) |
| papers | engines: `["science"]` (pubmed, arxiv, openalex, crossref, europe pmc, dblp, inspire, zbmath; j-stage for ja, cyberleninka for ru, hal for fr, scielo for es and pt), `semanticscholar` and `datacite` by name; `paper` for one paper's full text; no engine: cnki.net (zh) |
| law | engines: `["legal"]` (courtlistener, eur-lex, bailii, rechtsinformationen.bund.de); no engine: curia.europa.eu, hudoc.echr.coe.int, dejure.org (de) |
| patents, standards | patents.google.com, worldwide.espacenet.com, rfc-editor.org |
| software | the project's issues and discussions (`gh search issues "..."`), its docs and changelog, its discourse forum, lore.kernel.org (linux mailing lists), 4pda.to (ru, android) |
| what people report | reddit (`fetch` reads threads), 5ch.net (ja), pikabu.ru (ru), tieba.baidu.com (zh), zhihu.com (zh, login-walled: snippets only), dcinside.com and clien.net (ko), cafe.naver.com (ko) |
| travel | google flights (`flights` tool), airbnb (engine), booking.com, rome2rio.com, seat61.com (trains), the airline's own site, tripadvisor forums, reddit r/travel and r/<city> |
| onion services (off until torrents and onion are switched on) | engines: `["onion"]` (ahmia, darksearch, notevil); `fetch` reads the `.onion` address through tor, never a gateway (`.onion.ly`) or an archived copy |
| news, videos, books | engines: `["news"]` (google news, bing news; tagesschau for de; gdelt by name), `["video"]` (youtube, tiktok, peertube, vimeo and more; niconico for ja, bilibili for zh), `["social"]` (bluesky, lemmy, mastodon tags), `["books"]` (open library, the text inside its scans, the internet archive; the german national library for de), `["images"]` (bing images, openverse, wikimedia commons) |
| old or removed pages | `fetch` looks in the archives itself when a page is gone, not found or walled; `fetch` with `route: "wayback"` forces it, `fetch` on `https://web.archive.org/web/2024/<url>` gives a capture of a given year; captures by date and archive.today's list: playbooks.md, "dated information" |

when one of these, or a site found on the way, carried the answer and has
no engine here, name it in the report: it may be worth adding to weltsuche.
