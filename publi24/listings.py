"""Read listing cards and structured public detail fields."""
from datetime import datetime
from decimal import Decimal
from html import unescape
import json
import re
import unicodedata
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from .http import Failure, ORIGIN, checked, stamp
from .schema import warn


DEALS = {"sale": "de-vanzare", "rent": "de-inchiriat"}
KINDS = {"apartments": "apartamente", "houses": "case", "land": "terenuri"}


def slug(value):
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def number(value):
    if value is None:
        return None
    number_match = re.search(r"-?\d[\d \u00a0\u202f]*(?:[.,]\d+)?", str(value))
    if not number_match:
        return None
    digits = re.sub(r"\s", "", number_match[0]).replace(",", ".")
    parsed = Decimal(digits)
    return int(parsed) if parsed == int(parsed) else float(parsed)


def txt(node, selector=None):
    if node is not None and selector:
        node = node.select_one(selector)
    return node.get_text(" ", strip=True) if node else None


def structured(soup, wanted):
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(script.get_text(), strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and value.get("@type") == wanted:
            return value
    return {}


def listing_id(url):
    return urlsplit(url).path.rsplit("/", 1)[-1].removesuffix(".html")


def absolute(href):
    return urljoin(ORIGIN + "/", href)


def rooms_from_path(url):
    rooms = re.search(r"/apartamente-(\d+)-camere/", url)
    return int(rooms[1]) if rooms else 1 if "/garsoniera/" in url else None


def money(text):
    currency = re.search(r"\b(EUR|RON|USD|GBP|CHF)\b", text or "")
    if not currency:
        return None, None
    # Public cards use commas for groups of three digits in displayed prices.
    text = re.sub(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?=(?:\.\d+)?\s+[A-Z]{3}\b)",
                  lambda match: match[0].replace(",", ""), text)
    return number(text), currency[1]


def optional(value, expected, field, warnings, fallback=None):
    if isinstance(value, expected) and value:
        return value
    warn(warnings, field)
    return fallback


def row(product, source, url, warnings=None):
    offer, item = offer_item(product, warnings)
    place = optional(offer.get("availableAtOrFrom"), dict, "offers.availableAtOrFrom", warnings, {})
    address = optional(place.get("address"), dict, "offers.availableAtOrFrom.address", warnings, {})
    price, currency = number(offer.get("price")), offer.get("priceCurrency")
    seller = optional(offer.get("seller"), dict, "offers.seller", warnings, {})
    seller_type = optional(seller.get("@type"), str, "offers.seller.@type", warnings)
    unit = optional(item.get("floorSize"), dict, "offers.itemOffered.floorSize", warnings, {})
    description = optional(product.get("description"), str, "description", warnings)
    surface = number(unit.get("value")) if unit.get("unitText") in ("MTK", "m²", "m2") else None
    land = f"/{KINDS['land']}/" in url
    images = optional(product.get("image"), list, "image", warnings, [])
    urls = [optional(image.get("contentUrl") if isinstance(image, dict) else image,
                     str, "image.contentUrl", warnings) for image in images]
    return {
        "id": listing_id(url), "url": url, "source_url": source["source_url"],
        "retrieved_utc": source["retrieved_utc"], "title": product.get("name"),
        "description": unescape(description) if description else None,
        "deal": next((key for key, value in DEALS.items() if f"/{value}/" in url), None),
        "kind": next((key for key, value in KINDS.items() if f"/{value}/" in url), None),
        "price": price, "currency": currency, "price_per_m2": None,
        "price_per_m2_currency": None, "price_period_text": None,
        "usable_m2": None if land else surface,
        "built_m2": None, "land_m2": surface if land else None, "rooms": number(item.get("numberOfRooms")) or rooms_from_path(url),
        "floor": item.get("floorLevel"), "total_floors": None, "year_built": number(item.get("yearBuilt")),
        "county": address.get("addressRegion"), "city": address.get("addressLocality"),
        "neighbourhood": None, "address_text": address.get("streetAddress"), "location_text": None,
        "latitude": None, "longitude": None, "location_radius": None,
        "seller_type": {"Person": "private", "Organization": "agency"}.get(seller_type),
        "seller_schema_type": seller_type, "seller_name": seller.get("name"),
        "seller_profile_url": None, "availability": offer.get("availability"),
        "created_at": product.get("dateCreated") or product.get("datePublished"),
        "created_at_estimate": None, "valid_from_local": None, "listing_date_text": None,
        "refreshed_at_local": None, "modified_at": product.get("dateModified"),
        "auto_reposted": None, "ad_number": None, "views": None,
        "previous_price": None, "site_price_history": None,
        "photo_urls": list(dict.fromkeys(url for url in urls if url)), "photo_count": None,
        "attributes": {}, "partner_url": None, "promoted": None,
    }


