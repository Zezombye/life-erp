#!/usr/bin/python3

"""Monitor the fr.venum.com cart for price drops and stock decreases, and the "Nouveautés" collection for new products.

Usage:
    python check_venum.py

The cart is read with the fr.venum.com cookies of the most recently used Firefox profile (Cloudflare lets these requests through).
Alerts and crashes are posted to the #venum Discord channel.

State files (next to this script):
    venum_cart.json: tracked cart variants, keyed by variant id. Doubles as a backup of the cart content.
        Variants that leave the cart stay tracked; delete their entry to stop tracking them.
    venum_seen_products.json: products already seen in the "Nouveautés" collection. The first run only seeds it, without alerting.
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import requests

import discord_app

DISCORD_CHANNEL_ID = "1568217060343939203"  # #venum
BASE_URL = "https://fr.venum.com"
SCRIPT_DIR = Path(__file__).resolve().parent
CART_FILE = SCRIPT_DIR / "venum_cart.json"
SEEN_PRODUCTS_FILE = SCRIPT_DIR / "venum_seen_products.json"
FIREFOX_PROFILES_DIR = Path(os.environ["APPDATA"]) / "Mozilla" / "Firefox" / "Profiles"
UNKNOWN_STOCK = 999
LOW_STOCK_THRESHOLD = 10  # Stock decreases are only alerted below this

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:159.0) Gecko/20100101 Firefox/159.0"
ACCEPT_LANGUAGE = "fr,fr-FR;q=0.9,en-US;q=0.8,en;q=0.7"
REQUEST_TIMEOUT = 30

FASTSIMON_URL = "https://api.fastsimon.com/categories_navigation"
FASTSIMON_PARAMS = {
    "request_source": "v-next",
    "src": "v-next",
    "UUID": "82eece43-43c4-4fef-a865-d5a6650281fe",
    "uuid": "82eece43-43c4-4fef-a865-d5a6650281fe",
    "store_id": "56717476027",
    "api_type": "json",
    "category_id": "604628746564",  # "Nouveautés" (/collections/new-products)
    "facets_required": "0",
    "products_per_page": "999",
    "with_product_attributes": "true",
    "qs": "false",
}


def alert(message):
    print(f"[ALERT] {message}")
    discord_app.send_message(DISCORD_CHANNEL_ID, message)


def format_price(cents):
    return f"{cents / 100:.2f}€"


def load_firefox_cookies(host):
    """Return the cookies Firefox would send to `host`, from the most recently used profile."""
    cookie_dbs = list(FIREFOX_PROFILES_DIR.glob("*/cookies.sqlite"))
    if not cookie_dbs:
        raise FileNotFoundError(f"No cookies.sqlite found in {FIREFOX_PROFILES_DIR}")
    cookie_db = max(cookie_dbs, key=lambda p: p.stat().st_mtime)

    # Firefox locks the DB while running: read a copy, including the WAL so recently set cookies are present
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ("", "-wal"):
            src = cookie_db.with_name(cookie_db.name + suffix)
            if src.exists():
                shutil.copy2(src, Path(tmp) / src.name)
        con = sqlite3.connect(Path(tmp) / cookie_db.name)
        try:
            rows = con.execute("SELECT host, name, value FROM moz_cookies").fetchall()
        finally:
            con.close()

    # Leading dot = domain cookie (also sent to subdomains), no dot = host-only cookie
    matching = [
        (cookie_host, name, value) for cookie_host, name, value in rows
        if cookie_host == host or (cookie_host.startswith(".") and (host == cookie_host[1:] or host.endswith(cookie_host)))
    ]
    # On name conflicts, the most specific domain wins
    matching.sort(key=lambda row: len(row[0]))
    return {name: value for _, name, value in matching}


def make_session():
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": ACCEPT_LANGUAGE})
    host = urlsplit(BASE_URL).hostname
    for name, value in load_firefox_cookies(host).items():
        session.cookies.set(name, value, domain=host)
    return session


def fetch(session, url, **kwargs):
    response = session.get(url, timeout=REQUEST_TIMEOUT, **kwargs)
    if response.headers.get("cf-mitigated") == "challenge":
        raise RuntimeError(f"Cloudflare challenge on {url}: browse fr.venum.com in Firefox to refresh the cookies, then retry")
    return response


def fetch_variant_stocks(session, product_path):
    """Return {variant_id: stock}, parsed from the stock counter script of the product page."""
    response = fetch(session, BASE_URL + product_path)
    response.raise_for_status()
    match = re.search(r"const variantStock = \{(.*?)\};", response.text, re.DOTALL)
    if match is None:
        print(f"WARNING: no variantStock found on {BASE_URL}{product_path}, stock unknown")
        return {}
    return {variant_id: int(stock) for variant_id, stock in re.findall(r'"(\d+)"\s*:\s*(-?\d+)', match.group(1))}


def save_json(path, data):
    path.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")


def check_cart(session):
    response = fetch(session, f"{BASE_URL}/cart.js", headers={
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    })
    response.raise_for_status()
    cart = response.json()

    tracked = json.loads(CART_FILE.read_text(encoding="utf-8")) if CART_FILE.exists() else {}
    new_variant_ids = set()
    for item in cart["items"]:
        variant_id = str(item["variant_id"])
        if variant_id not in tracked:
            print(f"Now tracking: {item['title']}")
            new_variant_ids.add(variant_id)
            tracked[variant_id] = {
                "title": item["title"],
                "price_cents": item["price"],
                "url": BASE_URL + item["url"],
                "stock": UNKNOWN_STOCK,
            }
        tracked[variant_id]["cart_quantity"] = item["quantity"]
    # Save right away so the backup holds the cart content even if a product check below fails
    save_json(CART_FILE, tracked)

    variant_ids_by_product = {}
    for variant_id, entry in tracked.items():
        variant_ids_by_product.setdefault(urlsplit(entry["url"]).path, []).append(variant_id)

    for product_path, variant_ids in variant_ids_by_product.items():
        response = fetch(session, f"{BASE_URL}{product_path}.js")
        if response.status_code == 404:
            for variant_id in variant_ids:
                alert(f"**Product no longer exists**: {discord_app.link(tracked[variant_id]['title'], "<"+tracked[variant_id]['url']+">")}")
            continue
        response.raise_for_status()
        variants = {str(variant["id"]): variant for variant in response.json()["variants"]}
        stocks = fetch_variant_stocks(session, product_path)

        for variant_id in variant_ids:
            entry = tracked[variant_id]
            variant = variants.get(variant_id)
            if variant is None:
                alert(f"**Variant no longer exists**: {discord_app.link(entry['title'], "<"+entry['url']+">")}")
                continue
            price = variant["price"]
            stock = stocks.get(variant_id, UNKNOWN_STOCK if variant["available"] else 0)
            if variant_id not in new_variant_ids:
                if price < entry["price_cents"]:
                    alert(f"**Price drop**: {discord_app.link(entry['title'], "<"+entry['url']+">")}: {format_price(entry['price_cents'])} -> {format_price(price)}")
                if stock < entry["stock"] and stock < LOW_STOCK_THRESHOLD:
                    alert(f"**Low stock**: {discord_app.link(entry['title'], "<"+entry['url']+">")}: {entry['stock']} -> {stock} left")
            entry["price_cents"] = price
            entry["stock"] = stock
            print(f"{entry['title']}: {format_price(price)}, stock {stock}")

    save_json(CART_FILE, tracked)


def check_new_products():
    # Fetch every page: the collection order is personalized, so an old product can surface on the first pages
    products = {}
    page = 1
    while True:
        response = requests.get(FASTSIMON_URL, params={**FASTSIMON_PARAMS, "page_num": page}, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": ACCEPT_LANGUAGE,
            "Referer": BASE_URL + "/",
        }, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        for item in data["items"]:
            if item.get("promotile"):  # Promo banners mixed in with the products
                continue
            products[item["id"]] = item
        if page >= data["total_p"]:
            break
        page += 1

    if not SEEN_PRODUCTS_FILE.exists():
        print(f"First run: seeding {len(products)} products from the new products collection")
        seen = {}
    else:
        seen = json.loads(SEEN_PRODUCTS_FILE.read_text(encoding="utf-8"))
        for product_id, item in products.items():
            if product_id not in seen:
                # "t" is the first image of the product
                alert(f"**New product**: {discord_app.link(item['l'], '<'+BASE_URL + item['u']+'>')} - {item['p']}€ {discord_app.link('Image', item['t'])}")

    seen.update({product_id: item["l"] for product_id, item in products.items()})
    save_json(SEEN_PRODUCTS_FILE, seen)


def main():
    # Product titles contain non-cp1252 characters, which crash print() when stdout is redirected on Windows
    sys.stdout.reconfigure(encoding="utf-8")
    session = make_session()
    check_cart(session)
    check_new_products()


if __name__ == "__main__":
    with discord_app.report_crashes(DISCORD_CHANNEL_ID):
        main()
