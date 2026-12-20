#!/usr/bin/env python3
"""
GT Street CNC sync: prices and stock for NYC Wheels brands (GT Form, JSR, Black Rock).

Every run:
  1. Reads CNC Wheels' public product sitemaps to find every CNC page for these brands.
  2. Reads GT Street's products for these brands from the Shopify Admin API.
  3. Matches each GT Street product to a CNC range (brand, model, finish) and each variant
     to the CNC page for its rim size and PCD.
  4. Reads only the CNC pages that GT Street needs: current price and stock status.
  5. Price: CNC price minus PRICE_OFFSET (default $1). Stock: CNC "Out of stock" makes the
     variant Sold out on GT Street (inventory tracked, 0 available, no overselling); in stock
     or back order makes it buyable again (inventory not tracked).
  6. Writes a report (report.md, report.json) and stamps the shop metafield gt_sync.last_run.

Safety rules (change with environment variables):
  * Price rule: whatever the supplier's page shows customers, less $1. Nothing is held. Drops over BIG_DROP (20%)
    are applied and highlighted in the email. A supplier price of $1 or less is matched, never taken to $0.
  * Anything that cannot be matched to a CNC page is left exactly as it is and reported.
  * Offsets missing from CNC's offset list are reported only.
  * DRY_RUN=1 changes nothing in Shopify.

Other suppliers: every supplier website listed in suppliers.json (Shopify-platform sites with a public
/products.json catalogue, e.g. XForce, BC Racing, Alu-Cab). GT Street products found by that entry's "query" are
matched on the exact SKU (and, where "match_title" is true, on the exact title), priced at the supplier's price minus
"price_offset" and marked Sold out when the supplier is. Turn one off with "enabled": false or a repo variable named
after its id (e.g. BCRACING=0). ONLY=xforce runs just that supplier (and skips CNC) for a quick test.

Credentials (GitHub Actions secrets, never in code):
  SHOPIFY_STORE          e.g. srbc11-w2.myshopify.com
  SHOPIFY_ADMIN_TOKEN    Admin API access token (shpat_...), or instead:
  SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET  for apps that use the client credentials grant.
"""
import uuid, os, re, json, time, gzip, zlib, html, sys, datetime, concurrent.futures as cf
import urllib.request, urllib.parse, urllib.error, urllib.parse
from norm import norm

API_VERSION = os.environ.get("SHOPIFY_API_VERSION", "2026-10")
STORE = re.sub(r"^https?://", "", os.environ.get("SHOPIFY_STORE", "srbc11-w2.myshopify.com").strip()).strip("/")
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
PRICE_OFFSET = float(os.environ.get("PRICE_OFFSET", "1"))
MIN_PRICE = float(os.environ.get("MIN_PRICE", "10"))
CNC_SET_SKU = os.environ.get("CNC_SET_SKU", "1") == "1"
# Stock model: every synced variant is tracked in Shopify. Out of stock at the supplier = 0 available (Sold out).
# In stock at the supplier = STOCK_QTY available. Suppliers publish availability, not counts, so STOCK_QTY is a
try:  # variants whose stock the dealer portal step has just set (written by portals.py earlier in the same job)
    PORTAL_IDS = set(json.load(open("portals_ids.json")))
except Exception:
    PORTAL_IDS = set()
# stand-in meaning "available from the supplier". Products tagged OWN_STOCK_TAG hold GT Street's own counted stock
# and are never given supplier quantities.
STOCK_QTY = int(os.environ.get("STOCK_QTY", "20"))
OWN_STOCK_TAG = os.environ.get("OWN_STOCK_TAG", "own-stock").lower()
ADD_NEW_SIZES = os.environ.get("ADD_NEW_SIZES", "1") == "1"  # create sizes CNC sells that GT Street doesn't list yet
NEW_VARIANT_LIMIT = int(os.environ.get("NEW_VARIANT_LIMIT", "1500"))  # per run; the rest are added next run
BIG_DROP = float(os.environ.get("BIG_DROP", "0.20"))  # drops bigger than this are applied, and highlighted in the email
CNC_DELAY = float(os.environ.get("CNC_DELAY", "0.5"))
CNC_WORKERS = int(os.environ.get("CNC_WORKERS", "4"))
VENDORS = ("GT Form", "JSR", "Black Rock")
BRAND_PREFIX = ("gt-form", "jsr", "black-rock")
# CNC's firewall rejects any request whose name does not start "Mozilla/5.0". CNC confirmed by phone on 10/12/2026 that
# GT Street may use this checker but could not change its firewall, so the name keeps that prefix and still says who we are.
UA = "Mozilla/5.0 (compatible; GTStreetStockSync/1.0; +https://gtstreet.au; sales@gtstreet.au)"

# GT Street title (normalised) -> CNC range name (normalised), where the two name the same wheel differently.
ALIAS = {
    "gt form gfs4 silver machined face": ["gt form gfs4 silver machined"],
    "gt form gfs5 silver machined face": ["gt form gfs5 silver machined"],
    "gt form gfs8 silver machined": ["gt form gfs8 silver machined face"],
    "jsr st21 silver machined lip": ["jsr st21 silver machined"],
    "black rock vortex satin gunmetal grey": ["black rock vortex gunmetal grey"],
    "black rock duty gloss black machined": ["black rock duty black machined face"],
    "black rock cargo gloss black machined": ["black rock cargo black machined face"],
    "black rock rambler gunmetal grey black ring": ["black rock rambler gunmetal grey black ring", "black rock rambler dark grey black ring"],
    "black rock rambler silver machined": ["black rock rambler silver machined", "black rock rambler silver machined face"],
    "jsr st23 gloss black": ["jsr st23 gloss black", "jsr st23 satin black"],
}

SIZE_RE = re.compile(r"^(\d{2})x(\d{1,2})$")


# ---------------------------------------------------------------- HTTP helpers
def fresh(url):
    """Add a unique query value so no website cache, CDN or proxy can hand back an old copy of the page."""
    return url + ("&" if "?" in url else "?") + f"_gt={time.time_ns()}"

