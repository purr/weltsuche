"""juejin (掘金), china's developer articles, through the search api its own
site uses (no login)."""

from .common import QueryError, answer_shape, api_json, hits_of

NAME = "juejin"
HOME = "https://juejin.cn/"


def to_hit(entry):
    model = entry.get("result_model") or {}
    article = model.get("article_info")
    if not article:
        return None  # tags, users and courses share the result list
    author = (model.get("author_user_info") or {}).get("user_name", "")
    facts = [" ".join((article.get("brief_content") or "").split())[:200],
             f"{article.get('view_count', 0)} views", f"{article.get('digg_count', 0)} likes", f"by {author}" if author else ""]
    # the id read strictly: an article without it was a hit linking post/None (test 2026-11-28)
    return {"title": article.get("title") or "", "url": f"https://juejin.cn/post/{article['article_id']}",
            "snippet": " · ".join(f for f in facts if f)}


async def search(http, query, lang, region, n):
    body = {"key_word": query, "id_type": 0, "cursor": "0", "limit": n, "search_type": 0, "sort_type": 0, "version": 1}
    data = await api_json(http, NAME, "https://api.juejin.cn/search_api/v1/search", query, lang="zh",
                          method="POST", json_body=body)
    with answer_shape():
        if data.get("err_no"):
            # juejin reports a failure at http 200, as err_no and err_msg
            raise QueryError(f"juejin: {data.get('err_msg') or data['err_no']}")
        # read strictly: an empty answer has its data list too (seen 2026-11-28), so
        # one without it is drift, not "no results"
        return hits_of(NAME, data["data"], to_hit)
