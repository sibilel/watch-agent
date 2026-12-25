#!/usr/bin/env python3
"""eBay.ca watch agent: searches 21 watches, filters, emails a digest via Gmail."""
import base64, json, os, smtplib, sys, time
from email.message import EmailMessage
import requests

CLIENT_ID = os.environ["EBAY_CLIENT_ID"]
CLIENT_SECRET = os.environ["EBAY_CLIENT_SECRET"]
GMAIL_USER = os.environ.get("GMAIL_USER", "sibilel@gmail.com")
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
TO_ADDR = os.environ.get("ALERT_TO", GMAIL_USER)
MODE = os.environ.get("MODE", "run")  # run | test | dry

MIN_PCT, MIN_SCORE = 98.0, 100
BEST_OFFER_MARGIN = 1.15
PRICE_FLOOR_RATIO = 0.40
REDROP = 0.05
STATE_FILE = "seen.json"

# name, search query, required words (all), required any-of (one), extra excludes, cap CAD
W = [
 ("Rolex Yacht-Master 37mm", "rolex yacht-master 37mm", ["rolex", "yacht"], ["37"], [], 10000),
 ("Rolex Submariner 14060M", "rolex submariner 14060m", ["rolex", "14060"], [], [], 10000),
 ("Cartier Santos Automatic Medium", "cartier santos automatic medium", ["cartier", "santos"], [], ["quartz", "dumont"], 6000),
 ("Tudor Black Bay 54", "tudor black bay 54", ["tudor", "54"], [], [], 4000),
 ("Tudor Black Bay 36mm", "tudor black bay 36", ["tudor", "black bay", "36"], [], [], 2500),
 ("Breitling Navitimer 38mm", "breitling navitimer 38mm", ["breitling", "navitimer"], ["38"], [], 3500),
 ("Grand Seiko (automatic)", "grand seiko automatic", ["grand seiko"], [], ["quartz", "9f", "4j"], 4000),
 ("Dubey & Schaldenbrand (automatic)", "dubey schaldenbrand automatic", ["dubey"], [], ["quartz"], 2000),
 ("Ming (automatic)", "ming watch automatic", ["ming"], ["watch", "automatic"], ["dynasty", "vase", "porcelain", "coin", "quartz"], 4000),
 ("Omega Pie Pan Constellation", "omega constellation pie pan", ["omega", "constellation"], ["pie pan", "pie-pan", "piepan"], ["quartz"], 2000),
 ("Ulysse Nardin Executive (automatic)", "ulysse nardin executive automatic", ["ulysse nardin", "executive"], [], ["quartz"], 5000),
 ("Panerai PAM 1552", "panerai pam 1552", ["panerai", "1552"], [], [], 5000),
 ("Vacheron Constantin Patrimony (automatic)", "vacheron constantin patrimony automatic", ["vacheron", "patrimony"], [], [], 8000),
 ("Cartier Tank (automatic)", "cartier tank automatic", ["cartier", "tank"], [], ["quartz"], 6000),
 ("Jaeger-LeCoultre Reverso (automatic)", "jaeger-lecoultre reverso automatic", ["jaeger", "reverso"], [], ["quartz"], 6000),
 ("Rolex Datejust", "rolex datejust", ["rolex", "datejust"], [], [], 5500),
 ("Rolex Milgauss", "rolex milgauss", ["rolex", "milgauss"], [], [], 8000),
 ("Rolex GMT-Master", "rolex gmt-master", ["rolex", "gmt"], [], [], 10000),
 ("Rolex Explorer 1016", "rolex explorer 1016", ["rolex", "1016"], [], [], 7500),
 ("Rolex Air-King 5700", "rolex air-king 5700", ["rolex", "5700"], [], [], 5000),
 ("IWC Ingenieur SL", "iwc ingenieur sl", ["iwc", "ingenieur"], [], [], 7000),
]

BAD = ["replica", "homage", "for parts", "parts only", "not working", "as is", "as-is",
       "aftermarket", "strap only", "band only", "bracelet only", "links only", "buckle",
       "clasp only", "empty box", "box only", "dial only", "bezel only", "movement only",
       "case only", "crystal only", "repair", "fake", "custom", "mod ",
       "watch part", " part ", " parts", "bead", "diamond bezel", "original bezel",
       "bezel insert", "genuine cal", "rotor", "fits ", "fit for", "for rolex",
       "compatible", "bracelet ref", "gasket", "crown only", "tube only",
       "pusher", "spring bar", "sticker", "ad only", "poster", "book", "catalog"]


