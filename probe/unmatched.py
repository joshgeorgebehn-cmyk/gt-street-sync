"""Temporary, read only: could Mode Auto Concepts keep the Remus range current? Changes nothing."""
import json, sys, re
sys.path.insert(0, ".")
import sync
st, txt = sync.http("https://modeautoconcepts.com/products.json?limit=1&page=1")
print("page1 status", st)
cfg = {"id": "mode-remus", "name": "Mode Auto Concepts", "store": "https://modeautoconcepts.com", "brand": "Remus", "delay": 0.5}
by_sku, _ = sync.shopify_supplier_catalogue(cfg)
print("whole catalogue part numbers:", len(by_sku or {}), sync.SALE_STATS.get("mode-remus"), flush=True)
ex = next(c for c in json.load(open("suppliers.json")) if c["id"] == "remus")
ours = sync.shopify_products(ex["query"])
vs = [(p["title"], v["sku"] or "", v["price"]) for p in ours for v in p["variants"]]
hits = [(s, pr, by_sku[sync.sku_norm(s, "REM-")]) for t, s, pr in vs if s and sync.sku_norm(s, "REM-") in (by_sku or {})]
print(f"our Remus variants {len(vs)}; found at Mode Auto Concepts {len(hits)}", flush=True)
d = sorted(((abs(h[2][0] - 1 - h[1]) / h[1], h[0], h[1], h[2][0], h[2][1]) for h in hits if h[1]), reverse=True)
print("price diff over 30%:", sum(1 for x in d if x[0] > .3), "10 to 30%:", sum(1 for x in d if .1 < x[0] <= .3), "under 10%:", sum(1 for x in d if x[0] <= .1))
print("samples (ours, theirs, in stock):", [(s, pr, p, a) for _, s, pr, p, a in d[:8]], [(s, pr, p, a) for _, s, pr, p, a in d[-5:]])
print("in stock at Mode:", sum(1 for h in hits if h[2][1]), "of", len(hits))
