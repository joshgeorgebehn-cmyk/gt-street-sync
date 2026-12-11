"""
Retire products from a dropped supplier: archive them and redirect their web addresses.

Just Jap was dropped on 11/12/2026 at the owner's direction. Just Jap was also the supplier for BC Racing, so every
product tagged supplier:justjap and every BC Racing product is archived, so it leaves the site but stays in Shopify admin and can be restored. Each old product address
redirects to the matching category, so links and search results do not land on an error page. Idempotent: archived
products are not touched again. DRY_RUN=1 reports only.
"""
import json, os, sys
from sync import gql, DRY_RUN

RETIRE_QUERY = '(tag:"supplier:justjap" OR vendor:"BC Racing") AND -status:archived'
Q = """query($c:String,$q:String){ products(first:100, after:$c, query:$q){ pageInfo{hasNextPage endCursor}
  nodes{ id handle vendor productType } } }"""
ARCHIVE = """mutation($p:ProductUpdateInput!){ productUpdate(product:$p){ userErrors{ field message } } }"""
REDIRECT = """mutation($r:UrlRedirectInput!){ urlRedirectCreate(urlRedirect:$r){ userErrors{ field message } } }"""


def target(p):
    t = (p.get("productType") or "").lower()
    if p.get("vendor") == "BC Racing" or "suspension" in t: return "/collections/suspension"
    if "exhaust" in t: return "/collections/exhausts"
    return "/collections/all"


def main():
    todo, c = [], None
    while True:
        d = gql(Q, {"c": c, "q": RETIRE_QUERY})["products"]
        todo += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]: break
        c = d["pageInfo"]["endCursor"]
    done, errors = 0, []
    if not DRY_RUN:
        for p in todo:
            e = gql(ARCHIVE, {"p": {"id": p["id"], "status": "ARCHIVED"}})["productUpdate"]["userErrors"]
            if e:
                errors.append({"archive": p["handle"], "errors": e}); continue
            done += 1
            r = gql(REDIRECT, {"r": {"path": f"/products/{p['handle']}", "target": target(p)}})["urlRedirectCreate"]["userErrors"]
            if r and not any("already" in (x.get("message") or "").lower() for x in r):
                errors.append({"redirect": p["handle"], "errors": r})
    print(f"Just Jap and BC Racing products to retire: {len(todo)}; archived now: {done}")
    if errors: print(json.dumps(errors[:20], indent=1))
    sys.exit(0)


if __name__ == "__main__":
    main()
