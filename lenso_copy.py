"""Lenso wheel descriptions, written in GT Street's own words from facts Lenso publishes on its own product pages.

Each family has one opening paragraph; {finish} is the finish named in the product title. Facts only: load ratings,
brake clearance, dish depth and finishes come from Lenso's page for that wheel. We sell beadlock STYLE wheels, never
true beadlock wheels, so the copy says "beadlock style".

Applied by maintenance.py (lenso_pass). The paragraph carries class "gt-intro" so it is replaced, not duplicated,
on every run. Sizes, PCDs and offsets below it are left to the existing variant driven lines and fitment table.
"""
import re

FAMILIES = {
    "marvel": "The Marvel is a Lenso trademark 4x4 wheel, finished here in {finish}. It pairs a beadlock style ring with a sharp, "
              "aggressive centre face, and carries a 1,250 kg load rating with ultra brake clearance, so it suits GVM upgrades "
              "as well as the street. Also offered in Satin Black, Dirty Bronze, Graphite Grey and Full Polished.",
    "argo": "The Argo is a Lenso 4x4 wheel with a beadlock style ring and a clean, aggressive centre face, finished here in {finish}. "
            "It carries a 1,250 kg load rating with ultra brake clearance, suitable for GVM upgrades. Also offered in Satin Black, "
            "Dirty Bronze, Graphite Grey and Full Machined.",
    "cartel": "The Cartel is one of Lenso's newest 4x4 designs, finished here in {finish}. A beadlock style look and a muscular centre "
              "face sit on a 1,500 kg load rating with ultra brake clearance, a good match for GVM upgrades and touring setups. "
              "Also offered in Satin Black, Dirty Bronze and Hyper Black.",
    "dinero": "The Dinero is a Lenso 4x4 wheel with a multi spoke face and deep dish look, finished here in {finish}. It carries a "
              "1,500 kg load rating with ultra brake clearance, built for GVM upgrades and touring. Also offered in Satin Black, "
              "Dirty Bronze and Graphite Grey.",
    "gravel": "The Gravel is a Lenso off road wheel with a beadlock style ring and ultra brake clearance, finished here in {finish}. "
              "Also offered in Satin Black, Copper Tint and Passion Black.",
    "m-79": "The M-79 is Lenso's wheel for the 70 Series and 100 Series LandCruiser, finished here in {finish}. It has a beadlock style "
            "ring with a sharp concave face, a 1,500 kg load rating for GVM upgrades, track correction fitments and a pop out centre "
            "cap for manual hub access. Also offered in Satin Black, Dirty Bronze, Graphite Grey and Full Polished.",
    "amada": "The Amada is Lenso's rugged 4x4 wheel with a beadlock style ring, finished here in {finish}. Lenso lists it for off road "
             "use only, not for on road use, and rates it for GVM upgrades; load ratings depend on size and offset, so confirm yours "
             "with us before ordering.",
    "d-1r evo": "The D-1R Evo brings back Lenso's 5 spoke dished design with a modern update, finished here in {finish}. It has ultra "
                "brake clearance and a deep dish look with barrels over 100 mm, made for performance and aggressive fitments. "
                "Also offered in Satin Black, Hyper Silver Mirror Lip, Copper Edition and Gloss Black Milled Mirror Lip.",
    "d-1r": "The D-1R is the original Lenso 5 spoke one piece wheel, finished here in {finish}. Its deep dish reaches over 100 mm on "
            "the 20x10.",
    "d-1se": "The D-1SE is a 5 spoke Lenso street and race wheel with a double stepped dish and ultra brake clearance for most "
             "performance vehicles, finished here in {finish}. Sized for 4 stud and 5 stud cars. Also offered in Gloss Black "
             "Mirror Lip, Hyper Silver Mirror Lip and Copper Volk.",
    "d-1sf": "The D-1SF is Lenso's flow formed 5 spoke wheel, built lighter and stronger for street and track, finished here in {finish}. "
             "The milled spoke effect and up to 95 mm of dish are offered in 18 inch sizes for 5 stud vehicles.",
    "90-z": "The 90-Z is one of Lenso's most popular lines: a 5 split spoke design with up to 85 mm of dish, finished here in {finish}. "
            "Offered in 18 inch sizes for 5 stud vehicles.",
    "bsx": "The BSX is Lenso's classic mesh wheel with studs, over 70 mm of dish and a screw on metallic cap, finished here in {finish}. "
           "A 17 inch wheel for 4 stud and 5 stud cars, a long time favourite on E30 BMWs and later European models.",
    "v1n": "The V1N is a Lenso street and track wheel with a 10 split spoke design, finished here in {finish}. It offers strong brake "
           "clearance and ventilation, and a lightweight build trusted in Australian drift and motorsport. Also offered in Gloss "
           "Black and Hyper Black.",
}

# longest key first so "d-1r evo" is tried before "d-1r"
_ORDER = sorted(FAMILIES, key=len, reverse=True)
INTRO_RE = re.compile(r'<p class="gt-intro">.*?</p>\s*', re.S)
SOLD_RE = re.compile(r'<p>[^<]*sold and priced per wheel[^<]*</p>\s*', re.I)
SOLD = "<p>Sold and priced per wheel, so select the quantity your vehicle needs.</p>"


