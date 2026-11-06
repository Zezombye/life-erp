#!/usr/bin/python3

"""Monitor Vinted searches for new size S items that can be bought (shipped to France), within each search's max price and not made of excluded materials.

Usage:
    python check_vinted.py

Vinted is searched with an anonymous session, no browser cookies needed.
Alerts and crashes are posted to the #vinted Discord channel.

State files (next to this script):
    vinted_seen_products.json: items already seen in any search, shared since searches overlap. The first run only seeds it, without alerting.
        Items over the max price are not marked as seen, so they are alerted if their price drops.
    vinted_item_details.json: details of the unseen items that are only on the item page (shipping price, description, material), so it is not fetched again on every run.
"""

import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin

import requests

import discord_app

DISCORD_CHANNEL_ID = "1568217020141670492"  # #vinted
SCRIPT_DIR = Path(__file__).resolve().parent
SEEN_FILE = SCRIPT_DIR / "vinted_seen_products.json"
ITEM_DETAILS_FILE = SCRIPT_DIR / "vinted_item_details.json"

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:159.0) Gecko/20100101 Firefox/159.0"
ACCEPT_LANGUAGE = "fr,fr-FR;q=0.9,en-US;q=0.8,en;q=0.7"
REQUEST_TIMEOUT = 30

VINTED_URL = "https://www.vinted.fr"
API_URL = "https://api.vinted.fr/svc-catalogue/items"
SIZE_S_ID = "207"
BRAND_IDS = "325716,166640,199362"  # UFC, Venum, Venom
EXCLUDED_MATERIALS = {"Polyester", "Élasthanne"}  # As named by Vinted. Items made of any of them are not alerted
EXCLUDED_TEXT = re.compile(r"rash[\s-]?guard", re.IGNORECASE)  # Items with this in their title or description are not alerted
DESCRIPTION_MAX_LENGTH = 500  # Characters, so the alert fits in a Discord message
# Emoji blocks (pictographs, flags, misc symbols, dingbats, stars...) and the invisible characters combining them (variation selectors, joiner, keycap, tags)
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0E\uFE0F\u200D\u20E3\U000E0020-\U000E007F]")
# (search_text, brand_ids, max_price). Shirt searches are also done with the size S filter.
# max_price is in euros, buyer protection fee and shipping included. An item found by several searches gets the highest max price.
SEARCHES = [
    ("tshirt", BRAND_IDS, 40),
    ("shirt", BRAND_IDS, 40),
    ("shirt venum", None, 40),
    ("shirt ufc", None, 40),
    ("tshirt venum", None, 40),
    ("tshirt ufc", None, 40),
    ("venum shirt", None, 40),
    ("ufc shirt", None, 40),
    ("venum tshirt", None, 40),
    ("ufc tshirt", None, 40),
]


def alert(message):
    print(f"[ALERT] {message}")
    discord_app.send_message(DISCORD_CHANNEL_ID, message)


def save_json(path, data):
    path.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")


