"""Temporary, read only: CNC sitemap response and Alu-Cab part numbers. Changes nothing."""
import json, sys
sys.path.insert(0, ".")
import sync
for i in (1, 2):
    st, t = sync.http(f"https://cncwheels.com.au/product-sitemap{i}.xml")
    print(f"CNC sitemap {i}: status {st}, bytes {len(t)}, starts: {t[:300]!r}", flush=True)
st, t = sync.http("https://cncwheels.com.au/shop/")
print(f"CNC shop page: status {st}, bytes {len(t)}, starts: {t[:200]!r}", flush=True)
cfg = next(c for c in json.load(open("suppliers.json")) if c["id"] == "alucab")
by_sku, by_title = sync.shopify_supplier_catalogue(cfg)
ours = sync.shopify_products(cfg["query"])
print("Alu-Cab catalogue part numbers:", len(by_sku or {}), "sample:", list((by_sku or {}).keys())[:20])
print("Our Alu-Cab variants:", sum(len(p["variants"]) for p in ours), "sample (title, sku):", [(p["title"][:50], v["sku"]) for p in ours[:15] for v in p["variants"][:1]])
keys = list((by_sku or {}).keys())
near = []
for p in ours:
    for v in p["variants"]:
        n = sync.sku_norm(v["sku"] or "")
        if len(n) >= 4:
            k = next((k for k in keys if n in k or k in n), None)
            if k: near.append((v["sku"], k))
print("near matches:", len(near), near[:15])
tk = sum(1 for p in ours if sync.title_key(p["title"], "Alu-Cab") in (by_title or {}))
print("exact title matches available:", tk, "of", len(ours))