def family_and_finish(title):
    """('marvel', 'Dirty Bronze') from 'Lenso Marvel Wheel Dirty Bronze'; None when not a known Lenso family."""
    t = re.sub(r"\s+", " ", re.sub(r"\(.*?\)", "", title)).replace("Lenso", "", 1).strip()
    low = t.lower()
    for k in _ORDER:
        if low.startswith(k):
            rest = t[len(k):].strip()
            rest = re.sub(r"^wheel\s*", "", rest, flags=re.I).strip()
            return k, rest
    return None


def rewrite(title, body):
    ff = family_and_finish(title)
    if not ff:
        return body
    fam, finish = ff
    raw = FAMILIES[fam] if finish else FAMILIES[fam].replace(", finished here in {finish}", "")
    text = raw.format(finish=finish)
    base = SOLD_RE.sub("", INTRO_RE.sub("", body or ""), count=1)
    return f'<p class="gt-intro">{text}</p>{SOLD}' + base


# LOADED Wheels (Australian owned and designed). Facts from LOADED's own product pages.
LOADED = {
    "canning": "The Canning is a flow formed LOADED wheel for four wheel drivers who tow and carry heavy loads, finished here in {finish}. "
               "It is rated to 1,675 kg, suits GVM upgrades, and is named after the Canning Stock Route, one of Australia's toughest remote 4WD tracks.",
    "stockton": "The Stockton is a flow formed LOADED wheel for four wheel drivers who tow and carry heavy loads, finished here in {finish}. "
                "It is rated to 1,675 kg, suits GVM upgrades, and is named after Stockton Beach near Newcastle.",
    "gibb": "The Gibb is a flow formed LOADED wheel designed for 70 Series Land Cruisers and GQ/GU Patrols, finished here in {finish}. "
            "It is rated to 1,675 kg, with staggered offsets for 79 Series track adjustment, self cleaning vents in the lip to clear water "
            "and mud, and full length caps with removable hub access.",
    "gunbarrel": "The Gunbarrel is a flow formed LOADED wheel, finished here in {finish}. Flow forming lifts tensile strength for higher "
                 "load capacity and shock resistance, and LOADED backs the wheel with a lifetime structural warranty.",
    "ellis": "The Ellis is a flow formed LOADED wheel for towing, heavy loads and GVM upgrades, finished here in {finish}. It is rated "
             "to 1,675 kg and is Australian owned and designed.",
    "carson": "The Carson is a flow formed LOADED wheel built for towing, load carrying and GVM upgrades, finished here in {finish}. "
              "It is rated to 1,675 kg and is Australian owned and designed.",
}


def rewrite_loaded(title, body):
    m = re.match(r"LOADED\s+(\w+)\s*(.*)", title.strip(), re.I)
    if not m or m.group(1).lower() not in LOADED:
        return body
    text = LOADED[m.group(1).lower()].format(finish=m.group(2).strip() or "this finish")
    base = SOLD_RE.sub("", INTRO_RE.sub("", body or ""), count=1)
    return f'<p class="gt-intro">{text}</p>{SOLD}' + base


# Premium range: one brand level paragraph, no per model claims (these are ordered in; specifications are confirmed with the
# manufacturer's published data before an order is placed). Brand facts kept to what is widely published.
PREMIUM = {
    "bbs": "{name} is part of the BBS range, the German wheel maker with a long motorsport record. BBS wheels are supplied to order, "
           "so we confirm size, PCD, offset and finish with you before the order is placed.",
    "oz racing": "{name} is part of the OZ Racing range, the Italian wheel maker with a long record in motorsport. OZ wheels are "
                 "supplied to order, so we confirm size, PCD, offset and finish with you before the order is placed.",
    "rays": "{name} is part of the RAYS range, the Japanese wheel maker behind the Volk Racing and Gram Lights lines. RAYS wheels are "
            "supplied to order, so we confirm size, PCD, offset and finish with you before the order is placed.",
    "work": "{name} is part of the WORK range, the Japanese wheel maker known for its Emotion and Meister lines. WORK wheels are "
            "supplied to order, so we confirm size, PCD, offset and finish with you before the order is placed.",
    "enkei": "{name} is part of the Enkei range, the Japanese wheel maker with a long record in motorsport. Enkei wheels are supplied "
             "to order, so we confirm size, PCD, offset and finish with you before the order is placed.",
    "concaver": "{name} is part of the Concaver range. Concaver wheels are supplied to order, so we confirm size, PCD, offset and "
                "finish with you before the order is placed.",
}


def rewrite_premium(title, body):
    low = title.lower()
    key = next((k for k in PREMIUM if low.startswith(k)), None)
    if not key:
        return None
    text = PREMIUM[key].format(name=title.strip())
    base = SOLD_RE.sub("", INTRO_RE.sub("", body or ""), count=1)
    return f'<p class="gt-intro">{text}</p>{SOLD}' + base


def rewrite_any(title, body):
    if title.lower().startswith("loaded"):
        return rewrite_loaded(title, body)
    p = rewrite_premium(title, body)
    return p if p is not None else rewrite(title, body)
