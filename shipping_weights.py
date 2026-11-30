"""
Shipping weights, run after every sync from maintenance.py.

Checkout delivery rates are weight based, so every variant needs a shipping weight:
- Wheels are always 15 kg each (boxed). Rates are set so 15 kg is one wheel ($20), 30 kg two wheels ($40), and so on.
  Every wheel variant is held at 15 kg, including sizes the sync adds later.
- Every other product type gets a typical boxed weight, but only where the variant has no weight yet. A weight
  someone has entered is never overwritten.

Weight tiers live in Shopify (Settings > Shipping and delivery > General profile). If WHEEL_KG changes, the tiers
must change with it.

Idempotent: a variant is only written when its weight would change. DRY_RUN=1 reports only.
"""
from sync import gql, DRY_RUN

WHEEL_KG = 15.0
DEFAULT_KG = {
    "Wheels": WHEEL_KG,
    "Wheel Bolt": 1, "Wheel Spacer": 2, "Merchandise": 0.5, "Accessories": 1, "Steering Wheels": 3,
    "Awning Accessories": 2, "Snorkel": 8, "Awning": 25, "Winch": 35, "Off-Road Suspension": 15,
    "Exhaust Tip": 1.5, "Universal Exhaust Parts": 3, "Exhaust Components": 3, "Exhaust Accessories": 1,
    "Exhaust Systems": 15, "Suspension": 8,
}

Q = """query($c:String){ productVariants(first:250, after:$c){ pageInfo{hasNextPage endCursor}
  nodes{ id product{ id productType } inventoryItem{ measurement{ weight{ value unit } } } } } }"""
M = """mutation($p:ID!,$v:[ProductVariantsBulkInput!]!){ productVariantsBulkUpdate(productId:$p, variants:$v){
  userErrors{ field message } } }"""

TO_KG = {"KILOGRAMS": 1, "GRAMS": 0.001, "POUNDS": 0.45359237, "OUNCES": 0.028349523}


def kg(weight):
    if not weight or weight.get("value") is None:
        return 0.0
    return float(weight["value"]) * TO_KG.get(weight.get("unit"), 1)


def target(product_type, current_kg):
    """Weight to write, or None to leave the variant alone."""
    if product_type == "Wheels":
        return None if abs(current_kg - WHEEL_KG) < 0.01 else WHEEL_KG
    if current_kg > 0:
        return None
    return DEFAULT_KG.get(product_type)


def variants():
    c = None
    while True:
        d = gql(Q, {"c": c})["productVariants"]
        yield from d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return
        c = d["pageInfo"]["endCursor"]


def plan(nodes):
    by_product = {}
    for v in nodes:
        p = v.get("product") or {}
        w = target(p.get("productType") or "", kg(((v.get("inventoryItem") or {}).get("measurement") or {}).get("weight")))
        if w is None:
            continue
        by_product.setdefault(p["id"], []).append(
            {"id": v["id"], "inventoryItem": {"measurement": {"weight": {"value": w, "unit": "KILOGRAMS"}}}})
    return by_product


def run():
    by_product = plan(variants())
    count = sum(len(v) for v in by_product.values())
    errors = []
    if not DRY_RUN:
        for pid, vs in by_product.items():
            for i in range(0, len(vs), 100):
                try:
                    errs = gql(M, {"p": pid, "v": vs[i:i + 100]})["productVariantsBulkUpdate"]["userErrors"]
                    if errs:
                        errors.append({"product": pid, "errors": errs[:3]})
                except Exception as ex:
                    errors.append({"product": pid, "error": str(ex)[:200]})
    verb = "that would be set" if DRY_RUN else "set"
    lines = ["", "## Shipping weights", f"- Variant weights {verb}: {count} across {len(by_product)} products"]
    return lines, errors


if __name__ == "__main__":
    l, e = run()
    print("\n".join(l)); print(e[:10])