def offer_item(product, warnings):
    offer = optional(product.get("offers"), dict, "offers", warnings, {})
    item = optional(offer.get("itemOffered"), dict, "offers.itemOffered", warnings, {})
    return offer, item


def search_page(source, warnings=None):
    soup = BeautifulSoup(source["body"], "html.parser")
    count = soup.select_one('meta[name="search-result-total-items"]')
    if not count or not count.get("content", "").isdigit():
        raise Failure(4, "search.total is missing or malformed", "drift")
    count = int(count["content"])
    cards = {}
    if count:
        items = optional(structured(soup, "ItemList").get("itemListElement"), list,
                         "search.itemListElement", warnings, [])
        records = {}
        for entry in items:
            entry = optional(entry, dict, "search.itemListElement[]", warnings, {})
            href = optional(entry.get("url"), str, "search.itemListElement[].url", warnings)
            if href:
                records[listing_id(absolute(href))] = entry
        for card in soup.select(".article-item[data-articleid]"):
            heading = card.select_one(".article-title a[href]")
            if not card["data-articleid"] or not heading:
                continue
            url = absolute(heading["href"])
            try:
                checked(url, "detail")
            except Failure:
                continue
            record = row(records.get(listing_id(url), {}), source, url, warnings)
            record["title"] = txt(heading)
            if not record["description"]:
                record["description"] = txt(card, ".article-description")
            visible_price = card.select_one(".article-price")
            price, currency = money(txt(visible_price, ".new-price") or txt(visible_price))
            if price is not None:
                record["price"], record["currency"] = price, currency
            info = txt(card, ".article-short-info")
            if info:
                unit_price, sep, area = info.partition("|")
                if sep:
                    record["price_per_m2"], record["price_per_m2_currency"] = money(unit_price)
                if re.search(r"\bm\s*[²2]", area or info):
                    key = "land_m2" if record["kind"] == "land" else "usable_m2"
                    if record[key] is None:
                        # Cards use dot-grouped thousands for land, while JSON-LD uses a numeric value.
                        area_text = area or info
                        if key == "land_m2":
                            area_text = re.sub(r"(?<=\d)\.(?=\d{3}(?:\D|$))", "", area_text)
                        record[key] = number(area_text)
            location = txt(card, ".article-location")
            if location:
                parts = [part.strip() for part in location.split(",")]
                record["location_text"] = location
                if len(parts) >= 2:
                    record["city"] = record["city"] or parts[-2]
                    record["county"] = record["county"] or parts[-1]
                if len(parts) >= 3:
                    record["neighbourhood"] = ", ".join(parts[:-2])
            record["listing_date_text"] = txt(card, ".article-date")
            record["auto_reposted"] = bool(card.select_one(".article-lbl-reposted"))
            record["promoted"] = bool(card.select_one(".art-promoted"))
            record["photo_count"] = number(txt(card, ".article-img-count-number"))
            photo = card.select_one(".art-img img")
            if photo and not record["photo_urls"]:
                url_photo = photo.get("data-src") or photo.get("src")
                if url_photo and not url_photo.startswith("data:"):
                    record["photo_urls"] = [absolute(url_photo)]
            cards.setdefault(record["id"], record)
        if not cards:
            raise Failure(4, "search.rows is missing or malformed for a nonzero total", "drift")
    pagination = soup.select_one("ul.pagination")
    current, next_url = 1, None
    if pagination:
        current = number(txt(pagination, "li.current"))
        following = pagination.select("li.arrow a[href]")
        if not isinstance(current, int):
            raise Failure(4, "search.page is missing or malformed", "drift")
        for link in following:
            if parse_qs(urlsplit(link["href"]).query).get("pag", ["1"]) == [str(current + 1)]:
                next_url = absolute(link["href"])
                break
        if not next_url and any((number(txt(link)) or 0) > current for link in pagination.select("li a")):
            raise Failure(4, "search.next_url is missing for a later page", "drift")
    build = re.search(r"/bundles/searchfilters_js\?[^\"'\s]+(?:&amp;|&)av=([\d.]+)", source["body"])
    if not build:
        warn(warnings, "search.site_build")
    return {"rows": list(cards.values()), "total": count, "page": current, "next_url": next_url,
            "site_build": build[1] if build else None}


