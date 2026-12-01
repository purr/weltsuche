---
name: weltsuche-shopping
description: use when a task asks what something costs or where to buy it - a product price, the cheapest offer, price comparison across shops or countries, new versus used or refurbished, second-hand classifieds, what an item really sold for on ebay, a deal, a market price for selling, or a product's specs and offers on amazon, ebay, kleinanzeigen, geizhals, idealo, kakaku, smzdm or danawa. tools - search with engines shopping (or one shop by name) and params price_min, price_max, sort, condition, sold, location, radius_km; fetch on a product or ad page.
---

# weltsuche: shopping

always ask the shop engines, with `region`, `sort` and a price range, and
answer with a list of offers: shop, price, currency, condition, link.
never fetch a shop's own search page (`amazon.de/s?k=...`): models did so
170 times (2026-11-30), and such a page is a wall or a script shell where
the engine returns parsed offers. fetch a product or ad page only for its
details, and only one found in a result.

`engines: ["shopping"]` stands for the shops of the query's language and
region:

| lang | shops in the set |
|---|---|
| de | amazon, ebay, kleinanzeigen, geizhals, idealo |
| fr, it, es | amazon, ebay, idealo |
| every other | amazon, ebay |

the region picks the store: `region: "at"` asks amazon.de, ebay.at,
geizhals.at and idealo.at; `gb` amazon.co.uk and ebay.co.uk; `jp`
amazon.co.jp. any shop can be named alone (`engines: ["idealo"]`, with
`region: "gb"` for idealo.co.uk).

## params

each shop takes its own; the others ignore what they do not take.

| param | amazon | ebay | kleinanzeigen | geizhals | idealo |
|---|---|---|---|---|---|
| `price_min`, `price_max` | yes | yes | yes | yes | yes |
| `sort` | relevance, price_asc, price_desc, newest, rating | relevance, price_asc, price_desc, newest, ending | newest, price_asc | relevance, price_asc, price_desc | relevance, price_asc, price_desc |
| `condition` | | new, used | | | |
| `sold` | | true: what items sold for | | | |
| `location`, `radius_km` | | | a postcode or town; radius needs a location | | |

`price_asc` on amazon lists cables and cases first: set a `price_min`.
kleinanzeigen puts paid top ads first in every order, so skip them when you
read a sorted list.

## new, used, sold

- new: geizhals and idealo give the lowest price over many merchants and
  the number of offers; amazon for its own price.
- used: ebay `condition: "used"`, kleinanzeigen with `location`.
- the real market price: ebay `sold: true` lists what buyers paid; a
  classified shows only the asking price.

## walls

ebay sits behind akamai (ebay.com and .de walled every route on
2026-11-25) and the eu amazon stores often wall curl off; amazon is then
asked with the cookies the real browser earned on that store, and each
store rests on its own. when that fails too the engine answers through web engines with `site:ebay.de` or
`site:amazon.de` hits (product pages, often without a live price) and says
so in its note. for a live price `fetch` the product page with
`fresh: true`. never guess an asin or a product id: take it from the
store's own search (`engines: ["amazon"]`) or a listing. amazon's own
not-found page (http 404, "Looking for something?") means the address is
wrong, not that the store walls you (a guessed asin sent a search the wrong
way, 2026-11-29). shops with no engine here: kakaku.com (ja), smzdm.com (zh),
danawa.com (ko), pricespy; reach them with `sites` or by fetching their
search page in the country's language.

## examples

a used laptop near a town, cheapest first, next to ebay's sold prices:

```json
{"tool": "search_many", "queries": [
  {"query": "thinkpad t14 gen 2", "lang": "de", "engines": ["kleinanzeigen"], "params": {"location": "10115", "radius_km": 30, "price_max": 450, "sort": "price_asc"}},
  {"query": "thinkpad t14 gen 2", "lang": "de", "engines": ["ebay"], "params": {"sold": true, "condition": "used"}}]}
```

one product across the german and austrian comparison sites:

```json
{"tool": "search_many", "queries": [
  {"query": "Sony WH-1000XM5", "lang": "de", "region": "de", "engines": ["geizhals", "idealo"], "params": {"sort": "price_asc"}},
  {"query": "Sony WH-1000XM5", "lang": "de", "region": "at", "engines": ["geizhals", "idealo"], "params": {"sort": "price_asc"}}]}
```

the same item in japan, with reviews read (kakaku has no engine):

```json
{"tool": "research", "queries": [
  {"query": "WH-1000XM5 最安値", "lang": "ja", "sites": ["kakaku.com"]},
  {"query": "WH-1000XM5", "lang": "ja", "region": "jp", "engines": ["amazon"]}], "read": 3, "focus": "価格 円"}
```

while the geizhals engine rests, its own search page as a fallback:

```json
{"tool": "fetch", "url": "https://geizhals.de/?fs=sony+wh-1000xm5", "fresh": true}
```

## comparing

reviews before buying: the product names find shops. ask the category too,
"best <category> <year>", "<category> review", "<category> forum" and the
category with "reddit", in the same `research` call as the price search ("best creatine
gummies 2026" beside "force factor legion creatine gummies"). research adds
these angles for an english query of the default engines by itself, and the
query with its own forum and review words in another language.

prices across countries differ in tax and shipping: name the currency and
whether shipping is in. say which shops answered directly and which only
through the `site:` fallback, since those hits may lack a price.