def make_session():
    """Return an anonymous session and the headers for API requests."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": ACCEPT_LANGUAGE})
    # The homepage sets the access_token_web cookie (valid 24h) required by the API
    session.get(VINTED_URL + "/", timeout=REQUEST_TIMEOUT).raise_for_status()
    if session.cookies.get("access_token_web") is None:
        raise RuntimeError(f"{VINTED_URL} did not set the access_token_web cookie, cannot query the API")

    # Same headers as the website; X-Anon-Id is not required but makes the requests look like the browser's
    api_headers = {
        "Accept": "application/json, text/plain, */*",
        "Platform": "web",
        "x-next-app": "marketplace-web",
        "Locale": "fr-FR",
        "Origin": VINTED_URL,
        "Referer": VINTED_URL + "/",
    }
    anon_id = session.cookies.get("anon_id")
    if anon_id is not None:
        api_headers["X-Anon-Id"] = anon_id
    return session, api_headers


def fetch_translation(session, api_headers, item_id):
    """Return the title and description of the item translated to French by Vinted, like the website's "Traduire" button does. French texts are returned as is."""
    response = session.get(f"{VINTED_URL}/api/v2/items/{item_id}/plugins/translatable", params={"localize": "true"}, headers=api_headers, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    plugins = {plugin["name"]: plugin["data"] for plugin in response.json()["plugins"]}
    # {"lines": [{"elements": [{"type": "text", "value": "<title>", "style": "title"}]}, {"elements": [<size, status, brand...>]}]}
    titles = [element["value"] for line in plugins["summary"]["lines"] for element in line["elements"] if element["style"] == "title"]
    if len(titles) != 1:
        raise RuntimeError(f"Expected one title in the translation of item {item_id}, found {titles}: the API changed")
    return titles[0], plugins["description"]["description"]


def fetch_item_details(session, api_headers, item_id, item_url):
    """Return the details missing from search results, or None if the item can't be bought:
    {"shipping_price": "3.95", "title": "<in French>", "description": "<in French>", "material": "Polyester, Élasthanne" or None if not given}

    Some foreign items are listed but can't be shipped to France, so they have no buy button.
    """
    response = session.get(item_url, timeout=REQUEST_TIMEOUT)
    if response.status_code == 404:  # Deleted since the search
        return None
    response.raise_for_status()
    # The page data is Next.js flight data, sent in JS strings: self.__next_f.push([1,"..."])
    chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', response.text)
    page_data = "".join(json.loads(chunk) for chunk in chunks)

    shipping_available = set(re.findall(r'"isShippingAvailable":(true|false)', page_data))
    if len(shipping_available) != 1:
        raise RuntimeError(f"Expected one isShippingAvailable value in {item_url}, found {sorted(shipping_available)}: the page format changed")
    if shipping_available == {"false"}:
        return None

    def decode_json_after(marker):
        index = page_data.find(marker)
        if index == -1:
            raise RuntimeError(f"{marker} not found in {item_url}: the page format changed")
        return json.JSONDecoder().raw_decode(page_data, index + len(marker))[0]

    # {"services":{...,"shipping":{"type":"shipping","originalPrice":{...},"finalPrice":{"amount":"3.95","currencyCode":"EUR"},...}}}. The cheapest shipping option
    shipping_price = decode_json_after('"pricingServices":')["services"]["shipping"]["finalPrice"]
    if shipping_price["currencyCode"] != "EUR":
        raise RuntimeError(f"Shipping of {item_url} is priced in {shipping_price['currencyCode']}, expected EUR")
    # [{"code":"brand",...},{"code":"material","data":{"title":"Matière","value":"Polyester, Élasthanne"},...},...]
    attributes = decode_json_after('{"data":{"attributes":')
    materials = [attribute["data"]["value"] for attribute in attributes if attribute["code"] == "material"]
    title, description = fetch_translation(session, api_headers, item_id)
    return {
        "shipping_price": shipping_price["amount"],
        "title": title,
        "description": description,
        "material": materials[0] if materials else None,
    }


def check_searches():
    session, api_headers = make_session()

    items = {}
    max_prices = {}
    for search_text, brand_ids, max_price in SEARCHES:
        # Without the size filter, items listed as S under another size category are found too
        for size_id in (None, SIZE_S_ID) if "shirt" in search_text else (None,):
            params = {
                "page": 1,
                "per_page": 999,  # Capped at 96 by Vinted
                "search_text": search_text,
                "order": "newest_first",
            }
            # The website's brand_ids[]=... URL parameters are ignored by the API, which takes comma-separated attribute_ids
            if brand_ids is not None:
                params["attribute_ids[brand]"] = brand_ids
            if size_id is not None:
                params["attribute_ids[size]"] = size_id
            response = session.get(API_URL, params=params, headers=api_headers, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            for item in response.json()["items"]:
                # Price with the buyer protection fee, the shipping price is only known from the item page
                total_item_price = item["total_item_price"]
                if total_item_price["currency_code"] != "EUR":
                    raise RuntimeError(f"Item {item['id']} is priced in {total_item_price['currency_code']}, expected EUR")
                # The label looks like "<title>, Marque: UFC, État: Neuf sans étiquette, Taille: S, 24.99 €, 26.94 €"
                if "Taille: S," in item["item_box"]["accessibility_label"] and re.search(r"\bMarque: (UFC|Venum|Venom),", item["item_box"]["accessibility_label"], re.IGNORECASE) and Decimal(total_item_price["amount"]) <= max_price:
                    item_id = str(item["id"])
                    items[item_id] = item
                    max_prices[item_id] = max(max_price, max_prices.get(item_id, 0))

    too_expensive = set()
    item_details = json.loads(ITEM_DETAILS_FILE.read_text(encoding="utf-8")) if ITEM_DETAILS_FILE.exists() else {}
    if not SEEN_FILE.exists():
        print(f"First run: seeding {len(items)} items")
        seen = {}
    else:
        seen = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        # newest_first is not by listing date, even with a brand filter: bumped/edited old listings come back in the results, and the order varies between identical requests.
        # Item ids are sequential, so an unseen item older than the newest seen one is an old listing, not a new one
        newest_seen_id = max(map(int, seen), default=0)
        for item_id, item in items.items():
            if item_id in seen:
                continue
            item_url = urljoin(VINTED_URL, item["url"])
            if item_id not in item_details:
                item_details[item_id] = fetch_item_details(session, api_headers, item_id, item_url)
            details = item_details[item_id]
            # Items excluded here are still marked as seen below, to not fetch their page on every run
            if details is None:
                print(f"Not buyable, no alert: {item['title']} {item_url}")
                continue
            if details["material"] is not None and EXCLUDED_MATERIALS.intersection(details["material"].split(", ")):
                print(f"Made of {details['material']}, no alert: {item['title']} {item_url}")
                continue
            if any(EXCLUDED_TEXT.search(text) for text in (item["title"], details["title"], details["description"])):
                print(f"Excluded text in title or description, no alert: {item['title']} {item_url}")
                continue
            total_price = Decimal(item["total_item_price"]["amount"]) + Decimal(details["shipping_price"])
            if total_price > max_prices[item_id]:
                print(f"Over {max_prices[item_id]} € with shipping ({total_price} €), no alert: {item['title']} {item_url}")
                too_expensive.add(item_id)
                continue
            old_listing = " [old listing]" if int(item_id) < newest_seen_id else ""
            title = " ".join(EMOJI.sub("", details["title"]).split())
            # Without emojis and hashtags, and on one line
            description = " ".join(re.sub(r"#\w+", "", EMOJI.sub("", details["description"])).split())
            description = re.sub(r"Couleur : \w+", "", description)
            description = description.replace("Je vends le vêtement suivant : ", "")
            description = description.replace("Taille : Correspond à une taille S", "")
            description = description.replace("Ce vêtement a été très peu porté et est, bien entendu, authentique. Les éventuels défauts sont visibles sur les photos.", "")
            description = description.replace("Modes de paiement : Vinted Wallet PayPal (entre amis)", "")
            description = description.replace("Vente définitive. Aucune garantie ni retour ne sera accepté, car il s'agit d'une vente entre particuliers.", "")
            description = re.sub(r"\s+", " ", description).strip()
            if len(description) > DESCRIPTION_MAX_LENGTH:
                description = description[:DESCRIPTION_MAX_LENGTH - 1] + "…"
            # Search results only contain the first photo
            alert(f"**New Vinted item{old_listing}**: {discord_app.link(title, "<"+item_url+">")}, {discord_app.escape_markdown(description)}, {'Matière: '+discord_app.escape_markdown(details['material'])+', ' if details['material'] else ''}{total_price} € {discord_app.link('Image', item['photos'][0]['url'])}")

    seen.update({item_id: item["title"] for item_id, item in items.items() if item_id not in too_expensive})
    save_json(SEEN_FILE, seen)
    save_json(ITEM_DETAILS_FILE, {item_id: details for item_id, details in item_details.items() if item_id not in seen})


def main():
    # Item titles contain non-cp1252 characters, which crash print() when stdout is redirected on Windows
    sys.stdout.reconfigure(encoding="utf-8")
    check_searches()


if __name__ == "__main__":
    with discord_app.report_crashes(DISCORD_CHANNEL_ID):
        main()
