"""
MCA Suspension (mcasuspension.com): catalogue reader and product loader.

MCA runs WooCommerce, not Shopify. Its public Store API lists every product and every option with the live price and
stock, about 63 requests in all, so no product pages are read:
  /wp-json/wc/store/v1/products?per_page=100                 parents (one per MCA range and vehicle)
  /wp-json/wc/store/v1/products?type=variation&per_page=100  options (Complete set / Front pair / Rear pair)

On GT Street one product is one vehicle. Its options are Range (MCA Reds, Pro Comfort, Pro Street ...) and Set
(Complete set, Front pair, Rear pair). Each option's SKU is MCA's part number plus C, F or R (HOLCOMVES-RS-C), which is
how the daily sync matches it back to MCA. Price: MCA's live price less $1 (price_offset in suppliers.json), stock as MCA
shows it, sale windows as for every other supplier.

load(): creates any MCA vehicle not yet on GT Street (ACTIVE, Suspension delivery profile). Idempotent: a vehicle whose
handle already exists is skipped, so running it every update only adds what MCA has added. DRY_RUN=1 reports only.
"""
import html, json, os, re, time, urllib.request
import concurrent.futures as cf

STORE = "https://mcasuspension.com"
API = STORE + "/wp-json/wc/store/v1/products"
VENDOR = "MCA Suspension"
SET_CODE = {"complete": "C", "full": "C", "front": "F", "rear": "R"}
SET_NAME = {"C": "Complete set", "F": "Front pair", "R": "Rear pair"}
RANGE_ORDER = ["MCA Pro Comfort", "MCA Pro Comfort Plus", "MCA Pro Street", "MCA Pro Sport", "MCA Pro Circuit", "MCA Reds",
               "MCA Pro Stance", "MCA Pro Drift", "MCA Pro Drag"]
# Our own words, from MCA's published range descriptions.
RANGE_COPY = {
    "MCA Pro Comfort": "Street focused: ride comfort close to, and sometimes better than, factory, with enjoyable handling, a good range of height adjustment and hard/soft damping adjustment.",
    "MCA Pro Comfort Plus": "A Pro Comfort variant for heavier performance vehicles, built around comfort first with enjoyable street handling.",
    "MCA Pro Street": "Sits between Pro Comfort and Pro Sport: mostly comfort, with a sportier feel for drivers who still want to enjoy the drive.",
    "MCA Pro Sport": "Handling first with acceptable road comfort, derived from MCA's circuit testing, with wide height adjustment and hard/soft damping.",
    "MCA Pro Circuit": "Built for drivers whose first priority is track handling, from stock cars on track tyres through to race cars with mild aero.",
    "MCA Reds": "MCA's long running motorsport range, used in control racing categories, with valving and spring rates set to your build and use.",
    "MCA Pro Stance": "Designed for very low ride heights, with valving that runs stiff springs, even on the bump stops, without excessive bounce.",
    "MCA Pro Drift": "Valving built for drift, versatile enough to suit a wide range of grip levels and competition.",
    "MCA Pro Drag": "Developed for drag radials on prepped surfaces, and versatile enough for unprepped surfaces and roll racing.",
}
UA = {"User-Agent": "Mozilla/5.0 (compatible; GTStreetStockSync/1.0; +https://gtstreet.au)", "Accept": "application/json"}


def _get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.load(r)
        except Exception:
            if i == tries - 1: raise
            time.sleep(5 * (i + 1))


def _all(params):
    first = _get(f"{API}?per_page=100&page=1&{params}")
    out, page = list(first), 2
    while len(first) == 100 and page < 200:
        first = _get(f"{API}?per_page=100&page={page}&{params}"); out += first; page += 1; time.sleep(0.5)
    return out


def _money(p, key="price"):
    pr = p.get("prices") or {}
    try:
        return int(pr[key]) / 10 ** int(pr.get("currency_minor_unit", 2))
    except (KeyError, TypeError, ValueError):
        return 0.0


def _range_vehicle(name):
    n = re.sub(r"\s+", " ", html.unescape(name)).strip()
    m = re.match(r"(MCA [A-Za-z ]+?)\s*[–-]\s*(.+)$", n)
    if not m: return None, n
    r = m.group(1).strip()
    r = "MCA Pro Drag" if r == "MCA Pro Drags" else r
    return r, m.group(2).strip()