def detail_page(source, warnings=None):
    if source["status"] in (404, 410):
        return None, None
    soup = BeautifulSoup(source["body"], "html.parser")
    product = structured(soup, "Product")
    heading = txt(soup, ".detail-title h1")
    if not heading and not product:
        raise Failure(4, "detail.title is missing or malformed", "drift")
    url = source["source_url"]
    record = row(product, source, url, warnings)
    record["title"] = heading or (unescape(record["title"]) if isinstance(record["title"], str) else record["title"])
    _, item = offer_item(product, warnings)
    properties = optional(item.get("additionalProperty"), list, "offers.itemOffered.additionalProperty", warnings, [])
    for entry in properties:
        entry = optional(entry, dict, "offers.itemOffered.additionalProperty[]", warnings, {})
        name = optional(entry.get("name"), str, "offers.itemOffered.additionalProperty[].name", warnings)
        if name and entry.get("value"):
            record["attributes"][name] = entry["value"]
    for attribute in soup.select(".article-attributes .attribute-item"):
        label, val = txt(attribute, ".attribute-label"), txt(attribute, ".attribute-value")
        if label and val:
            record["attributes"][label] = val
    attrs = {slug(key): value for key, value in record["attributes"].items()}
    for key, labels in {
        "usable_m2": ("suprafata-utila",), "built_m2": ("suprafata-construita", "suprafata-desfasurata"),
        "land_m2": ("suprafata-teren", "suprafata-terenului", "suprafata-totala-teren"),
        "rooms": ("numar-camere",), "year_built": ("anul-constructiei", "an-constructie"),
        "total_floors": ("numar-niveluri", "numar-etaje", "etaje"),
        "views": ("vizualizari",), "previous_price": ("pret-anterior", "pret-vechi"),
    }.items():
        if record[key] is None:
            record[key] = next((number(attrs[label]) for label in labels if label in attrs), None)
    record["floor"] = record["floor"] or attrs.get("etaj")
    location = soup.select_one(".detail-info p")
    if location:
        locations = [txt(link) for link in location.select("a.maincolor")]
        if len(locations) >= 2:
            record["county"] = record["county"] or locations[0]
            record["city"] = record["city"] or locations[1]
        area = location.select_one('a[href*="?area="]')
        record["neighbourhood"] = txt(area)
        record["location_text"] = ", ".join(value for value in locations if value) or None
    record["address_text"] = record["address_text"] or attrs.get("adresa") or attrs.get("strada")
    if soup.select_one("#showMap"):
        for key, name in (("latitude", "lat"), ("longitude", "lng"), ("location_radius", "locationRadius")):
            match = re.search(rf"\bvar {name}\s*=\s*(-?\d+(?:\.\d+)?)\s*;", source["body"])
            if match:
                record[key] = number(match[1])
    date_text = txt(soup, ".detail-info i")
    if date_text and date_text.startswith("Valabil din "):
        record["valid_from_local"] = date_text.removeprefix("Valabil din ")
    record["auto_reposted"] = bool(soup.select_one(".detail-info .reposted"))
    if record["auto_reposted"]:
        record["refreshed_at_local"] = record["valid_from_local"]
    desc = soup.select_one(".article-detail .article-description")
    if desc:
        match = re.search(r"ID anun[țţt]\s*:\s*(\d+)", txt(desc), re.I)
        if match:
            record["ad_number"] = match[1]
            # Its epoch interpretation is evidence of an estimate, not a published creation field.
            epoch = int(match[1])
            if 946684800 <= epoch <= datetime.fromisoformat(source["retrieved_utc"]).timestamp() + 86400:
                record["created_at_estimate"] = stamp(epoch)
        if not record["description"]:
            record["description"] = txt(desc)
    for selector, key in ((".partner-site-link a[href]", "partner_url"),
                          ('a[href^="/public-user-profile-"]', "seller_profile_url")):
        link = soup.select_one(selector)
        if link:
            record[key] = absolute(link["href"])
    price = soup.select_one(".detail-title .product-price")
    if record["price"] is None and price:
        price_parts = price.find_all("span", recursive=False)
        record["price"], record["currency"] = money(" ".join(txt(part) for part in price_parts[:2]))
    record["price_per_m2"], record["price_per_m2_currency"] = money(txt(price, ".pricePerSquare")) if price else (None, None)
    record["price_period_text"] = txt(soup, ".detail-price-type") or None
    if not record["photo_urls"]:
        record["photo_urls"] = list(dict.fromkeys(re.findall(r"imageList\.push\(\{\s*src:\s*'([^']+)'", source["body"])))
    record["photo_count"] = len(record["photo_urls"])
    # Only consume already-rendered content. The current widget calls IncrementViewHit.
    views = txt(soup, ".article-views-count")
    if views and record["views"] is None:
        record["views"] = number(views)
    previous = txt(soup, ".detail-title .old-price, .detail-title .previous-price")
    if previous and record["previous_price"] is None:
        record["previous_price"], _ = money(previous)
    build = re.search(r"/bundles/detailadjs\?[^\"'\s]+(?:&amp;|&)av=([\d.]+)", source["body"])
    if not build:
        warn(warnings, "detail.site_build")
    return record, build[1] if build else None