def http(url, data=None, headers=None, timeout=60, retries=3):
    h = {"User-Agent": UA, "Accept-Encoding": "gzip", "Cache-Control": "no-cache, no-store, max-age=0", "Pragma": "no-cache"}
    h.update(headers or {})
    for attempt in range(retries):
        try:
            req = urllib.request.Request(fresh(url) if data is None else url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return r.status, body.decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(5 * (attempt + 1)); continue
            try:
                eb = e.read()
                if e.headers.get("Content-Encoding") == "gzip":
                    eb = gzip.decompress(eb)
                return e.code, eb.decode("utf-8", "ignore")
            except Exception:
                return e.code, ""
        except Exception:
            if attempt < retries - 1:
                time.sleep(5 * (attempt + 1)); continue
            return 0, ""
    return 0, ""


# ---------------------------------------------------------------- Shopify
_TOKEN = None
def token():
    global _TOKEN
    if _TOKEN: return _TOKEN
    t = os.environ.get("SHOPIFY_ADMIN_TOKEN")
    if t:
        _TOKEN = t; return t
    cid, sec = os.environ.get("SHOPIFY_CLIENT_ID"), os.environ.get("SHOPIFY_CLIENT_SECRET")
    if not (cid and sec):
        sys.exit("No Shopify credentials: set SHOPIFY_ADMIN_TOKEN, or SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET")
    body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": cid.strip(), "client_secret": sec.strip()}).encode()
    st, txt = http(f"https://{STORE}/admin/oauth/access_token", data=body,
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
    if st != 200:
        # Shopify's error body names the cause (invalid_client, app not installed, etc). It never contains the secret.
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", txt))
        m = re.search(r"Oauth error \S+", plain) or re.search(r'"error[^}]*', txt)
        sys.exit(f"Could not get a Shopify access token from {STORE} (HTTP {st}): {m.group(0).strip() if m else txt[:200]}")
    _TOKEN = json.loads(txt)["access_token"]; return _TOKEN

def gql(query, variables=None):
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    for attempt in range(6):
        st, txt = http(f"https://{STORE}/admin/api/{API_VERSION}/graphql.json", data=body,
                       headers={"Content-Type": "application/json", "X-Shopify-Access-Token": token()})
        if st != 200:
            raise RuntimeError(f"Shopify HTTP {st}")
        d = json.loads(txt)
        errs = d.get("errors")
        if errs and any("THROTTLED" in json.dumps(e) for e in errs):
            time.sleep(4 * (attempt + 1)); continue
        if errs:
            raise RuntimeError(json.dumps(errs)[:500])
        cost = d.get("extensions", {}).get("cost", {}).get("throttleStatus", {})
        if cost and cost.get("currentlyAvailable", 1000) < 200:
            time.sleep(2)
        return d["data"]
    raise RuntimeError("Shopify throttled too long")

PRODUCTS_Q = """
query($cursor:String,$q:String!){ products(first:50, after:$cursor, query:$q){
  pageInfo{hasNextPage endCursor}
  nodes{ id title handle vendor status tags featuredMedia{ preview{ image{ url } } }
    variants(first:250){ pageInfo{hasNextPage endCursor} nodes{ id sku price inventoryQuantity inventoryPolicy selectedOptions{name value}
      inventoryItem{ id tracked } disc: metafield(namespace:"gt", key:"discontinued"){ id value } } } } } }"""
MORE_VARIANTS_Q = """
query($id:ID!,$cursor:String){ product(id:$id){ variants(first:250, after:$cursor){ pageInfo{hasNextPage endCursor}
  nodes{ id sku price inventoryQuantity inventoryPolicy selectedOptions{name value} inventoryItem{ id tracked } disc: metafield(namespace:"gt", key:"discontinued"){ id value } } } } }"""

def shopify_products(search=None):
    q = search or "(" + " OR ".join(f'vendor:"{v}"' for v in VENDORS) + ")"
    out, cursor = [], None
    while True:
        d = gql(PRODUCTS_Q, {"cursor": cursor, "q": f"{q} AND (status:active OR status:draft)"})["products"]
        for p in d["nodes"]:
            vs = p["variants"]["nodes"]; vinfo = p["variants"]["pageInfo"]
            while vinfo["hasNextPage"]:
                more = gql(MORE_VARIANTS_Q, {"id": p["id"], "cursor": vinfo["endCursor"]})["product"]["variants"]
                vs += more["nodes"]; vinfo = more["pageInfo"]
            img = ((((p.get("featuredMedia") or {}).get("preview") or {}).get("image")) or {}).get("url", "")
            out.append({"id": p["id"], "title": p["title"], "handle": p["handle"], "status": p["status"], "tags": p.get("tags", []), "image": img, "variants": [
                {"id": v["id"], "sku": (v.get("sku") or "").strip(), "price": float(v["price"]), "qty": v.get("inventoryQuantity"), "disc": ((v.get("disc") or {}).get("id")), "policy": v["inventoryPolicy"],
                 "tracked": v["inventoryItem"]["tracked"], "item": v["inventoryItem"]["id"],
                 "opts": {o["name"]: o["value"] for o in v["selectedOptions"]}} for v in vs]})
        if not d["pageInfo"]["hasNextPage"]: break
        cursor = d["pageInfo"]["endCursor"]
    return out

def storefront_products(all_vendors=False):
    """Testing only: public products.json, no inventory data, ids are numeric."""
    out, page = [], 1
    while True:
        st, txt = http(f"https://gtstreet.au/products.json?limit=250&page={page}")
        ps = json.loads(txt)["products"] if st == 200 else []
        if not ps: break
        for p in ps:
            if not all_vendors and p["vendor"] not in VENDORS: continue
            names = [o["name"] for o in p["options"]]
            out.append({"id": p["id"], "title": p["title"], "handle": p["handle"], "status": "ACTIVE", "tags": p.get("tags", []), "variants": [
                {"id": v["id"], "sku": (v.get("sku") or "").strip(), "price": float(v["price"]), "qty": v.get("inventoryQuantity"), "disc": ((v.get("disc") or {}).get("id")), "policy": None, "tracked": None, "item": None,
                 "opts": {names[i]: v[f"option{i+1}"] for i in range(len(names))}} for v in p["variants"]]})
        page += 1
    return out


# ---------------------------------------------------------------- CNC
CNC_LASTMOD = {}  # url -> lastmod from CNC's sitemap, filled by cnc_index()

def cnc_index():
    """All CNC wheel pages for the three brands: {(range, size, pcd): url}."""
    idx = {}
    for i in ["", "2", "3", "4", "5", "6", "7", "8", "9"]:
        st, txt = http(f"https://cncwheels.com.au/product-sitemap{i}.xml")
        if st != 200 or "<urlset" not in txt: continue
        for m in re.finditer(r"<loc>(https://cncwheels\.com\.au/shop/[^<]+)</loc>(?:\s*<lastmod>([^<]+)</lastmod>)?", txt):
            loc = m.group(1)
            if m.group(2): CNC_LASTMOD[loc] = m.group(2)
            parts = loc.rstrip("/").split("/")
            slug = parts[-1]
            if parts[-2] == "wheel-tyre-packages" or "package" in slug or not slug.startswith(BRAND_PREFIX): continue
            toks = slug.split("-")
            k = next((j for j, t in enumerate(toks) if SIZE_RE.match(t)), None)
            if k is None: continue
            d, w = SIZE_RE.match(toks[k]).groups()
            rest = toks[k + 1:]
            if len(rest) > 1 and rest[0].isdigit() and len(rest[0]) <= 2 and re.match(r"^\d+x\d+$", rest[1]):  # 8-5 -> 8.5, 8-25 -> 8.25
                w += "." + rest[0]; rest = rest[1:]
            if not rest or not re.match(r"^\d+x\d+$", rest[0]): continue
            pcd = rest[0]
            if len(rest) > 1 and rest[1].isdigit() and len(rest[1]) == 1: pcd += "." + rest[1]
            idx[(norm(" ".join(toks[:k])), f"{d}x{w}", pcd)] = loc
    return idx

CNC_PARSER_VERSION = 4

def _money(x):
    try:
        return float(x.replace(",", ""))
    except Exception:
        return None

def cnc_price(t):
    """The price CNC is actually selling this wheel for, per wheel, or (None, reason).

    Two independent readings must agree, otherwise the page is skipped and the variant is left unchanged:
      1. the price shown in the product summary under the title (the <ins> sale price if the wheel is on sale,
         otherwise the single price), and
      2. WooCommerce's own structured data: the offer's PriceSpecification price (not the ListPrice).
    CNC pages also carry a second, stale "Schema Pro" block with an out of date price (e.g. $425 when the wheel
    sells for $460). Version 1 of this parser read that block, which priced wheels too low. It is never used.
    """
    shown = None
    m = re.search(r'class="product_title entry-title".*?<p class="price">(.*?)</p>', t, re.S)
    if m:
        block = m.group(1)
        ins = re.search(r"<ins[^>]*>(.*?)</ins>", block, re.S)
        part = ins.group(1) if ins else block
        amts = re.findall(r"woocommerce-Price-amount amount\"><bdi>.*?</span>\s*([\d,]+(?:\.\d+)?)", part, re.S)
        if len(amts) == 1 or (ins and amts):
            shown = _money(amts[0])
    if shown is None:
        m = re.search(r"Current price is:\s*\$([\d,]+(?:\.\d+)?)", t)
        if m: shown = _money(m.group(1))
    struct = None
    m = re.search(r'"@type":"PriceSpecification","price":"([\d.]+)"', t)
    if m: struct = _money(m.group(1))
    # Rule: whatever price CNC's page shows customers, less $1. The structured figure is only recorded when it differs.
    if shown is None: return None, f"no price shown on the page (structured data says {struct})", ""
    if m and sale_hold("cnc"):
        was = _del_amount(m.group(1))
        if was and was > shown: shown = was  # sale window closing: follow the was price
    note = f"structured data says {struct}, page shows {shown}; used the page" if struct is not None and abs(shown - struct) > 0.5 else ""
    return shown, "", note

def cnc_page(url):
    st, t = http(url)
    time.sleep(CNC_DELAY)
    if st != 200 or not t: return {"ok": False, "status": st}
    price, why, note = cnc_price(t)
    attrs = {}
    tab = re.search(r"woocommerce-product-attributes(.*?)</table>", t, re.S)
    if tab:
        for a, b in re.findall(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", tab.group(1), re.S):
            attrs[re.sub("<[^>]+>", "", a).strip().lower()] = html.unescape(re.sub("<[^>]+>", "", b)).strip()
    stock = re.findall(r'class="stock[^"]*">([^<]*)', t)
    stock = stock[0].strip() if stock else ""
    # Stock is read twice as well: the stock line shown on the page and WooCommerce's structured availability.
    avail = re.search(r'"availability":"https:\\?/\\?/schema\.org\\?/(\w+)"', t)
    avail = avail.group(1) if avail else ""
    shown_out = stock.lower() == "out of stock"
    struct_out = avail == "OutOfStock" if avail else None
    if price is not None and struct_out is not None and shown_out != struct_out:
        price, why, note = None, f"stock readings disagree (page says '{stock or 'in stock'}', structured data says {avail})", ""
    offsets = [o.strip().replace(" ", "") for o in attrs.get("offset", "").split(",") if o.strip()]
    offsets = [("+" + o) if re.match(r"^\d", o) else o for o in offsets]
    msku = re.search(r'class="sku">\s*([^<\s][^<]*?)\s*<', t)
    return {"ok": price is not None, "price": price, "why": why, "note": note, "v": CNC_PARSER_VERSION,
            "out": shown_out, "sku": msku.group(1).strip() if msku else "",
            "backorder": "back-order" in stock.lower() or "backorder" in stock.lower(), "offsets": offsets}


CNC_FULL = os.environ.get("CNC_FULL", "0") == "1"  # read every product page (offsets, part numbers, new sizes); the default reads CNC's shop listing

def _del_amount(block):
    d = re.search(r"<del[^>]*>(.*?)</del>", block, re.S)
    a = re.findall(r"woocommerce-Price-amount amount\"><bdi>.*?</span>\s*([\d,]+(?:\.\d+)?)", d.group(1), re.S) if d else []
    return _money(a[0]) if len(a) == 1 else None


def _card_price(block):
    ins = re.search(r"<ins[^>]*>(.*?)</ins>", block, re.S)
    part = ins.group(1) if ins else block
    amts = re.findall(r"woocommerce-Price-amount amount\"><bdi>.*?</span>\s*([\d,]+(?:\.\d+)?)", part, re.S)
    price = _money(amts[0]) if (len(amts) == 1 or (ins and amts)) else None
    if price is not None and ins and sale_hold("cnc"):
        was = _del_amount(block)
        if was and was > price: price = was  # sale window closing: follow the was price
    return price

def cnc_cards(t):
    """Product cards on one CNC shop listing page: [(url, price, state)] where state is in, out or backorder."""
    out = []
    for c in re.split(r'(?=<div class="product-grid-item)', t)[1:]:
        m = re.search(r'class="product-title"><a href="([^"]+)"', c)
        cls = re.match(r'<div class="([^"]*)"', c).group(1)
        pr = re.search(r'<span class="price">(.*?)</span>\s*(?:<p class="instockc">|<p|\n)', c, re.S)
        if not m: continue
        state = "out" if "outofstock" in cls else "backorder" if "onbackorder" in cls else "in"
        out.append((m.group(1), _card_price(pr.group(1)) if pr else None, state))
    return out

def cnc_listing():
    """Every product CNC sells, price and stock, from its shop listing (about 280 pages instead of 4,000+ product pages).
    Returns {url: page dict in the same shape cnc_page gives}, or None if the listing looks incomplete."""
    st, t = http("https://cncwheels.com.au/shop/")
    m = re.search(r"of ([\d,]+) results", t or "")
    if st != 200 or not m: return None
    total = int(m.group(1).replace(",", "")); n = -(-total // 24)
    if total < 5000: return None
    def one(i):
        time.sleep(CNC_DELAY)
        st_, tx = http(f"https://cncwheels.com.au/shop/page/{i}/") if i > 1 else (st, t)
        return cnc_cards(tx) if st_ == 200 and tx else []
    pages = {}
    with cf.ThreadPoolExecutor(CNC_WORKERS) as ex:
        for cards in ex.map(one, range(1, n + 1)):
            for u, price, state in cards:
                pages[u] = {"ok": price is not None, "price": price, "why": "" if price is not None else "no price in the shop listing",
                            "note": "", "v": CNC_PARSER_VERSION, "out": state == "out", "sku": "", "backorder": state == "backorder", "offsets": []}
    return pages if len(pages) >= 0.97 * total else None

def cnc_newest(pages=10):
    """The newest products on CNC's shop (the listing is sorted by latest): [(url, price, state)], newest first."""
    out = []
    for i in range(1, pages + 1):
        st, t = http("https://cncwheels.com.au/shop/" if i == 1 else f"https://cncwheels.com.au/shop/page/{i}/")
        if st != 200 or not t: break
        out += cnc_cards(t); time.sleep(CNC_DELAY)
    return out

def new_cnc_ranges(products, idx):
    """Wheel ranges among CNC's 240 newest products (our three brands) that GT Street does not list at all.
    Reported, never created automatically: a new range needs images, a description and a review first."""
    ours = {x for p in products for x in ALIAS.get(norm(p["title"]), [norm(p["title"])])}
    rng_of = {u: k[0] for k, u in idx.items()}
    newest = cnc_newest()
    by_range = {}
    for k, u in idx.items(): by_range.setdefault(k[0], []).append(u)
    price_of = {u: pr for u, pr, _ in newest}
    out, seen = [], set()
    for u, pr, state in newest:
        r = rng_of.get(u)
        if not r or r in ours or r in seen: continue
        seen.add(r)
        ps = [price_of[x] for x in by_range[r] if price_of.get(x)]
        out.append({"name": r.title(), "range": r, "sizes": len(by_range[r]), "from": min(ps) if ps else None, "url": u})
    not_listed = sum(1 for r in by_range if r not in ours)
    return out, not_listed

def cnc_fast_pages(urls):
    """Page results for the urls we need, from the shop listing, cross-checked against 40 real product pages.
    Returns (pages, note); pages is None when the listing cannot be trusted and every page must be read instead."""
    lst = cnc_listing()
    if lst is None: return None, "CNC shop listing looked incomplete"
    pages = {u: lst[u] for u in urls if u in lst}
    missing = [u for u in urls if u not in lst]
    if len(missing) > max(50, 0.03 * len(urls)): return None, f"{len(missing)} of {len(urls)} wanted pages are not in the shop listing"
    with cf.ThreadPoolExecutor(CNC_WORKERS) as ex:
        for u, res in zip(missing, ex.map(cnc_page, missing)): pages[u] = res
        sample = [u for u in urls[::max(1, len(urls) // 40)][:40] if u in lst]
        bad = []
        for u, res in zip(sample, ex.map(cnc_page, sample)):
            a, b = lst[u], res
            if not (b["ok"] and a["ok"] and a["price"] == b["price"] and a["out"] == b["out"] and a["backorder"] == b["backorder"]):
                bad.append(u)
    if len(bad) > 2: return None, f"shop listing disagreed with {len(bad)} of {len(sample)} product pages"
    return pages, f"{len(urls) - len(missing)} from the shop listing, {len(missing)} read individually, {len(sample) - len(bad)} of {len(sample)} cross-checked"

# ---------------------------------------------------------------- Shopify-platform suppliers
# Many supplier and distributor websites run on Shopify and publish their catalogue at /products.json.
# Each one is a single entry in suppliers.json, so adding a supplier is a config change, not new code.
TITLE_STOP = {"system", "exhaust", "with", "and", "the", "for", "inch", "in", "to", "of"}

def title_key(title, brand=""):
    """Order-free word set of a title, ignoring the brand name and filler words."""
    s = title.lower().replace('"', " inch ").replace("&", " ")
    s = re.sub(r"(\d)\.(\d)", r"\1p\2", s)
    stop = TITLE_STOP | set(re.findall(r"[a-z0-9]+", brand.lower()))
    return frozenset(t for t in re.findall(r"[a-z0-9]+", s) if t not in stop)

def clean_sku(x):
    return (x or "").strip().strip("[]").strip()

def sku_norm(x, prefix=""):
    """Compare part numbers ignoring case, spaces and punctuation, and an optional prefix used only here (e.g. HR-)."""
    x = (x or "").strip().upper()
    if prefix and x.startswith(prefix.upper()): x = x[len(prefix):]
    return re.sub(r"[^A-Z0-9]", "", x)

def wheel_key(title, size, pcd, off):
    """Wheel name, size, PCD and offset in one comparable form, for suppliers whose part numbers we do not hold yet.
    'Lenso CARTEL Wheel Dirty Bronze', '18x9', '6/139.7', '18p' and 'Lenso Cartel Wheel Dirty Bronze', '18x9', '6x139.7', '+18' agree."""
    t = re.sub(r"\(.*?\)", "", (title or "").lower()).replace("d1r-evo", "d-1r evo")
    t = re.sub(r"[^a-z0-9]", "", t)
    s = re.sub(r"[^0-9x.]", "", (size or "").lower())
    pl = (pcd or "").lower()
    fmt = lambda x: str(float(x)).rstrip("0").rstrip(".")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", re.sub(r"\(.*?\)", "", pl))]
    circles, holes = [x for x in nums if x >= 90], [x for x in nums if x < 90]
    if "blank" in pl or "undrilled" in pl:
        p = "blank"
    elif len(circles) >= 2 and holes:  # dual drilled: Lenso '10/100-114.3' = our '5x100 / 5x114.3'
        studs = holes[0] / 2 if len(holes) == 1 and holes[0] >= 8 else holes[0]
        p = f"{fmt(studs)}x" + "-".join(fmt(c) for c in sorted(circles))
    else:
        p = "x".join(fmt(x) for x in nums[:2])
    tag = re.sub(r"[^a-z]", "", "".join(re.findall(r"\((.*?)\)", pl)))  # 'ULTRA DISH' / 'Big Brake' keep sizes apart
    if tag and p != "blank": p += "-" + tag
    m = re.fullmatch(r"(-?)(\d+(?:\.\d+)?)([pn]?)", (off or "").strip().lower().replace("+", ""))
    if not (t and s and p and m): return None
    n = float(m.group(2))
    return ("wheel", t, s, p, -n if (m.group(1) or m.group(3) == "n") else n)

def sitemap_supplier_catalogue(cfg, wanted):
    """For a supplier with no catalogue feed (Scuderia Autoart, Magento): find our part numbers in its product sitemap,
    whose URLs end in the part number, and read the price from each matching product page. Only pages for part numbers
    we sell are opened. Returns the same shape as shopify_supplier_catalogue. Price only: stock is not taken."""
    st, xml = http(cfg["store"].rstrip("/") + cfg["sitemap"], timeout=120)
    if st != 200 or not xml: return None, None
    urls = [u for u in re.findall(r"<loc>([^<]+)", xml) if cfg.get("url_filter", "") in u.lower()]
    tails = [(re.sub(r"[^A-Z0-9]", "", u.rsplit("/", 1)[-1].upper()), u) for u in urls]
    picks = {}
    for w in wanted:
        hits = [u for tail, u in tails if len(w) >= 5 and tail.endswith(w)]
        if len(hits) == 1: picks[w] = hits[0]  # an ambiguous or missing part number is left alone
    def read(item):
        w, u = item
        st_, page = http(u)
        m = re.search(r'"price"\s*:\s*"?([0-9]+(?:\.[0-9]+)?)', page or "") if st_ == 200 else None
        return w, u, float(m.group(1)) if m else None
    by_sku = {}
    with cf.ThreadPoolExecutor(3) as ex:
        for w, u, price in ex.map(read, sorted(picks.items())):
            if price and price > 0: by_sku[w] = (price, True, None, u.rsplit("/", 1)[-1], None)
    return by_sku, {}

SALE_STATS = {}  # supplier id -> {"catalogue", "on_sale", "sale_pct"}: items the supplier shows with a was price

SALE_WINDOWS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sale_windows.json")


def _windows(sid):
    try:
        wins = json.load(open(SALE_WINDOWS_FILE)).get("windows", [])
    except (OSError, ValueError):
        return []
    return [w for w in wins if w.get("supplier") in (sid, "all")]


def _d(w, key):
    try:
        return datetime.date.fromisoformat(w[key])
    except (KeyError, ValueError, TypeError):
        return None


def sale_hold(sid, today=None):
    """True once our copy of a supplier sale must stop. A supplier can refuse sale pricing on stock bought after its promotion
    ends, so we finish a day earlier than the supplier (buffer_days, default 1): from the supplier's end date, 00:00 Sydney,
    prices follow the supplier's was (compare at) price instead of the sale price. Dates live in sale_windows.json."""
    today = today or _syd.date()
    for w in _windows(sid):
        end = _d(w, "ends")
        if end and end - datetime.timedelta(days=int(w.get("buffer_days", 1))) < today <= end + datetime.timedelta(days=int(w.get("keep_days", 14))):
            return True
    return False


def sale_early(sid, price, title="", today=None):
    """Price with our early start applied. We open our sale a day before the supplier's (lead_days, default 1), because stock
    bought the next day gets the supplier's sale price. The supplier's price is not reduced yet, so the window must give the
    percentage; "only" limits it to titles containing any of the listed words. Once the supplier's sale is live, its own
    price is used as it is."""
    today = today or _syd.date()
    for w in _windows(sid):
        st, pct = _d(w, "starts"), w.get("percent")
        if not st or not pct:
            continue
        if st - datetime.timedelta(days=int(w.get("lead_days", 1))) <= today < st:
            only = [x.lower() for x in w.get("only", [])]
            if not only or any(x in title.lower() for x in only):
                return round(price * (1 - float(pct) / 100), 2)
    return price


def shopify_supplier_catalogue(cfg):
    """{SKU: rec} and {title key: rec} where rec = (price, available, sku, handle, variant id). Ambiguous titles are dropped."""
    store, brand = cfg["store"].rstrip("/"), cfg.get("brand", "")
    by_sku, by_title, seen, page = {}, {}, {}, 1
    total, cuts, held = 0, [], 0
    hold = sale_hold(cfg["id"])
    while page < 200:
        st, txt = http(f"{store}{cfg.get('catalogue_path', '/products.json')}?limit=250&page={page}")
        if st != 200:
            if page == 1: return None, None
            break
        ps = json.loads(txt).get("products", [])
        if not ps: break
        for p in ps:
            for v in p["variants"]:
                total += 1
                was = 0.0
                try:
                    was, now_ = float(v.get("compare_at_price") or 0), float(v["price"])
                    if was > now_ > 0: cuts.append(round((1 - now_ / was) * 100))
                except (TypeError, ValueError): pass
                px = float(v["price"])
                if (hold or cfg.get("ignore_sales")) and was > px > 0:
                    # sale window closing, or a price check source whose own sales we never follow: use the was price
                    px, held = was, held + 1
                rec = (px, bool(v.get("available", True)), clean_sku(v.get("sku")), p["handle"], v["id"])
                if rec[2]: by_sku[sku_norm(rec[2], cfg.get("supplier_sku_prefix", ""))] = rec  # e.g. Revzone writes Bilstein part numbers as BIL24277969
                if cfg.get("match_wheel_options"):  # also sizes the supplier lists without a part number
                    parts = [a.strip() for a in (v.get("title") or "").split(" / ")]
                    wk = wheel_key(p["title"], *parts) if len(parts) == 3 else None
                    if wk: seen[wk] = seen.get(wk, 0) + 1; by_title[wk] = rec
            if len(p["variants"]) == 1:
                k = title_key(p["title"], brand)
                seen[k] = seen.get(k, 0) + 1
                by_title[k] = ((lambda a, b: b if hold and b > a > 0 else a)(float(p["variants"][0]["price"]), float(p["variants"][0].get("compare_at_price") or 0)), bool(p["variants"][0].get("available", True)),
                               clean_sku(p["variants"][0].get("sku")), p["handle"], p["variants"][0]["id"])
        page += 1; time.sleep(float(cfg.get("delay", 1.0)))
    SALE_STATS[cfg["id"]] = {"catalogue": total, "on_sale": len(cuts), "sale_pct": sorted(cuts)[len(cuts) // 2] if cuts else 0, "sale_held": held}
    return by_sku, {k: v for k, v in by_title.items() if seen[k] == 1}

_T0 = time.time()
STOCK_FULL = os.environ.get("STOCK_FULL", "0") == "1" or CNC_FULL  # read every supplier product page for stock this run
_syd = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=10)
STOCK_BUCKET = (_syd.toordinal() * 2 + (1 if _syd.hour >= 11 else 0)) % 3  # which third of the unchanged pages is re-read this update
LOW_QTY = int(os.environ.get("LOW_QTY", "5"))  # at or below this the supplier's item is shown as Low stock (Alu-Cab uses 5)

def supplier_page_stock(store, handle):
    """{variant id: (quantity, policy)} as published on the supplier's own product page (their theme embeds it)."""
    st, t = http(f"{store}/products/{handle}")
    if st != 200 or not t: return {}
    t = t.replace('\\"', '"')
    out = {}
    for m in re.finditer(r'"id"\s*:\s*(\d{10,})((?:(?!"id"\s*:\s*\d{10,}).){0,4000}?)"inventory_quantity"\s*:\s*(-?\d+)', t, re.S):
        vid, mid, qty = int(m.group(1)), m.group(2), int(m.group(3))
        pol = re.search(r'"inventory_policy"\s*:\s*"(\w+)"', mid + t[m.end():m.end() + 200])
        out.setdefault(vid, (qty, pol.group(1) if pol else ""))
    return out

def stock_state(available, qty, policy):
    """The supplier's own state: ("in"|"low"|"backorder"|"out", qty), or None if the two readings disagree."""
    if qty is None: return None
    if not available:
        return ("out", 0) if qty <= 0 and policy != "continue" else None
    if qty > LOW_QTY: return ("in", qty)
    if qty > 0: return ("low", qty)
    if policy == "continue": return ("backorder", 0)
    return ("in", qty)  # sellable with no tracked quantity: the supplier shows it as available

def our_state(v):
    if v["tracked"] is not True: return "in"
    q = v.get("qty") or 0
    if q <= 0: return "backorder" if v["policy"] == "CONTINUE" else "out"
    return "low" if q <= LOW_QTY else "in"

STATE_LABEL = {"in": "In stock", "low": "Low stock", "backorder": "Back order", "out": "Out of stock"}

NOT_DUE = {}  # supplier name -> next due date, for suppliers that run every few days

def load_suppliers():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suppliers.json")
    with open(path) as f:
        cfg = json.load(f)
    only = {x.strip().lower() for x in os.environ.get("ONLY", "").split(",") if x.strip()}
    out = []
    for c in cfg:
        on = os.environ.get(c["id"].upper().replace("-", "_"), "1" if c.get("enabled", True) else "0") == "1"
        if only and only != {"suppliers"}: on = c["id"].lower() in only  # "suppliers" = every enabled supplier, no CNC
        # Slow suppliers can run less often: "every_days": 2 = the morning update every second day (Sydney date), plus
        # the weekly full sweep. A supplier named in ONLY always runs.
        n = int(c.get("every_days", 1))
        if on and n > 1 and not only and os.environ.get("CNC_FULL") != "1" and not (_syd.toordinal() % n == 0 and _syd.hour < 11):
            nxt = _syd.date() + datetime.timedelta(days=(n - _syd.toordinal() % n) % n or n)
            NOT_DUE[c["name"]] = nxt.strftime("%d/%m"); on = False
        if on: out.append(c)
    return out

# ---------------------------------------------------------------- main
def main():
    started = datetime.datetime.now(datetime.timezone.utc)
    source = os.environ.get("SOURCE", "admin")
    if source == "admin":
        granted = {x["handle"] for x in gql("{ currentAppInstallation { accessScopes { handle } } }")["currentAppInstallation"]["accessScopes"]}
        need = {"write_products", "write_inventory", "read_locations"}
        if not need <= granted:
            sys.exit("The Shopify app is missing permissions: " + ", ".join(sorted(need - granted)) +
                     ". Release an app version with these scopes in the Dev Dashboard, then approve the update on the store. Granted now: " +
                     (", ".join(sorted(granted)) or "none"))
    products = shopify_products() if source == "admin" else storefront_products()
    if os.environ.get("LIMIT_PRODUCTS"):
        sk = int(os.environ.get("SKIP_PRODUCTS", "0")); products = products[sk:sk + int(os.environ["LIMIT_PRODUCTS"])]
    run_cnc = os.environ.get("CNC", "1") == "1" and (not os.environ.get("ONLY") or "cnc" in os.environ["ONLY"].lower())
    if not run_cnc: products = []
    idx = cnc_index() if run_cnc else {}
    ranges = {k[0] for k in idx}
    cnc_blocked = run_cnc and len(idx) < 3000  # CNC's sitemaps refused or empty: nothing can be matched this run
    report = {"started": started.isoformat(), "dry_run": DRY_RUN, "products": len(products), "cnc_pages_known": len(idx),
              "unmatched_products": [], "unmatched_variants": [], "missing_offsets": [], "held": [],
              "price_changes": [], "sold_out": [], "back_in_stock": [], "errors": []}

    if run_cnc and products and len(idx) >= 3000:
        try:
            report["new_on_cnc"], report["cnc_ranges_not_listed"] = new_cnc_ranges(products, idx)
            if (CREATE_NEW_PRODUCTS or DRY_RUN) and source == "admin":
                load_new_ranges(report, report["new_on_cnc"], idx, {p["title"].lower() for p in products})
            else:
                for e in report["new_on_cnc"]: e["status"] = "found; loading new ranges is switched off"
        except Exception as e:
            report["errors"].append(f"New product check on CNC failed: {e}")

    plan = []  # (product, variant, url)
    for p in products:
        k = norm(p["title"])
        keys = ALIAS.get(k, [k])
        if not any(x in ranges for x in keys):
            report["unmatched_products"].append(p["title"]); continue
        for v in p["variants"]:
            size, pcd, off = v["opts"].get("Rim Size"), v["opts"].get("PCD"), v["opts"].get("Offset")
            url = next((idx[(x, size, pcd)] for x in keys if (x, size, pcd) in idx), None)
            if not url:
                report["unmatched_variants"].append(f"{p['title']} {size} {pcd} {off}"); continue
            plan.append((p, v, url))

    # New sizes: CNC pages for a wheel range GT Street sells, in a size and PCD GT Street doesn't list yet.
    # Only for products with the standard Rim Size / PCD / Offset options, and only when exactly one GT Street
    # product matches the CNC range (never guess between two listings).
    additions = []  # (product, size, pcd, url)
    owner = {}
    for p in products:
        if not p["variants"] or set(p["variants"][0]["opts"]) != {"Rim Size", "PCD", "Offset"}: continue
        k = norm(p["title"])
        for x in ALIAS.get(k, [k]):
            if x in ranges: owner.setdefault(x, []).append(p)
    if ADD_NEW_SIZES:
        have = {p["id"]: {(v["opts"].get("Rim Size"), v["opts"].get("PCD")) for v in p["variants"]} for ps in owner.values() for p in ps}
        for (r, sz, pc), u in sorted(idx.items()):
            ps = owner.get(r, [])
            if len(ps) != 1: continue
            p = ps[0]
            if (sz, pc) in have[p["id"]]: continue
            have[p["id"]].add((sz, pc)); additions.append((p, sz, pc, u))
    urls = sorted({u for _, _, u in plan} | {a[3] for a in additions})
    print(f"{len(products)} products, {len(plan)} variants matched, {len(additions)} new size and PCD pages, reading {len(urls)} CNC pages", flush=True)
    # Every CNC page is read live from cncwheels.com.au on every run. Nothing is reused from earlier runs, and
    # nothing is taken from Google or any other copy of CNC's data.
    pages = {}
    fast = False
    skip_read = False
    if cnc_blocked:
        report["cnc_read_mode"] = f"skipped this run (CNC refused the request: {len(idx)} pages listed)"
        report["cnc_blocked"] = True
        print(report["cnc_read_mode"], flush=True)
    elif not CNC_FULL and urls:
        fp, why = cnc_fast_pages(urls)
        if fp is not None:
            pages, fast = fp, True
            report["cnc_read_mode"] = f"shop listing ({why})"
        else:
            # Back to basics: a normal update never spends three hours reading every page. CNC wheels are left as
            # they are and the next update (or the weekly full sweep) picks them up.
            report["cnc_read_mode"] = f"skipped this run (shop listing not usable: {why})"; print(report["cnc_read_mode"], flush=True)
            pages = {u: {"ok": False, "why": "CNC shop listing not usable this run"} for u in urls}; skip_read = True
    else:
        report["cnc_read_mode"] = "full page read"
    with cf.ThreadPoolExecutor(CNC_WORKERS) as ex:
      if not fast and not skip_read:
        # Spot check first: 40 pages spread across the list. If most fail, CNC is down or hiding prices, so stop in a
        # minute rather than spending three hours finding that out (20 Nov: all 4,177 pages came back without a price).
        probe = urls[::max(1, len(urls) // 40)][:40]
        for u, res in zip(probe, ex.map(cnc_page, probe)):
            pages[u] = res
        if probe and sum(1 for u in probe if not pages[u]["ok"]) / len(probe) > 0.5:
            print("CNC spot check failed on most of 40 pages; skipping the full CNC read", flush=True)
            for u in urls:
                pages.setdefault(u, {"ok": False, "why": "not read: CNC spot check failed"})
        else:
            rest = [u for u in urls if u not in pages]
            for u, res in zip(rest, ex.map(cnc_page, rest)):
                pages[u] = res
    failed = [u for u, r in pages.items() if not r["ok"]]
    report["cnc_pages_read"] = len(urls); report["cnc_pages_failed"] = len(failed)
    report["cnc_skipped_pages"] = [{"url": u, "why": pages[u].get("why") or f"HTTP {pages[u].get('status')}"} for u in failed][:300]
    report["cnc_reading_notes"] = [{"url": u, "note": r["note"]} for u, r in pages.items() if r.get("note")][:300]
    # If CNC is down or blocking, change nothing.
    if urls and len(failed) / len(urls) > 0.2:
        report["errors"].append(f"{len(failed)} of {len(urls)} CNC pages could not be read; CNC products left unchanged.")
        plan = []; additions = []; cnc_healthy = False
    else:
        cnc_healthy = len(idx) >= 3000

    # New variants to create: missing sizes, plus offsets CNC lists for a size we have but GT Street doesn't.
    new_specs = []
    def spec(p, sz, pc, off, u, pg):
        st_ = ("out", 0) if pg["out"] else (("backorder", 0) if pg.get("backorder") else ("in", STOCK_QTY))
        sfx = off.replace("+", "P").replace("-", "M").replace(" ", "")
        price = round(pg["price"] - PRICE_OFFSET, 2)
        return {"p": p, "opts": (sz, pc, off), "url": u, "price": price if price > 0 else pg["price"], "state": st_,
                "sku": f"{pg['sku']}-{sfx}" if pg.get("sku") else ""}
    combos = {}  # product id -> {(size, pcd): (url, {offsets})}
    for p, v, url in plan:
        c = combos.setdefault(p["id"], {}).setdefault((v["opts"].get("Rim Size"), v["opts"].get("PCD")), [url, set(), p])
        c[1].add(v["opts"].get("Offset"))
    if ADD_NEW_SIZES and not fast:  # offsets and new sizes need the full page read (CNC_FULL=1)
        for pid, cs in combos.items():
            for (sz, pc), (u, offs, p) in cs.items():
                pg = pages.get(u, {})
                if not pg.get("ok") or set(p["variants"][0]["opts"]) != {"Rim Size", "PCD", "Offset"}: continue
                rk = next((x for x in ALIAS.get(norm(p["title"]), [norm(p["title"])]) if x in ranges), None)
                if len(owner.get(rk, [])) != 1: continue
                for o in pg["offsets"]:
                    if o not in offs: new_specs.append(spec(p, sz, pc, o, u, pg))
        for p, sz, pc, u in additions:
            pg = pages.get(u, {})
            if not pg.get("ok"):
                report.setdefault("new_sizes_skipped", []).append(f"{p['title']} {sz} {pc}: page unreadable today"); continue
            if not pg["offsets"]:
                report.setdefault("new_sizes_skipped", []).append(f"{p['title']} {sz} {pc}: CNC lists no offset"); continue
            for o in pg["offsets"]: new_specs.append(spec(p, sz, pc, o, u, pg))
    if len(new_specs) > NEW_VARIANT_LIMIT:
        report["new_variants_deferred"] = len(new_specs) - NEW_VARIANT_LIMIT
        new_specs = new_specs[:NEW_VARIANT_LIMIT]

    # Discontinued: a variant that carries a CNC stock code (ITM...) but whose size and PCD is no longer on CNC.
    # Confirmed with CNC's own shop data (search by stock code) before anything is marked.
    matched_ids = {v["id"] for _, v, _ in plan}
    disc = []  # (product, variant, name)
    cands = [(p, v) for p in products for v in p["variants"] if v["id"] not in matched_ids and v["sku"].upper().startswith("ITM")]
    if cands and cnc_healthy:
        def base_of(sku):  # strip only GT Street's offset suffix (-P40, -M12, -P0); CNC codes carry their own dashes
            return re.sub(r"-[PM]\d+(?:\.\d+)?$", "", sku.strip()).upper()
        bases = sorted({base_of(v["sku"]) for _, v in cands})
        def on_cnc(b):
            """True: CNC still sells this exact code. False: CNC's shop has nothing for it. None: can't tell, leave alone."""
            st_, t_ = http(f"https://cncwheels.com.au/wp-json/wc/store/v1/products?search={urllib.parse.quote(b)}")
            if st_ != 200: return None
            try: items = json.loads(t_)
            except Exception: return None
            if any((x.get("sku") or "").upper() == b for x in items): return True
            return False if not items else None
        with cf.ThreadPoolExecutor(CNC_WORKERS) as ex:
            exists = dict(zip(bases, ex.map(on_cnc, bases)))
        for p, v in cands:
            e = exists.get(base_of(v["sku"]))
            name = f"{p['title']} {v['opts'].get('Rim Size')} {v['opts'].get('PCD')} {v['opts'].get('Offset')}"
            if e is False: disc.append((p, v, name))
            elif e is True: report.setdefault("disc_not_confirmed", []).append(f"{name}: still on CNC under a different page")
        if len(disc) > max(20, 0.05 * max(1, len(plan))):
            report["errors"].append(f"{len(disc)} variants looked discontinued at once; nothing marked (safety limit). Check CNC.")
            disc = []
    elif cands:
        report.setdefault("disc_not_confirmed", []).append(f"{len(cands)} variants not checked for discontinuation: CNC's index looked incomplete today")

    sku_set = {}  # variant id -> supplier part number to write
    decisions = []  # (product, variant, display name, source price, source out of stock, offset)
    for p, v, url in plan:
        pg = pages[url]
        if not pg["ok"]: continue
        name = f"{p['title']} {v['opts'].get('Rim Size')} {v['opts'].get('PCD')} {v['opts'].get('Offset')}"
        if pg["offsets"] and v["opts"].get("Offset") not in pg["offsets"]:
            report["missing_offsets"].append(name)
        # CNC's stock code for this size and PCD. One CNC page covers several offsets, so the offset is appended
        # to keep every variant's SKU unique (e.g. 1674-P35). Only blank or placeholder (NYC-...) SKUs are replaced.
        if CNC_SET_SKU and pg.get("sku") and (not v["sku"] or v["sku"].upper().startswith("NYC-")):
            off = (v["opts"].get("Offset") or "").replace("+", "P").replace("-", "M").replace(" ", "")
            new_sku = f"{pg['sku']}-{off}" if off else pg["sku"]
            if new_sku != v["sku"]:
                sku_set[v["id"]] = new_sku
                report.setdefault("sku_changes", []).append({"product": name, "from": v["sku"], "to": new_sku})
        cnc_state = ("out", 0) if pg["out"] else (("backorder", 0) if pg.get("backorder") else ("in", STOCK_QTY))
        decisions.append((p, v, name, sale_early("cnc", pg["price"], p["title"]), cnc_state, PRICE_OFFSET, MIN_PRICE))
        report.setdefault("cnc_applied", []).append({"variant": v["id"], "url": url, "name": name, "state": cnc_state[0],
                                                "own": OWN_STOCK_TAG in [t.lower() for t in p.get("tags", [])]})

    report["cnc_seconds"] = round(time.time() - _T0)
    # Other suppliers with a public Shopify catalogue (suppliers.json).
    report["suppliers"] = {}
    _sups = load_suppliers()
    report["suppliers_not_due"] = dict(NOT_DUE)
    claimed: dict[str, str] = {}  # variant id -> supplier that owns it; a variant matched by two suppliers is written once
    _prev = None
    for cfg in _sups:
        _ts = time.time()
        if _prev: _prev[0]["seconds"] = round(_ts - _prev[1])
        name_ = cfg["name"]
        if cfg.get("type") == "sitemap":
            pre = shopify_products(cfg["query"]) if source == "admin" else []
            by_sku, by_title = sitemap_supplier_catalogue(cfg, {sku_norm(v["sku"], cfg.get("sku_prefix", "")) for p in pre for v in p["variants"] if v["sku"]})
        elif cfg.get("type") == "woo":  # MCA Suspension (WooCommerce Store API), see mca.py
            import mca
            try:
                by_sku, by_title, SALE_STATS[cfg["id"]] = mca.supplier_catalogue(cfg, hold=sale_hold(cfg["id"]))
            except Exception as e:
                print(f"{cfg['name']} catalogue failed: {e}", flush=True); by_sku, by_title = None, None
        else:
            by_sku, by_title = shopify_supplier_catalogue(cfg)
        rep = {"products": 0, "variants_matched": 0, "unmatched": [], "error": None, **SALE_STATS.get(cfg["id"], {})}
        report["suppliers"][name_] = rep
        _prev = (rep, _ts)
        if by_sku is None or len(by_sku) < int(cfg.get("min_catalogue", 50)):
            rep["error"] = f"{name_} catalogue could not be read; {name_} products left unchanged."
            report["errors"].append(rep["error"]); continue
        prods = shopify_products(cfg["query"]) if source == "admin" else []
        rep["products"] = len(prods)
        offset, floor = float(cfg.get("price_offset", PRICE_OFFSET)), float(cfg.get("min_price", 5))
        matched = []
        for p in prods:
            for v in p["variants"]:
                our_sku = v["sku"].rsplit("-", 1)[-1] if v["sku"] and cfg.get("sku_last_segment") else v["sku"]  # LOADED: part number is the last segment
                hit = by_sku.get(sku_norm(our_sku, cfg.get("sku_prefix", ""))) if our_sku else None
                if not hit and cfg.get("match_title") and len(p["variants"]) == 1:
                    hit = by_title.get(title_key(p["title"], cfg.get("brand", "")))
                if not hit and cfg.get("match_wheel_options"):
                    wk = wheel_key(p["title"], v["opts"].get("Rim Size"), v["opts"].get("PCD"), v["opts"].get("Offset"))
                    hit = by_title.get(wk) if wk else None
                if not hit:
                    rep["unmatched"].append(f"{p['title']} ({v['sku'] or 'no SKU'})"); continue
                if cfg.get("max_change") and v["price"] and abs(hit[0] - offset - v["price"]) / v["price"] > float(cfg["max_change"]):
                    # A part number match with a very different price is more likely a different product than a real change.
                    rep.setdefault("held", []).append(f"{p['title']} ({v['sku']}): ours ${v['price']:,.0f}, theirs ${hit[0]:,.0f}"); continue
                if v["id"] in claimed:  # e.g. an XForce product also tagged supplier:justjap: first supplier in suppliers.json wins
                    rep.setdefault("already_claimed", []).append(f"{p['title']} (kept with {claimed[v['id']]})")
                    continue
                claimed[v["id"]] = name_
                rep["variants_matched"] += 1
                matched.append((p, v, hit))
        # Stock: the supplier's product page gives the exact quantity and back order setting, but reading every page
        # took over two hours a run. So a page is read when it matters now (availability differs from ours, or we show
        # it low or on back order), and the rest are re-read in rotation, a third each update. The weekly full sweep
        # (or STOCK_FULL=1) reads them all. Unread products keep their current stock.
        pages = {}
        if cfg.get("use_stock", True) and not cfg.get("stock_from_catalogue"):
            need = set()
            for _, v, h in matched:
                ours = our_state(v)
                if STOCK_FULL or (ours == "out") == bool(h[1]) or ours in ("low", "backorder") or zlib.crc32(h[3].encode()) % 3 == STOCK_BUCKET:
                    need.add(h[3])
            handles = sorted(need)
            rep["pages_read"], rep["pages_carried"] = len(handles), len({h[3] for _, _, h in matched}) - len(handles)
            with cf.ThreadPoolExecutor(int(cfg.get("page_workers", 4))) as ex:
                for hd, res in zip(handles, ex.map(lambda x: supplier_page_stock(cfg["store"].rstrip("/"), x), handles)):
                    pages[hd] = res
        rep["stock_unverified"] = 0
        for p, v, hit in matched:
            if cfg.get("set_sku") and hit[2] and v["sku"] != hit[2]:
                sku_set[v["id"]] = hit[2]
                report.setdefault("sku_changes", []).append({"product": p["title"], "from": v["sku"], "to": hit[2]})
            src = None  # None = stock left unchanged
            if cfg.get("stock_from_catalogue"):  # the catalogue itself says in or out of stock (MCA builds to order)
                src = ("in", STOCK_QTY) if hit[1] else ("out", 0)
            elif cfg.get("use_stock", True):
                q = pages.get(hit[3], {}).get(hit[4])
                src = stock_state(hit[1], q[0], q[1]) if q else None
                if src is None and (our_state(v) == "out") == bool(hit[1]):
                    # No usable quantity (LOADED and others hide it) but the supplier's own in stock / sold out flag
                    # disagrees with ours: follow the flag rather than leaving a sold out size buyable.
                    src = ("in", STOCK_QTY) if hit[1] else ("out", 0)
                    rep["stock_from_flag"] = rep.get("stock_from_flag", 0) + 1
                if src is None and hit[3] in pages:
                    rep["stock_unverified"] += 1
                    report.setdefault("stock_unverified", []).append(f"{p['title']} ({name_} {hit[2] or hit[3]})")
            src_price = hit[0] if cfg.get("use_price", True) else v["price"] + offset  # use_price false: our price is left as it is
            decisions.append((p, v, f"{p['title']} ({name_} {hit[2] or hit[3]})", sale_early(cfg["id"], src_price, p["title"]) if cfg.get("use_price", True) else src_price, src, offset, floor))
            report.setdefault("supplier_applied", []).append({"variant": v["id"], "store": cfg["store"].rstrip("/"),
                "handle": hit[3], "sku": hit[2], "vid": hit[4], "offset": offset,
                "stock": src is not None and OWN_STOCK_TAG not in [t.lower() for t in p.get("tags", [])], "state": src[0] if src else None, "name": p["title"]})

    if _prev: _prev[0]["seconds"] = round(time.time() - _prev[1])
    updates = {}  # product id -> list of variant inputs
    stock_targets = {}  # inventory item id -> available quantity to hold at the store location
    for p, v, name, src_price, src, offset, floor in decisions:
        inp = {"id": v["id"]}
        new_price = round(src_price - offset, 2)
        if new_price <= 0:  # supplier price $1 or less: cannot go $1 under, so match their price
            new_price = round(src_price, 2)
            report.setdefault("at_supplier_price", []).append(name)
        if abs(new_price - v["price"]) >= 0.01:
            inp["price"] = f"{new_price:.2f}"
            rec = {"variant": name, "id": v["id"], "product": p["title"], "from": v["price"], "to": new_price, "image": p.get("image", ""), "handle": p.get("handle", "")}
            report["price_changes"].append(rec)
            if v["price"] > 0 and new_price < v["price"] * (1 - BIG_DROP):
                report.setdefault("big_drops", []).append(rec)
        own = OWN_STOCK_TAG in [t.lower() for t in p.get("tags", [])]
        if src is not None and not own and v["item"] and v["id"] not in PORTAL_IDS:  # portal matched variants: stock set by portals.py
            state, sq = src
            want_policy = "CONTINUE" if state == "backorder" else "DENY"
            if v["tracked"] is not True or v["policy"] != want_policy:
                inp["inventoryPolicy"] = want_policy; inp["inventoryItem"] = {"tracked": True}
            # In stock: 20. Low stock: the supplier's exact quantity. Back order and out of stock: 0 (back order stays orderable).
            stock_targets[v["item"]] = STOCK_QTY if state == "in" else (sq if state == "low" else 0)
            if our_state(v) != state:  # an actual change today
                report.setdefault("stock_changes", []).append({"variant": name, "id": v["id"], "prev": our_state(v), "product": p["title"],
                    "now": STATE_LABEL[state] + (f" ({sq} left)" if state == "low" else ""), "state": state,
                    "image": p.get("image", ""), "handle": p.get("handle", "")})
            (report["sold_out"] if state == "out" else report["back_in_stock"]).append(name)
        if v["id"] in sku_set:
            inp.setdefault("inventoryItem", {})["sku"] = sku_set[v["id"]]
        if len(inp) > 1:
            updates.setdefault(p["id"], []).append(inp)

    # Discontinued variants: out of stock, flagged on the variant (the theme shows "Discontinued"), product tagged
    # when every variant is gone. A flagged variant that comes back on CNC is unflagged above.
    disc_ids = set()
    for p, v, name in disc:
        disc_ids.add(v["id"])
        inp = next((x for x in updates.get(p["id"], []) if x["id"] == v["id"]), None)
        if inp is None:
            inp = {"id": v["id"]}; updates.setdefault(p["id"], []).append(inp)
        inp["inventoryPolicy"] = "DENY"; inp.setdefault("inventoryItem", {})["tracked"] = True
        inp["metafields"] = [{"namespace": "gt", "key": "discontinued", "type": "boolean", "value": "true"}]
        if v["item"]: stock_targets[v["item"]] = 0
        if not v.get("disc"):
            report.setdefault("discontinued", []).append({"variant": name, "id": v["id"], "product": p["title"], "sku": v["sku"],
                                                          "image": p.get("image", ""), "handle": p.get("handle", "")})
    unflag = [v["id"] for p in products for v in p["variants"] if v.get("disc") and v["id"] in matched_ids]
    tag_add = [p["id"] for p in products if p["variants"] and "Discontinued" not in p.get("tags", []) and all(v["id"] in disc_ids or v.get("disc") and v["id"] not in matched_ids for v in p["variants"])]
    tag_remove = [p["id"] for p in products if "Discontinued" in p.get("tags", []) and any(v["id"] in matched_ids for v in p["variants"])]
    report["reinstated"] = len(unflag)
    finish(report, started, stock_targets, updates, new_specs, unflag, tag_add, tag_remove)

BULK_M = """mutation($pid:ID!,$v:[ProductVariantsBulkInput!]!){ productVariantsBulkUpdate(productId:$pid, variants:$v){
  userErrors{field message} } }"""
# Shopify API 2026-04+ requires an idempotency key on inventory mutations.
QTY_M = """mutation($input:InventorySetQuantitiesInput!,$key:String!){ inventorySetQuantities(input:$input) @idempotent(key:$key){
  userErrors{field message} } }"""
LOC_Q = "{ locations(first:1, query:\"active:true\"){ nodes{ id } } }"
META_M = """mutation($m:[MetafieldsSetInput!]!){ metafieldsSet(metafields:$m){ userErrors{field message} } }"""
SHOP_Q = "{ shop { id } }"

LEVELS_Q = """query($ids:[ID!]!,$loc:ID!){ nodes(ids:$ids){ ... on InventoryItem { id
  inventoryLevel(locationId:$loc){ quantities(names:["available"]){ quantity } } } } }"""

def apply_stock(report, targets):
    """Bring every synced variant's available quantity to its target, stocking it at the location first if needed
    (this is what clears "Inventory not stocked" in the admin)."""
    loc = gql(LOC_Q)["locations"]["nodes"][0]["id"]
    items = list(targets)
    to_set, to_activate = [], []
    for i in range(0, len(items), 100):
        for n in gql(LEVELS_Q, {"ids": items[i:i + 100], "loc": loc})["nodes"]:
            if not n: continue
            lvl = n.get("inventoryLevel")
            if lvl is None:
                to_activate.append(n["id"])
            else:
                have = lvl["quantities"][0]["quantity"] if lvl["quantities"] else None
                if have != targets[n["id"]]: to_set.append(n["id"])
    for i in range(0, len(to_activate), 25):
        chunk = to_activate[i:i + 25]
        body = " ".join(f'a{k}: inventoryActivate(inventoryItemId: "{it}", locationId: "{loc}", available: {targets[it]}) @idempotent(key: "{uuid.uuid4()}") {{ userErrors {{ message }} }}'
                        for k, it in enumerate(chunk))
        try:
            r = gql("mutation { " + body + " }")
            errs = [e for k in range(len(chunk)) for e in (r.get(f"a{k}") or {}).get("userErrors", [])]
            if errs: report["errors"].append({"activate": errs[:5]})
        except Exception as e:
            report["errors"].append({"activate": str(e)[:300]})
    for i in range(0, len(to_set), 100):
        q = [{"inventoryItemId": it, "locationId": loc, "quantity": targets[it], "changeFromQuantity": None} for it in to_set[i:i + 100]]
        try:
            errs = gql(QTY_M, {"input": {"name": "available", "reason": "correction", "quantities": q}, "key": str(uuid.uuid4())})["inventorySetQuantities"]["userErrors"]
            if errs: report["errors"].append({"inventory": errs[:5]})
        except Exception as e:
            report["errors"].append({"inventory": str(e)[:300]})
    report["stock_stocked_at_location"] = len(to_activate)
    report["stock_quantities_updated"] = len(to_set)

CREATE_M = """mutation($pid:ID!,$v:[ProductVariantsBulkInput!]!){ productVariantsBulkCreate(productId:$pid, variants:$v){
  productVariants{ id selectedOptions{ name value } } userErrors{ field message } } }"""
OPTS_Q = """query($id:ID!){ product(id:$id){ options{ name optionValues{ name } } } }"""
REORDER_M = """mutation($pid:ID!,$o:[OptionReorderInput!]!){ productOptionsReorder(productId:$pid, options:$o){ userErrors{ field message } } }"""
MFDEL_M = """mutation($ids:[MetafieldIdentifierInput!]!){ metafieldsDelete(metafields:$ids){ userErrors{ field message } } }"""
TAGADD_M = """mutation($id:ID!){ tagsAdd(id:$id, tags:["Discontinued"]){ userErrors{ message } } }"""
TAGRM_M = """mutation($id:ID!){ tagsRemove(id:$id, tags:["Discontinued"]){ userErrors{ message } } }"""

def _num(x):
    return [float(t) for t in re.findall(r"-?\d+(?:\.\d+)?", x or "")] or [9e9]

def create_variants(report, specs):
    """Create missing CNC sizes on the right product, priced and stocked like every other variant, then sort the
    product's size, PCD and offset values so the new ones sit in order."""
    if not specs: return
    loc = gql(LOC_Q)["locations"]["nodes"][0]["id"]
    by_p = {}
    for sp in specs: by_p.setdefault(sp["p"]["id"], []).append(sp)
    for pid, ss in by_p.items():
        p = ss[0]["p"]
        for i in range(0, len(ss), 100):
            chunk = ss[i:i + 100]
            vin = []
            for sp in chunk:
                sz, pc, off = sp["opts"]; st_, q_ = sp["state"]
                it = {"tracked": True}
                if sp["sku"]: it["sku"] = sp["sku"]
                vin.append({"optionValues": [{"optionName": "Rim Size", "name": sz}, {"optionName": "PCD", "name": pc}, {"optionName": "Offset", "name": off}],
                            "price": f"{sp['price']:.2f}", "inventoryPolicy": "CONTINUE" if st_ == "backorder" else "DENY",
                            "inventoryItem": it, "inventoryQuantities": [{"availableQuantity": q_, "locationId": loc}]})
            try:
                res = gql(CREATE_M, {"pid": pid, "v": vin})["productVariantsBulkCreate"]
            except Exception as e:
                report["errors"].append({"new_variants": p["title"], "error": str(e)[:300]}); continue
            if res["userErrors"]:
                report["errors"].append({"new_variants": p["title"], "errors": res["userErrors"][:5]})
            for nv in res.get("productVariants") or []:
                o = {x["name"]: x["value"] for x in nv["selectedOptions"]}
                sp = next((x for x in chunk if x["opts"] == (o.get("Rim Size"), o.get("PCD"), o.get("Offset"))), None)
                if not sp: continue
                name = f"{p['title']} {' '.join(sp['opts'])}"
                report.setdefault("new_variants", []).append({"variant": name, "id": nv["id"], "product": p["title"], "price": sp["price"],
                    "state": sp["state"][0], "url": sp["url"], "image": p.get("image", ""), "handle": p.get("handle", "")})
                report.setdefault("cnc_applied", []).append({"variant": nv["id"], "url": sp["url"], "name": name, "state": sp["state"][0], "own": False})
        try:
            opts = gql(OPTS_Q, {"id": pid})["product"]["options"]
            order = [{"name": o["name"], "values": [{"name": v["name"]} for v in sorted(o["optionValues"], key=lambda v: _num(v["name"]))]} for o in opts]
            errs = gql(REORDER_M, {"pid": pid, "o": order})["productOptionsReorder"]["userErrors"]
            if errs: report["errors"].append({"sort_options": p["title"], "errors": errs[:3]})
        except Exception as e:
            report["errors"].append({"sort_options": p["title"], "error": str(e)[:200]})

NEW_RANGE_LIMIT = int(os.environ.get("NEW_RANGE_LIMIT", "5"))  # new ranges loaded per run; the rest wait for the next run
CREATE_NEW_PRODUCTS = os.environ.get("CREATE_NEW_PRODUCTS", "0") == "1"  # off until the repository variable CREATE_NEW_PRODUCTS is 1; a dry run always reports
BRAND_NAMES = {"gt form": "GT Form", "jsr": "JSR", "black rock": "Black Rock"}
PRODUCT_SET_M = """mutation($i:ProductSetInput!){ productSet(input:$i, synchronous:true){ product{ id handle title variants(first:1){ nodes{ id } } }
  userErrors{ field message code } } }"""

def cnc_title(html_text):
    """'BLACK ROCK CAGE DARK BRONZE WITH BLACK RING 20X9 6X135 WHEEL' -> 'Black Rock Cage Dark Bronze With Black Ring'."""
    m = re.search(r'class="product_title entry-title"[^>]*>(.*?)</h1>', html_text, re.S)
    if not m: return ""
    toks = html.unescape(re.sub("<[^>]+>", "", m.group(1))).split()
    cut = next((i for i, t in enumerate(toks) if re.match(r"^\d{2}x\d+(?:\.\d+)?$", t.lower())), len(toks))
    out = []
    for t in toks[:cut]:
        low = t.lower()
        if low in ("gt", "form") and not out: out.append("GT" if low == "gt" else "Form")
        elif low == "jsr": out.append("JSR")
        elif any(c.isdigit() for c in t): out.append(t.upper())
        else: out.append(t.capitalize())
    return " ".join(out)

def cnc_intro(page_html):
    """CNC has no product description field; its only copy is the SEO snippet (about 160 characters, sometimes cut off mid word,
    sometimes about one size or a social handle). Returns its first sentence when that sentence is clean and about the wheel in
    general, otherwise ''."""
    m = re.search(r'<meta name="description" content="([^"]*)"', page_html or "")
    if not m: return ""
    meta = html.unescape(m.group(1)).strip()
    parts = re.split(r"(?<=[a-z\)])\.\s+", meta)
    # With more than one sentence the first is complete. A single sentence only counts if it ends in a full stop (a snippet cut at 160 characters does not).
    first = parts[0] + "." if len(parts) > 1 else (meta if meta.endswith(".") else "")
    if len(first) < 50 or len(first) > 230 or not first[0].isupper(): return ""
    if re.search(r'\b\d{2}\s*x\s*\d|\b[5-8]x\d{3}|\binch\b|["@#]|\bnow available\b|\bsizes?\b|https?:|\bsale\b|\bfrom \$', first, re.I): return ""
    first = re.sub(r"\bGT form\b", "GT Form", first)
    return first

def build_new_product(rng, idx):
    """Read every CNC page of a new range and describe the product to create. Returns (spec, reason); spec is None when skipped."""
    pages = sorted((k, u) for k, u in idx.items() if k[0] == rng)
    brand = next((b for b in BRAND_NAMES if rng == b or rng.startswith(b + " ")), None)
    if not brand: return None, "brand not recognised"
    title, image, variants, finish, intro = "", "", [], "", ""
    category = "Off-Road Wheels" if any("/4x4-rims/" in u for _, u in pages) else "Street Wheels"
    for (r, sz, pcd), u in pages:
        st, t = http(u); time.sleep(CNC_DELAY)
        if st != 200 or not t: continue
        if not title: title = cnc_title(t)
        if not intro: intro = cnc_intro(t)
        if not image:
            m = re.search(r'<meta property="og:image" content="([^"]+)"', t)
            image = m.group(1) if m else ""
        price, why, _ = cnc_price(t)
        if price is None: continue
        attrs = {}
        tab = re.search(r"woocommerce-product-attributes(.*?)</table>", t, re.S)
        if tab:
            for a, b in re.findall(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", tab.group(1), re.S):
                attrs[re.sub("<[^>]+>", "", a).strip().lower()] = html.unescape(re.sub("<[^>]+>", "", b)).strip()
        if not finish and attrs.get("finish"): finish = attrs["finish"].title()
        offs = [o.strip().replace(" ", "") for o in attrs.get("offset", "").split(",") if o.strip()]
        offs = [("+" + o) if re.match(r"^\d", o) else o for o in offs]
        stock = (re.findall(r'class="stock[^"]*">([^<]*)', t) or [""])[0].strip().lower()
        state = "out" if stock == "out of stock" else "backorder" if "back" in stock and "order" in stock else "in"
        msku = re.search(r'class="sku">\s*([^<\s][^<]*?)\s*<', t)
        for o in offs:
            sfx = o.replace("+", "P").replace("-", "M")
            p_ = round(price - PRICE_OFFSET, 2)
            variants.append({"opts": (sz, pcd, o), "price": p_ if p_ > 0 else price, "state": state,
                             "sku": f"{msku.group(1).strip()}-{sfx}" if msku else ""})
    if not title: return None, "could not read the product title"
    if norm(title) != rng: return None, f"title '{title}' would not match CNC range '{rng}', skipped to avoid a duplicate"
    if not variants: return None, "no sizes with a price and offsets could be read"
    words = title.split(); fin = finish.split()
    stem = words[:-len(fin)] if fin and [w.lower() for w in words[-len(fin):]] == [w.lower() for w in fin] else words
    model = " ".join(stem)  # brand and model, e.g. "Black Rock Cage"; the finish is listed separately
    return {"title": title, "vendor": BRAND_NAMES[brand], "image": image, "variants": variants, "category": category, "finish": finish, "model": model, "intro": intro}, ""

def product_input(spec, loc):
    sizes = sorted({v["opts"][0] for v in spec["variants"]}, key=lambda x: _num(x))
    pcds = sorted({v["opts"][1] for v in spec["variants"]}, key=lambda x: _num(x))
    offs = sorted({v["opts"][2] for v in spec["variants"]}, key=lambda x: _num(x))
    t, vendor = spec["title"], spec["vendor"]
    def li(label, val): return f"<li><strong>{label}:</strong> {html.escape(val)}</li>"
    items = [li("Category", spec.get("category", "Wheels"))]
    if spec.get("model"): items.append(li("Model", spec["model"]))
    if spec.get("finish"): items.append(li("Finish", spec["finish"]))
    items += [li("Available rim sizes", ", ".join(sizes)), li("Available PCDs", ", ".join(pcds)), li("Available offsets", ", ".join(offs))]
    lead = f'<p class="cnc-intro">{html.escape(spec["intro"])}</p>' if spec.get("intro") else ""
    body = (lead + f"<p>The {html.escape(t)} is sold and priced per wheel, so select the quantity your vehicle needs.</p><ul>{''.join(items)}</ul>"
            f"<p>Not every size, PCD and offset combination is available for this wheel. Please select the exact variant required before ordering.</p>"
            f"<p>Please confirm fitment before ordering, including rim size, PCD, offset, brake clearance, guard clearance and load rating.</p>")
    inp = {"title": t, "vendor": vendor, "productType": "Wheels", "status": "DRAFT", "descriptionHtml": body,
           "tags": [t_ for t_ in dict.fromkeys([vendor, "NYC Wheels", "Drop Ship", "Rims", "Wheels", spec.get("category", ""), (spec.get("model") or "").replace(vendor, "", 1).strip(),
                       spec.get("finish", ""), "status:review", "import:" + datetime.date.today().isoformat()]) if t_],
           "seo": {"description": f"{t}. Fitment checked on every order, delivered Australia wide."},
           "productOptions": [{"name": "Rim Size", "values": [{"name": x} for x in sizes]}, {"name": "PCD", "values": [{"name": x} for x in pcds]},
                              {"name": "Offset", "values": [{"name": x} for x in offs]}],
           "variants": [{"optionValues": [{"optionName": "Rim Size", "name": v["opts"][0]}, {"optionName": "PCD", "name": v["opts"][1]},
                                          {"optionName": "Offset", "name": v["opts"][2]}],
                         "price": f"{v['price']:.2f}", "inventoryPolicy": "CONTINUE" if v["state"] == "backorder" else "DENY",
                         "inventoryItem": {"tracked": True, **({"sku": v["sku"]} if v["sku"] else {})},
                         "inventoryQuantities": [{"locationId": loc, "name": "available", "quantity": STOCK_QTY if v["state"] == "in" else 0}]}
                        for v in spec["variants"]]}
    if spec.get("image"):
        inp["files"] = [{"originalSource": spec["image"], "contentType": "IMAGE", "alt": t}]
    return inp

def load_new_ranges(report, entries, idx, existing_titles):
    """Create each new CNC wheel range as a DRAFT product (priced CNC less $1, stocked as CNC shows), tagged status:review.
    Never published: images, collections and a read-through are still done by a person. A range already on the store is skipped."""
    loc = None if DRY_RUN else gql(LOC_Q)["locations"]["nodes"][0]["id"]
    made = 0
    for e in entries:
        if e["name"].lower() in existing_titles:
            e["status"] = "already on the site"; continue
        if made >= NEW_RANGE_LIMIT:
            e["status"] = "queued for the next run"; continue
        spec, why = build_new_product(e["range"], idx)
        if spec is None:
            e["status"] = f"not loaded: {why}"; continue
        e["title"] = spec["title"]; e["variants"] = len(spec["variants"])
        if DRY_RUN:
            e["status"] = "would be loaded as a draft (dry run)"; made += 1; continue
        try:
            res = gql(PRODUCT_SET_M, {"i": product_input(spec, loc)})["productSet"]
        except Exception as ex:
            e["status"] = f"not loaded: {str(ex)[:150]}"; report["errors"].append({"new_product": spec["title"], "error": str(ex)[:300]}); continue
        if res["userErrors"] or not res.get("product"):
            e["status"] = f"not loaded: {json.dumps(res['userErrors'][:2])[:150]}"
            report["errors"].append({"new_product": spec["title"], "errors": res["userErrors"][:3]}); continue
        made += 1
        e["status"] = "loaded as a draft"; e["product_id"] = res["product"]["id"]; e["handle"] = res["product"]["handle"]
        report.setdefault("new_products_created", []).append({"title": spec["title"], "id": res["product"]["id"], "variants": len(spec["variants"])})

def merge_variant_inputs(vs):
    """Combine several inputs for one variant id into one (later values win, inventoryItem is merged)."""
    merged = {}
    for x in vs:
        m = merged.setdefault(x["id"], {"id": x["id"]})
        for k, val in x.items():
            if k == "inventoryItem":
                m.setdefault(k, {}).update(val)
            elif k != "id":
                m[k] = val
    return list(merged.values())


def finish(report, started, stock_targets, updates, new_specs=(), unflag=(), tag_add=(), tag_remove=()):
    if new_specs:
        report["new_variants_planned"] = [f"{sp['p']['title']} {' '.join(sp['opts'])}" for sp in new_specs][:500]
    if not DRY_RUN and os.environ.get("SOURCE", "admin") == "admin":
        create_variants(report, list(new_specs))
        for i in range(0, len(unflag), 25):
            try: gql(MFDEL_M, {"ids": [{"ownerId": x, "namespace": "gt", "key": "discontinued"} for x in unflag[i:i + 25]]})
            except Exception as e: report["errors"].append({"unflag": str(e)[:200]})
        for pid in tag_add:
            try: gql(TAGADD_M, {"id": pid})
            except Exception as e: report["errors"].append({"tag": str(e)[:200]})
        for pid in tag_remove:
            try: gql(TAGRM_M, {"id": pid})
            except Exception as e: report["errors"].append({"untag": str(e)[:200]})
        for pid, vs in updates.items():
            vs = merge_variant_inputs(vs)  # one input per variant: Shopify rejects the same variant id twice
            for i in range(0, len(vs), 100):
                try:
                    errs = gql(BULK_M, {"pid": pid, "v": vs[i:i + 100]})["productVariantsBulkUpdate"]["userErrors"]
                    if errs: report["errors"].append({"product": pid, "errors": errs})
                except Exception as e:
                    report["errors"].append({"product": pid, "error": str(e)})
        if stock_targets:
            apply_stock(report, stock_targets)
        shop = gql(SHOP_Q)["shop"]["id"]
        gql(META_M, {"m": [{"ownerId": shop, "namespace": "gt_sync", "key": "last_run", "type": "date_time",
                            "value": started.replace(microsecond=0).isoformat()}]})
    try:  # one public line per run so timing and match counts can be read without opening the log
        parts = [f"CNC {report.get('cnc_seconds', 0) // 60}m"] + [
            f"{n}: {sv.get('variants_matched', 0)} matched, {sv.get('pages_read', 0)} pages, {sv.get('seconds', 0) // 60}m" + (" ERROR" if sv.get("error") else "")
            for n, sv in report.get("suppliers", {}).items() if isinstance(sv, dict)]
        print(f"::notice title=Sync timing ({round(time.time() - _T0) // 60}m, stock bucket {STOCK_BUCKET}{', full' if STOCK_FULL else ''})::" + " | ".join(parts), flush=True)
    except Exception as ex:
        print("timing notice skipped:", ex)
    report["finished"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    report["complete"] = True  # written only here, at the very end: a report without it did not finish
    report["run_id"] = os.environ.get("GITHUB_RUN_ID", "")
    report["only"] = os.environ.get("ONLY", "")
    json.dump(report, open("report.json", "w"), indent=1)
    md = [f"# Supplier price and stock sync {'(dry run, nothing changed)' if report['dry_run'] else '(live)'}",
          f"Started {report['started']}",
          f"- GT Street products checked: {report['products']}",
          f"- CNC pages checked: {report.get('cnc_pages_read', 0)} (all read live; skipped: {report.get('cnc_pages_failed', 0)})",
          f"- Price changes: {len(report['price_changes'])}",
          f"- Big drops applied (over {BIG_DROP:.0%}, highlighted): {len(report.get('big_drops', []))}",
          f"- Sold out at the supplier: {len(report['sold_out'])}",
          f"- In stock at the supplier: {len(report['back_in_stock'])}",
          f"- Stock quantities changed: {report.get('stock_quantities_updated', 0)}; newly stocked at the location: {report.get('stock_stocked_at_location', 0)}",
          f"- Products not on CNC (left alone): {len(report['unmatched_products'])}",
          f"- Variants with no CNC page for that size and PCD (left alone): {len(report['unmatched_variants'])}",
          f"- Offsets CNC does not list (reported only): {len(report['missing_offsets'])}",
          f"- Part numbers replaced with the supplier's real part number: {len(report.get('sku_changes', []))}",
          *[f"- {n}: {r['products']} products, {r['variants_matched']} variants matched, {len(r['unmatched'])} not found on their site" + (f" (ERROR: {r['error']})" if r['error'] else "")
            for n, r in report.get("suppliers", {}).items()],
          f"- Errors: {len(report['errors'])}", ""]
    if report["held"]:
        md.append("## Held for review"); md += [f"- {h['variant']}: now ${h['current']:.2f}, CNC ${h['cnc']:.2f}" for h in report["held"][:200]]
    if report.get("cnc_skipped_pages"):
        md.append("## CNC pages skipped (left unchanged)"); md += [f"- {x['url']}: {x['why']}" for x in report["cnc_skipped_pages"][:100]]
    if report.get("cnc_reading_notes"):
        md.append("## CNC pages where the two price readings differed (higher shown price used)"); md += [f"- {x['url']}: {x['note']}" for x in report["cnc_reading_notes"][:100]]
    if report["errors"]:
        md.append("## Errors"); md += [f"- {json.dumps(e)[:300]}" for e in report["errors"][:50]]
    for n, r in report.get("suppliers", {}).items():
        if r["unmatched"]:
            md.append(f"## {n}: not found on their site (left unchanged)"); md += [f"- {t}" for t in r["unmatched"][:300]]
    if report["unmatched_products"]:
        md.append("## Products not on CNC"); md += [f"- {t}" for t in report["unmatched_products"]]
    open("report.md", "w").write("\n".join(md) + "\n")
    print("\n".join(md[:20]))

if __name__ == "__main__":
    main()