def catalogue():
    """{our SKU: dict(price, was, available, range, vehicle, set, parent)} and the parent list."""
    parents = _all("")
    by_id = {p["id"]: p for p in parents}
    out = {}
    for v in _all("type=variation"):
        p = by_id.get(v.get("parent"))
        if not p or not p.get("sku"): continue
        label = (v.get("variation") or "").split(":", 1)[-1].strip().lower()
        code = next((c for w, c in SET_CODE.items() if label.startswith(w)), None)
        if not code: continue
        rng, veh = _range_vehicle(p["name"])
        key = f"{p['sku'].strip()}-{code}"
        if key in out: continue  # MCA lists a few kits twice; the first is kept
        out[key] = {"price": _money(v), "was": _money(v, "regular_price"), "available": bool(v.get("is_in_stock", True)),
                    "range": rng, "vehicle": veh, "set": code, "parent": p, "vid": v["id"]}
    return out, parents


def supplier_catalogue(cfg, hold=False):
    """Same shape as sync.shopify_supplier_catalogue: ({normalised SKU: (price, available, sku, handle, id)}, {}), plus
    the sale figures for the email. hold=True (sale window closing) follows MCA's regular price, not the sale price."""
    from sync import sku_norm
    cat, _ = catalogue()
    by_sku, cuts = {}, []
    for k, r in cat.items():
        px = r["price"]
        if r["was"] > px > 0:
            cuts.append(round((1 - px / r["was"]) * 100))
            if hold: px = r["was"]
        by_sku[sku_norm(k)] = (px, r["available"], k, r["parent"]["slug"], r["vid"])
    stats = {"catalogue": len(cat), "on_sale": len(cuts), "sale_pct": sorted(cuts)[len(cuts) // 2] if cuts else 0}
    return by_sku, {}, stats


# ------------------------------------------------------------------ loader
def _handle(vehicle):
    v = re.sub(r"(?i)\bseries\s*(\d)", r"series-\1", vehicle)
    v = re.sub(r"(?i)\b(jzs)\s*(\d)", r"\1\2", v)
    return "mca-suspension-" + re.sub(r"[^a-z0-9]+", "-", v.lower()).strip("-")


def _attrs(p):
    a = {x["name"].strip(): ", ".join(t["name"] for t in x.get("terms", [])) for x in p.get("attributes", [])}
    return {k: v.rstrip(".") for k, v in a.items() if k.lower() not in ("set / pair", "set/pair", "units required") and v}


# MCA names some cars more than one way; each is one GT Street product under the first name (merged 10/12/2026).
SAME_CAR = {
    "C33 Laurel": "Nissan C33 Laurel",
    "RX8": "Mazda RX8",
    "Mazda RX8 All": "Mazda RX8",
    "TT 8J": "Audi TT 8J",
    "TT 8S": "Audi TT 8S",
    "Honda S2000 All": "Honda S2000",
    "Nissan 370Z All": "Nissan 370Z",
    "HSV VT Series Sedan 1 (97-6/99)": "HSV VT Sedan Series 1 (97-6/99)",
    "Nissan Stagea 1 Series C34 260RS": "Nissan Stagea Series 1 C34 260RS",
    "Nissan Stagea 1 Series C34 RS4": "Nissan Stagea Series 1 C34 RS4",
    "Subaru Impreza 00-05 GD STI Gen2": "Subaru Impreza 00-05 STI GD Gen2",
    "Skoda Octavia RS E5": "Skoda Octavia RS 5E",
    "Lexus IS250": "Lexus IS250 (XE20)",
    "Holden Commodore VU Ute Suspension": "Holden Commodore VU Ute"
}


def vehicles(cat):
    """{vehicle name: [(sku, rec)]}. MCA spells some vehicles two ways (Golf MK7 / Golf Mk7, JZS161 / JZS 161); those are
    one GT Street product, named as MCA spells it most often, with one option per range and set."""
    by_key, names = {}, {}
    for k, r in sorted(cat.items()):
        if not r["range"]: continue
        veh = SAME_CAR.get(r["vehicle"], r["vehicle"])
        nk = re.sub(r"[^a-z0-9]", "", veh.lower())
        names.setdefault(nk, []).append(veh)
        grp = by_key.setdefault(nk, {})
        grp.setdefault((r["range"], r["set"]), (k, r))
    return {max(set(names[nk]), key=names[nk].count): list(g.values()) for nk, g in by_key.items()}


def build(vehicle, items, loc, offset=1.0):
    ranges = sorted({r["range"] for _, r in items}, key=lambda x: RANGE_ORDER.index(x) if x in RANGE_ORDER else 99)
    sets = [c for c in "CFR" if any(r["set"] == c for _, r in items)]
    make = vehicle.split()[0]
    title = f"MCA Suspension Coilovers {vehicle}"
    imgs, rows = {}, []
    for rg in ranges:
        p = next(r["parent"] for _, r in items if r["range"] == rg)
        if p.get("images"): imgs[rg] = p["images"][0]["src"]
        a = _attrs(p)
        spec = "; ".join(f"{k}: {v}" for k, v in a.items() if k.lower().startswith(("spring", "front", "rear")))
        rows.append(f"<li><strong>{html.escape(rg)}</strong>: {html.escape(RANGE_COPY.get(rg, ''))}"
                    + (f"<br>{html.escape(spec)}." if spec else "") + "</li>")
    body = (f"<p>MCA Suspension coilovers for the {html.escape(vehicle)}, designed and assembled by MCA in Brisbane. "
            f"Choose the MCA range that suits how you drive, then a complete set or a front or rear pair.</p>"
            f"<ul>{''.join(rows)}</ul>"
            f"<p>MCA builds each kit to order and may ask for details of your vehicle and use. We confirm fitment and build details with you before your order is placed.</p>")
    variants = []
    for k, r in sorted(items, key=lambda x: (ranges.index(x[1]["range"]), "CFR".index(x[1]["set"]))):
        price = round(r["price"] - offset, 2)
        v = {"optionValues": [{"optionName": "Range", "name": r["range"]}, {"optionName": "Set", "name": SET_NAME[r["set"]]}],
             "price": f"{price if price > 0 else r['price']:.2f}", "inventoryPolicy": "DENY",
             "inventoryItem": {"tracked": True, "sku": k},
             "inventoryQuantities": [{"locationId": loc, "name": "available", "quantity": 20 if r["available"] else 0}]}
        if r["range"] in imgs: v["file"] = {"originalSource": imgs[r["range"]], "contentType": "IMAGE", "alt": f"{r['range']} {vehicle}"}
        variants.append(v)
    return {"title": title, "handle": _handle(vehicle), "vendor": VENDOR, "productType": "Suspension", "status": "ACTIVE",
            "descriptionHtml": body,
            "tags": list(dict.fromkeys([VENDOR, "MCA", "Coilovers", "Suspension", "Street", make, "supplier:mca", "lead-time:14-21"])),
            "seo": {"title": f"{title} | GT Street", "description": f"MCA Suspension coilovers for the {vehicle}: Pro Comfort, Pro Street, Pro Sport, Reds and more. Fitment checked on every order."},
            "productOptions": [{"name": "Range", "values": [{"name": x} for x in ranges]},
                               {"name": "Set", "values": [{"name": SET_NAME[c]} for c in sets]}],
            "files": [{"originalSource": u, "contentType": "IMAGE", "alt": f"{rg} {vehicle}"} for rg, u in imgs.items()],
            "variants": variants}


SET_M = """mutation($i:ProductSetInput!){ productSet(input:$i, synchronous:true){ product{ id variants(first:100){ nodes{ id } } } userErrors{ field message } } }"""
PROF_M = """mutation($id:ID!,$p:DeliveryProfileInput!){ deliveryProfileUpdate(id:$id, profile:$p){ userErrors{ field message } } }"""


def load(limit=None):
    """Create MCA vehicles missing from GT Street. Returns report lines and errors."""
    from sync import gql, DRY_RUN, LOC_Q
    cat, _ = catalogue()
    groups = vehicles(cat)
    have = set()
    c = None
    while True:
        d = gql("""query($c:String){ products(first:250, after:$c, query:"vendor:'MCA Suspension'"){ pageInfo{hasNextPage endCursor} nodes{ handle } } }""", {"c": c})["products"]
        have |= {n["handle"] for n in d["nodes"]}
        if not d["pageInfo"]["hasNextPage"]: break
        c = d["pageInfo"]["endCursor"]
    have_vids = []
    c = None
    while True:  # every MCA option already on the site, for the Suspension delivery rate (products added by CSV import too)
        # productVariants cannot filter by vendor (Shopify ignores it and returns every variant), so read MCA products
        d = gql("""query($c:String){ products(first:50, after:$c, query:"vendor:'MCA Suspension'"){ pageInfo{hasNextPage endCursor} nodes{ vendor variants(first:100){ nodes{ id } } } } }""", {"c": c})["products"]
        have_vids += [v["id"] for n in d["nodes"] if n["vendor"] == VENDOR for v in n["variants"]["nodes"]]
        if not d["pageInfo"]["hasNextPage"]: break
        c = d["pageInfo"]["endCursor"]
    todo = [v for v in sorted(groups) if _handle(v) not in have][: limit or None]
    lines = ["", "## MCA Suspension load", "", f"- MCA vehicles: {len(groups)}, options: {sum(len(x) for x in groups.values())}",
             f"- Already on GT Street: {len(groups) - len([v for v in groups if _handle(v) not in have])}",
             f"- {'Would create' if DRY_RUN else 'Creating'}: {len(todo)}"]
    if DRY_RUN:
        return lines, []
    prof = next((p["id"] for p in gql("{ deliveryProfiles(first:20){ nodes{ id name } } }")["deliveryProfiles"]["nodes"] if p["name"].lower() == "suspension"), None)
    errors = []
    for i in range(0, len(have_vids) if prof else 0, 250):  # idempotent: already associated variants are unchanged
        e = gql(PROF_M, {"id": prof, "p": {"variantsToAssociate": have_vids[i:i + 250]}})["deliveryProfileUpdate"]["userErrors"]
        if e: errors.append({"mca_delivery": f"batch {i // 250 + 1}", "errors": e})
    lines.append(f"- Options on the Suspension delivery rate: {len(have_vids)}")
    # Keep each existing vehicle's description in step with its ranges (merged products gained ranges).
    fixed = 0
    by_handle = {_handle(v): v for v in groups}
    c = None
    while True:
        d = gql("""query($c:String){ products(first:50, after:$c, query:"vendor:'MCA Suspension'"){ pageInfo{hasNextPage endCursor} nodes{ id handle descriptionHtml } } }""", {"c": c})["products"]
        for n in d["nodes"]:
            v = by_handle.get(n["handle"])
            if not v: continue
            want = build(v, groups[v], "x")["descriptionHtml"]
            if want != (n["descriptionHtml"] or ""):
                e = gql("""mutation($p:ProductUpdateInput!){ productUpdate(product:$p){ userErrors{ message } } }""", {"p": {"id": n["id"], "descriptionHtml": want}})["productUpdate"]["userErrors"]
                if e: errors.append({"mca_description": n["handle"], "errors": e})
                else: fixed += 1
        if not d["pageInfo"]["hasNextPage"]: break
        c = d["pageInfo"]["endCursor"]
    lines.append(f"- Descriptions brought up to date: {fixed}")
    if not todo:
        return lines, errors
    loc = gql(LOC_Q)["locations"]["nodes"][0]["id"]
    made = 0
    for veh in todo:
        r = gql(SET_M, {"i": build(veh, groups[veh], loc)})["productSet"]
        if r["userErrors"]:
            errors.append({"mca": veh, "errors": r["userErrors"]}); continue
        made += 1
        vids = [n["id"] for n in r["product"]["variants"]["nodes"]]
        if prof and vids:
            e = gql(PROF_M, {"id": prof, "p": {"variantsToAssociate": vids}})["deliveryProfileUpdate"]["userErrors"]
            if e: errors.append({"mca_delivery": veh, "errors": e})
    lines.append(f"- Created: {made}")
    return lines, errors


if __name__ == "__main__":
    import sys
    l, e = load(int(os.environ["MCA_LIMIT"]) if os.environ.get("MCA_LIMIT") else None)
    print("\n".join(l))
    if e: print(json.dumps(e, indent=1)[:4000])
    sys.exit(0)
