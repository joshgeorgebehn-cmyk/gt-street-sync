"""
Retire products from a dropped supplier: archive them and redirect their web addresses.

Just Jap was dropped on 11/12/2026 at the owner's direction. Just Jap was also the supplier for BC Racing, so every
product tagged supplier:justjap and every BC Racing product is archived, so it leaves the site but stays in Shopify admin and can be restored. Each old product address
redirects to the matching category, so links and search results do not land on an error page. Idempotent: archived
products are not touched again. DRY_RUN=1 reports only.

Redirects need the app's write_online_store_navigation scope. Without it nothing is archived (archiving without the
redirect would leave dead links), and the step fails so the daily digest shows it.

Backfill: retired products that were archived without a redirect (before the scope was added) get one, up to
RETIRE_BACKFILL_MAX a run (default 500), so the backlog clears over a few runs and every later run is a quick check.
"""
import json, os, sys
from sync import gql, DRY_RUN

RETIRED = '(tag:"supplier:justjap" OR vendor:"BC Racing")'
RETIRE_QUERY = RETIRED + ' AND -status:archived'
ARCHIVED_QUERY = RETIRED + ' AND status:archived'
BACKFILL_MAX = int(os.environ.get("RETIRE_BACKFILL_MAX", "500"))
NEEDED_SCOPE = "write_online_store_navigation"
Q = """query($c:String,$q:String){ products(first:100, after:$c, query:$q){ pageInfo{hasNextPage endCursor}
  nodes{ id handle vendor productType } } }"""
REDIRECTS_Q = """query($c:String){ urlRedirects(first:250, after:$c){ pageInfo{hasNextPage endCursor} nodes{ path } } }"""
SCOPES_Q = "{ currentAppInstallation { accessScopes { handle } } }"
ARCHIVE = """mutation($p:ProductUpdateInput!){ productUpdate(product:$p){ userErrors{ field message } } }"""
REDIRECT = """mutation($r:UrlRedirectInput!){ urlRedirectCreate(urlRedirect:$r){ userErrors{ field message } } }"""


def target(p):
    t = (p.get("productType") or "").lower()
    if p.get("vendor") == "BC Racing" or "suspension" in t: return "/collections/suspension"
    if "exhaust" in t: return "/collections/exhausts"
    return "/collections/all"


def products(query):
    out, c = [], None
    while True:
        d = gql(Q, {"c": c, "q": query})["products"]
        out += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]: return out
        c = d["pageInfo"]["endCursor"]


def redirect_paths():
    out, c = set(), None
    while True:
        d = gql(REDIRECTS_Q, {"c": c})["urlRedirects"]
        out |= {n["path"].rstrip("/").lower() for n in d["nodes"]}
        if not d["pageInfo"]["hasNextPage"]: return out
        c = d["pageInfo"]["endCursor"]


def add_redirect(p, errors):
    """True if the redirect exists now (created, or Shopify says it already exists)."""
    r = gql(REDIRECT, {"r": {"path": f"/products/{p['handle']}", "target": target(p)}})["urlRedirectCreate"]["userErrors"]
    if r and not any("already" in (x.get("message") or "").lower() for x in r):
        errors.append({"redirect": p["handle"], "errors": r}); return False
    return True


def main():
    granted = {x["handle"] for x in gql(SCOPES_Q)["currentAppInstallation"]["accessScopes"]}
    todo = products(RETIRE_QUERY)
    if NEEDED_SCOPE not in granted:
        print(f"Retiring stopped: the Shopify app needs the {NEEDED_SCOPE} scope to add redirects. "
              f"{len(todo)} products are waiting to be archived; nothing was archived.")
        sys.exit(1)
    done, errors = 0, []
    if not DRY_RUN:
        for p in todo:
            e = gql(ARCHIVE, {"p": {"id": p["id"], "status": "ARCHIVED"}})["productUpdate"]["userErrors"]
            if e:
                errors.append({"archive": p["handle"], "errors": e}); continue
            done += 1
            add_redirect(p, errors)
    print(f"Just Jap and BC Racing products to retire: {len(todo)}; archived now: {done}")

    have = redirect_paths()
    missing = [p for p in products(ARCHIVED_QUERY) if f"/products/{p['handle']}".lower() not in have]
    fixed = 0
    if not DRY_RUN:
        for p in missing[:BACKFILL_MAX]:
            fixed += add_redirect(p, errors)
    print(f"Archived without a redirect: {len(missing)}; redirects added now: {fixed}"
          + (f" (the rest follow in later runs, {BACKFILL_MAX} a run)" if len(missing) > BACKFILL_MAX and not DRY_RUN else ""))
    if errors:
        print(json.dumps(errors[:20], indent=1))
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
