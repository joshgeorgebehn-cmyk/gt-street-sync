"""Temporary, read only: summarise a dry run report for the Mode Remus check."""
import json
r = json.load(open("report.json"))
print("dry_run:", r.get("dry_run"), "only:", r.get("only"), "errors:", r.get("errors"))
for k, v in r["suppliers"].items():
    print(k, {a: (b if not isinstance(b, list) else len(b)) for a, b in v.items()})
    for h in (v.get("held") or [])[:6]: print("  held:", h)
pc = [x for x in r.get("price_changes", [])]
print("price changes in dry run:", len(pc))
for x in pc[:12]: print("  ", {k: x.get(k) for k in ("product", "title", "sku", "from", "to")})
ups = sum(1 for x in pc if float(x.get("to", 0)) > float(x.get("from", 0))); print("up:", ups, "down:", len(pc) - ups)