def token():
    auth = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    r = requests.post("https://api.ebay.com/identity/v1/oauth2/token",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def search(tok, q, cap):
    hi = int(cap * BEST_OFFER_MARGIN)
    lo = int(cap * PRICE_FLOOR_RATIO)
    params = {"q": q, "limit": 100, "sort": "newlyListed",
        "filter": f"price:[{lo}..{hi}],priceCurrency:CAD,buyingOptions:{{FIXED_PRICE|BEST_OFFER}}"}
    r = requests.get("https://api.ebay.com/buy/browse/v1/item_summary/search", params=params,
        headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_CA"}, timeout=30)
    r.raise_for_status()
    return r.json().get("itemSummaries", [])


def evaluate(item, w):
    name, _, must, anyof, excl, cap = w
    t = item.get("title", "").lower()
    if not all(m in t for m in must): return None
    if anyof and not any(a in t for a in anyof): return None
    if any(b in t for b in BAD + excl): return None
    opts = item.get("buyingOptions", [])
    if not ("FIXED_PRICE" in opts or "BEST_OFFER" in opts): return None
    p = item.get("price", {})
    if p.get("currency") != "CAD": return None
    price = float(p["value"])
    ship = 0.0
    so = item.get("shippingOptions") or []
    if so and so[0].get("shippingCost"):
        ship = float(so[0]["shippingCost"].get("value", 0) or 0)
    total = price + ship
    s = item.get("seller", {})
    try:
        pct = float(s.get("feedbackPercentage", 0)); score = int(s.get("feedbackScore", 0))
    except ValueError:
        return None
    if pct < MIN_PCT or score < MIN_SCORE: return None
    best = "BEST_OFFER" in opts
    if total <= cap: kind = "UNDER CAP"
    elif best and total <= cap * BEST_OFFER_MARGIN: kind = "NEGOTIABLE (over cap, Best Offer)"
    else: return None
    return dict(id=item["itemId"], watch=name, title=item["title"], price=price, ship=ship, total=total,
        cap=cap, kind=kind, fmt="Buy It Now + Best Offer" if best and "FIXED_PRICE" in opts else
        ("Best Offer" if best else "Buy It Now"), seller=s.get("username", "?"), pct=pct, score=score,
        loc=(item.get("itemLocation") or {}).get("country", "?"), cond=item.get("condition", ""),
        url=item.get("itemWebUrl", ""))


def load():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {}


def mail(subject, body):
    m = EmailMessage(); m["From"] = GMAIL_USER; m["To"] = TO_ADDR; m["Subject"] = subject
    m.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(GMAIL_USER, GMAIL_APP_PASSWORD); s.send_message(m)


def fmt(h):
    d = h["total"] - h["cap"]
    delta = f"C${-d:,.0f} under cap" if d <= 0 else f"C${d:,.0f} over cap ({d / h['cap'] * 100:.0f}%)"
    flag = ""
    if h["total"] < h["cap"] * 0.5: flag = "\n  WARNING: price under 50% of cap, possible scam or fake."
    return (f"[{h['watch']}] {h['kind']}\n  {h['title']}\n  C${h['price']:,.2f} + C${h['ship']:,.2f} shipping = "
            f"C${h['total']:,.2f} ({delta})\n  {h['fmt']} | {h['cond']} | ships from {h['loc']}\n"
            f"  Seller {h['seller']}: {h['pct']}% positive, score {h['score']}{flag}\n  {h['url']}\n")


def main():
    if MODE == "test":
        mail("[Watch Agent] Test email", "Your watch agent can send email. Setup works.")
        print("test email sent"); return
    state = load(); tok = token(); hits = []
    for w in W:
        try:
            items = search(tok, w[1], w[5])
        except requests.HTTPError as e:
            print("search failed", w[0], e, file=sys.stderr); continue
        for it in items:
            h = evaluate(it, w)
            if not h: continue
            prev = state.get(h["id"])
            if prev is None or h["total"] <= prev * (1 - REDROP):
                hits.append(h); state[h["id"]] = h["total"]
        time.sleep(0.5)
    print(f"{len(hits)} new alerts")
    if hits and MODE != "dry":
        hits.sort(key=lambda h: (h["kind"] != "UNDER CAP", h["total"] / h["cap"]))
        top = hits[0]
        subj = f"[Watch] {len(hits)} new: {top['watch']} C${top['total']:,.0f}" if len(hits) > 1 else \
               f"[Watch] {top['watch']} - C${top['total']:,.0f} ({top['fmt']})"
        mail(subj, "\n".join(fmt(h) for h in hits))
    if MODE != "dry":
        json.dump(state, open(STATE_FILE, "w"))


if __name__ == "__main__":
    main()
