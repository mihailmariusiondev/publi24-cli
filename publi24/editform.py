"""The ad edit form as the site's own page serializes it.

The edit page is server HTML plus a category partial (`PlaceAd/PlaceAdFormDetails/<category>`), and its inline
script fills the controls with `$('#id').val(...)`. A browser submits the result; this reads the same two
documents, replays those assignments and serializes the controls in the order the browser does.
"""
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

ASSIGN = re.compile(r"\$\('#([A-Za-z0-9_]+)'\)\.val\((?:'((?:[^'\\]|\\.)*)'|(-?[0-9.]+))\)")
# Order the browser's DOM gives the controls: the page script moves the contact block after the price block.
ORDER = ("__RequestVerificationToken", "Id", "UserId", "EditMode", "AiDescriptionCount", "AiGeneratedDescriptionStatus",
         "fromInactive", "Title", "CategoryId", "Description", "Latitude", "Longitude", "LocationRadiusInMeters",
         "County", "City", "ZipCode", "Area", "Street", "locationMode", "Properties[", "PriceVar", "Price", "Currency",
         "PriceType", "ContactName", "Commercial", "Email", "Phone", "PhoneHidden", "Cluster", "WhatsappEnabled", "AutoRenew")
REQUIRED = ("__RequestVerificationToken", "Id", "Title", "CategoryId", "Description", "PriceVar", "Price")


def number(value):
    """`48000.00` and `47999` both become what a number input holds: 48000 and 47999; 12.5 stays 12.5."""
    parsed = float(value)
    return str(int(parsed)) if parsed.is_integer() else str(parsed)


def category(page):
    """The category id the page loads its detail partial for, or None."""
    found = BeautifulSoup(page, "html.parser").find("input", id="CategoryId")
    return found.get("value") if found else None


def controls(page, partial):
    """[(name, value)] a browser would submit for the unchanged form; None when the page has no edit form."""
    form = BeautifulSoup(page, "html.parser").find("form", id="save-article-form")
    if form is None:
        return None
    box = form.find(id="ProductsDetails")
    if box is not None:
        for element in list(BeautifulSoup(partial, "html.parser").contents):
            box.append(element.extract())
    values = {}
    for m in ASSIGN.finditer(page):
        values[m[1]] = re.sub(r"\\(.)", r"\1", m[2]) if m[2] is not None else m[3]
    seen, pairs = set(), []
    for element in form.find_all(["input", "select", "textarea"]):
        name, ident = element.get("name"), element.get("id")
        first = ident not in seen  # jQuery's $('#id') reaches only the first element with that id
        seen.add(ident)
        if not name or element.has_attr("disabled"):
            continue
        value = values.get(ident) if first and ident else None
        if element.name == "textarea":
            pairs.append((name, value if value is not None else (element.string or "").replace("\r\n", "\n").removeprefix("\n")))  # HTML drops one line break after the tag
        elif element.name == "select":
            options = element.find_all("option")
            chosen = ([o for o in options if o.get("value", o.get_text()) == value] if value is not None
                      else [o for o in options if o.has_attr("selected")]) or options[:1]
            if chosen:
                pairs.append((name, chosen[0].get("value", chosen[0].get_text())))
        else:
            kind = (element.get("type") or "text").lower()
            if kind == "radio" and name == "locationMode":  # the page ticks "approximate" when a radius is set
                wanted = "approximate" if values.get("LocationRadiusInMeters") else None
                if (element.get("value") == wanted) if wanted else element.has_attr("checked"):
                    pairs.append((name, element.get("value")))
            elif kind in ("checkbox", "radio"):
                if element.has_attr("checked"):
                    pairs.append((name, element.get("value", "on")))
            elif kind not in ("submit", "button", "file", "image", "reset"):
                pairs.append((name, value if value is not None else element.get("value", "")))
    for index, (name, value) in enumerate(pairs):  # the visible number input (id Price, name PriceVar) feeds the hidden Price
        if name == "PriceVar":
            pairs[index] = (name, number(values["Price"]) if "Price" in values else value)
        if name == "Price" and "Price" in values:
            pairs[index] = (name, number(values["Price"]))
    return ordered(pairs)


def ordered(pairs):
    rank, keyed = 0, []
    for position, (name, value) in enumerate(pairs):
        for index, wanted in enumerate(ORDER):
            if name == wanted or (wanted.endswith("[") and name.startswith(wanted)):
                rank = index
                break
        keyed.append((rank, position, name, value))
    return [(name, value) for _, _, name, value in sorted(keyed)]


def change(pairs, price=None, description=None):
    """The pairs with a new price and/or description; text areas travel with CRLF line ends, as in a browser."""
    out = []
    for name, value in pairs:
        if price is not None and name in ("PriceVar", "Price"):
            value = number(price)
        if description is not None and name == "Description":
            value = description
        out.append((name, re.sub(r"\r?\n", "\r\n", value) if name == "Description" else value))
    return out


def missing(pairs):
    names = {name for name, _ in pairs}
    return [name for name in REQUIRED if name not in names]


def encode(pairs):
    return urlencode(pairs)
