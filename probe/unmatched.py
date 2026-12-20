"""Temporary, read only: Bilstein matches with the supplier prefix fix, and a price sanity check."""
import json, sys
sys.path.insert(0, ".")
import sync
cfg = next(c for c in json.load(open("suppliers.json")) if c["id"] == "bilstein-revzone")
print("config supplier_sku_prefix:", cfg.get("supplier_sku_prefix"))
by_sku, _ = sync.shopify_supplier_catalogue(cfg)
ours = sync.shopify_products(cfg["query"])
vs = [(p["title"], v["sku"] or "", v["price"]) for p in ours for v in p["variants"]]
hits = [(t, s, pr, by_sku[sync.sku_norm(s, cfg["sku_prefix"])]) for t, s, pr in vs if s and sync.sku_norm(s, cfg["sku_prefix"]) in by_sku]
miss = [(t, s) for t, s, pr in vs if not s or sync.sku_norm(s, cfg["sku_prefix"]) not in by_sku]
print(f"variants {len(vs)}; matched {len(hits)}; unmatched {len(miss)}", flush=True)
diffs = []
for t, s, pr, rec in hits:
    if pr and pr > 0:
        new = rec[0] - 1
        diffs.append((abs(new - pr) / pr, s, pr, new))
diffs.sort(reverse=True)
print("price change if applied: over 30%:", sum(1 for d in diffs if d[0] > .3), "| 10 to 30%:", sum(1 for d in diffs if .1 < d[0] <= .3), "| under 10%:", sum(1 for d in diffs if d[0] <= .1))
print("biggest differences:", [(s, pr, round(n, 2)) for d, s, pr, n in diffs[:12]])
print("still unmatched samples:", [s for t, s in miss][:30], flush=True)
