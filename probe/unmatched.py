"""Temporary, read only: why supplier products do not match. Prints counts and samples, changes nothing."""
import json, re, sys, collections
sys.path.insert(0, ".")
import sync

cfgs = {c["id"]: c for c in json.load(open("suppliers.json"))}
for sid in ("remus", "bilstein-revzone", "piranha"):
    cfg = cfgs[sid]; pre = cfg.get("sku_prefix", "")
    by_sku, by_title = sync.shopify_supplier_catalogue(cfg)
    ours = sync.shopify_products(cfg["query"])
    vs = [(p["title"], v["sku"] or "") for p in ours for v in p["variants"]]
    miss = [(t, s) for t, s in vs if not s or sync.sku_norm(s, pre) not in (by_sku or {})]
    nosku = sum(1 for t, s in miss if not s)
    print(f"\n=== {cfg['name']}: ours {len(ours)} products / {len(vs)} variants; supplier catalogue {len(by_sku or {})} part numbers; unmatched {len(miss)} ({nosku} with no SKU)", flush=True)
    pref = collections.Counter(re.match(r"[A-Za-z]*-?", s).group(0) for t, s in miss if s)
    print("our unmatched SKU prefixes:", pref.most_common(8))
    print("our unmatched samples:", [s for t, s in miss if s][:25])
    print("our unmatched titles:", [t for t, s in miss][:8])
    print("supplier part number samples:", list((by_sku or {}).keys())[:25], flush=True)
    if cfg.get("catalogue_path"):
        full = dict(cfg); full.pop("catalogue_path"); full["delay"] = 0.5
        fb, _ = sync.shopify_supplier_catalogue(full)
        hits = [s for t, s in miss if s and sync.sku_norm(s, pre) in (fb or {})]
        print(f"whole site catalogue {len(fb or {})} part numbers; unmatched ones found there: {len(hits)}", hits[:10], flush=True)
    keys = list((by_sku or {}).keys()); near = []
    for t, s in [m for m in miss if m[1]][:400]:
        n = sync.sku_norm(s, pre)
        if len(n) >= 5:
            k = next((k for k in keys if n in k or (len(k) >= 5 and k in n)), None)
            if k: near.append((s, k))
    print(f"near misses in first 400: {len(near)}", near[:15], flush=True)
