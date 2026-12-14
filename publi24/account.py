"""Own-account commands: session, ads, stats, inbox, ad edits and photos.

The session is the owner's own Chrome cookies, copied once from the profile files on disk (`auth-import`) and
then kept up to date from the site's Set-Cookie answers. The CLI never starts or talks to a browser. Requests
go through the same clock, robots check and cooldown as the public reads. Every write is a preview unless
`--confirm`; a preview only reads.
"""
from http.cookiejar import MozillaCookieJar
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
from urllib.parse import quote_plus, urlencode, urlsplit

from bs4 import BeautifulSoup

from . import editform
from .http import ORIGIN, Failure, stamp, xdg

GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ROUTES = {  # method -> allowed own-account paths
    "GET": (r"/(?:pagini-personale|anunturi-inactive|anunturi-in-asteptare|anunturi-respinse|mesaje)",
            r"/editeaza-anuntul-" + GUID + r"\.html", r"/PlaceAd/PlaceAdFormDetails/\d+", r"/PlaceAd/LoadPictures/" + GUID,
            r"/mapi/Statistics/PrivateStatisticsForArticle"),
    "POST": (r"/editeaza-anuntul-" + GUID + r"\.html", r"/Inbox/SendInbox", r"/PlaceAd/ReorderPictures",
             r"/mapi/MyArticles/UploadPictureMultipart"),
    "DELETE": (r"/mapi/MyArticles/DeletePicture/\d+",),
}
LISTS = {"active": "pagini-personale", "inactive": "anunturi-inactive", "waiting": "anunturi-in-asteptare",
         "rejected": "anunturi-respinse"}
API = {"x-tenant-name": "publi24", "x-source-name": "desktop", "x-api-version": "1.0", "X-Requested-With": "XMLHttpRequest"}
AJAX = {"X-Requested-With": "XMLHttpRequest", "Origin": ORIGIN}
RELOGIN = "Open publi24.ro once in the logged-in Chrome so its cookies refresh, then run publi24 auth-import."
IMAGES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def route(method, url):
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc) != ("https", "www.publi24.ro") or parts.fragment or not any(
            re.fullmatch(p, parts.path) for p in ROUTES.get(method, ())):
        raise Failure(2, "URL is outside the supported own-account routes")


# ---- session ----------------------------------------------------------------------------------------------

def login_failure(message, next_step):
    exc = Failure(3, message, "auth_required")
    exc.next_step = next_step
    return exc


def files():
    data = xdg("XDG_DATA_HOME", ".local/share")
    return data / "cookies.txt", data / "agent.txt"


def save(jar, path):
    """Atomic and 0600: the file holds the login."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    os.close(fd)
    try:
        jar.save(temporary, ignore_discard=True, ignore_expires=True)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def user_agent(profile, settings):
    """Cloudflare ties its clearance cookie to the browser's UA, so the CLI sends Chrome's (reduced) UA string."""
    if settings.get("PUBLI24_USER_AGENT"):
        return settings["PUBLI24_USER_AGENT"]
    try:
        major = (Path(profile) / "Last Version").read_text().split(".")[0]
    except OSError:
        raise Failure(1, "Chrome version unreadable. Set PUBLI24_USER_AGENT to that Chrome's user agent.") from None
    return f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def import_session(client, settings):
    """One-time bootstrap: copy the publi24.ro cookies of a logged-in Chrome profile from its files on disk."""
    profile = Path(settings.get("PUBLI24_CHROME_PROFILE") or "~/.config/google-chrome").expanduser()
    from yt_dlp.cookies import extract_cookies_from_browser  # reads and decrypts Chrome's cookie database file
    try:
        source = extract_cookies_from_browser("chrome", str(profile / "Default"))  # not the user-data dir: yt-dlp would take the newest Cookies of any profile
    except Exception as exc:  # yt-dlp raises plain errors for a missing or unreadable profile
        raise Failure(1, f"Chrome cookies unreadable ({type(exc).__name__}). Check PUBLI24_CHROME_PROFILE.") from None
    cookies, agent = files()
    jar = MozillaCookieJar()
    for cookie in source:
        if cookie.domain.lstrip(".").endswith("publi24.ro"):
            if cookie.expires and cookie.expires > 1e14:  # yt-dlp hands over Chrome's raw microseconds since 1601
                cookie.expires = cookie.expires // 1_000_000 - 11644473600
            jar.set_cookie(cookie)
    if not any(c.name == ".ASPXAUTH" for c in jar):
        raise login_failure("That Chrome profile holds no Publi24 login.", "Log in to publi24.ro in that Chrome, then run publi24 auth-import.")
    save(jar, cookies)
    agent.write_text(user_agent(profile, settings))
    return status(client)


def status(client):
    cookies, agent = files()
    if not cookies.exists():
        return {"logged_in": False, "cookie_names": [], "file": str(cookies)}
    jar = MozillaCookieJar(str(cookies))
    jar.load(ignore_discard=True, ignore_expires=True)
    now = time.time()
    login = next((c for c in jar if c.name == ".ASPXAUTH"), None)
    clearance = next((c for c in jar if c.name == "cf_clearance"), None)
    return {"logged_in": bool(login and (not login.expires or login.expires > now)),
            "login_expires_utc": stamp(login.expires) if login and login.expires else None,
            "clearance_expires_utc": stamp(clearance.expires) if clearance and clearance.expires else None,
            "cookie_names": sorted(c.name for c in jar), "file": str(cookies),
            "user_agent": agent.read_text() if agent.exists() else None}


def session():
    cookies, agent = files()
    if not cookies.exists() or not agent.exists():
        raise login_failure("No saved Publi24 session.", "Run publi24 auth-import.")
    jar = MozillaCookieJar(str(cookies))
    jar.load(ignore_discard=True, ignore_expires=True)
    return jar, agent.read_text(), cookies


def call(client, method, url, data=None, headers=None):
    """One own-account request. Returns (status, headers, text). A redirect to the login page ends in exit 3."""
    route(method, url)
    jar, agent, path = session()
    status_code, reply, raw = client.account(method, url, data, {"User-Agent": agent, "Accept-Language": "ro-RO,ro;q=0.9",
                                                               **(headers or {})}, jar)
    save(jar, path)  # keeps a renewed login cookie
    if status_code in (301, 302, 303, 307) and re.search(r"login|/Account/", reply.get("Location", ""), re.I):
        raise login_failure("Publi24 ended the session.", RELOGIN)
    return status_code, reply, raw.decode("utf-8-sig", errors="replace")


def page(client, path):
    code, _, body = call(client, "GET", ORIGIN + path)
    if code == 404:
        return None
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response (HTTP {code})", retryable=code >= 500)
    return body


# ---- reads ------------------------------------------------------------------------------------------------

def ads_page(html, warnings):
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for item in soup.select(".article-item-myads"):
        link = item.select_one("h3.article-title a")
        box = item.select_one("input[data-desktop-id]")
        if not (link and box and re.search(r"/([a-z0-9]{32})\.html", link.get("href", ""))):
            raise Failure(4, "my-ads: an ad card changed shape (id, title or link missing)", "drift")
        url = link["href"].split("?")[0]
        text = lambda selector: (lambda e: " ".join(e.get_text().split()) if e else None)(item.select_one(selector))
        labels = [" ".join(e.get_text().split()) for e in item.select(".article-status .article-lbl")]
        price = re.fullmatch(r"([\d\s.,]+)\s*([A-Za-z]{3})", (text(".article-price") or "").replace("\xa0", " "))
        days = next((int(m[1]) for m in (re.fullmatch(r"Activ: (\d+) zi(?:le)?", x) for x in labels) if m), None)
        stats = item.select_one("p.viewcount span")
        phone = next((p.find_all("span")[-1] for p in item.select(".article-meta p") if "tel" in p.get_text()), None)
        messages = item.select_one('a[href^="/mesaje?articleId="]')
        rows.append({
            "id": box["data-desktop-id"], "public_id": re.search(r"/([a-z0-9]{32})\.html", url)[1], "url": url,
            "number": text(".article-id span"), "title": " ".join(link.get_text().split()),
            "price_text": text(".article-price"),
            "price": int(re.sub(r"\D", "", price[1])) if price and re.sub(r"\D", "", price[1]) else None,
            "currency": price[2].upper() if price else None, "labels": labels, "days_left": days,
            "views": int(stats.get_text()) if stats and stats.get_text().strip().isdigit() else None,
            "phone_views": int(phone.get_text()) if phone and phone.get_text().strip().isdigit() else None,
            "messages": int(messages.find_parent("p").find_all("span")[-1].get_text()) if messages else None,
            "autorenew": text('[class^="autorenew-state-"]'), "editable": item.select_one("a.btn-article-edit") is not None})
        for field in ("views", "phone_views", "messages", "days_left"):
            if rows[-1][field] is None and (field != "days_left" or "inactive" not in rows[-1]["labels"]):
                warnings.append(f"my-ads: {field} missing for {rows[-1]['number']}")
    return rows


def my_ads(client, which, warnings):
    html = page(client, "/" + LISTS[which])
    if html is None:
        raise Failure(4, "Publi24 returned no ads page")
    return {"list": which, "rows": ads_page(html, warnings)}


def stats(client, ad, days):
    code, _, body = call(client, "GET", f"{ORIGIN}/mapi/Statistics/PrivateStatisticsForArticle?"
                         + urlencode({"adId": ad, "intervalDays": days}), headers=API)
    if code in (400, 404):
        return None
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response (HTTP {code})", retryable=code >= 500)
    try:
        data = json.loads(body)
        series = {key: {d["date"]: d["count"] for d in data[key + "Hits"]}
                  for key in ("view", "search", "favorites", "phone", "email", "whatsApp")}
        dates = sorted(series["view"])
        return {"id": ad, "title": data["articleTitle"], "url": data["articleUrl"], "days": days,
                "totals": {"views": data["viewHitCount"], "search_appearances": data["searchHitCount"],
                           "favorites": data["favoriteHitCount"], "phone_reveals": data["phoneHitCount"],
                           "messages": data["messageHitCount"], "whatsapp": data["whatsAppHitCount"]},
                "daily": [{"date": d, **{k: series[k].get(d, 0) for k in series}} for d in dates]}
    except (ValueError, KeyError, TypeError):
        raise Failure(4, "stats: the statistics answer changed shape", "drift") from None


def inbox(client, sent, unread, ad):
    query = {k: v for k, v in (("sentonly", "True" if sent else None), ("unreadonly", "True" if unread else None),
                               ("articleId", ad)) if v}
    html = page(client, "/mesaje" + ("?" + urlencode(query) if query else ""))
    if html is None:
        raise Failure(4, "Publi24 returned no inbox page")
    soup = BeautifulSoup(html, "html.parser")
    # shortcut: row cells are returned as text; the row layout was never observed with a conversation in it.
    rows = [{"id": (r.select_one("input[data-id]") or {}).get("data-id"), "link": (r.select_one("a[href]") or {}).get("href"),
             "classes": r.get("class", []), "cells": [" ".join(c.get_text().split()) for c in r.find_all("td")]}
            for r in soup.select("table.msglist tbody tr")]
    if not rows and not soup.select_one(".messages .empty"):
        raise Failure(4, "inbox: neither conversation rows nor the empty-inbox notice found", "drift")
    return {"box": "sent" if sent else "inbox", "unread_only": unread, "rows": rows}


def ad_form(client, ad):
    """The edit page's pairs, the photo list and the category partial: reads only. None for an unknown ad."""
    html = page(client, f"/editeaza-anuntul-{ad}.html")
    if html is None:
        return None
    cat = editform.category(html)
    partial = page(client, f"/PlaceAd/PlaceAdFormDetails/{cat}?articleWithDelivery=False&onlineAvailable=False") if cat else None
    pairs = editform.controls(html, partial or "")
    if pairs is None or editform.missing(pairs) or not partial:
        raise Failure(4, "edit: the edit page changed shape (form, category partial or required field missing)", "drift")
    return pairs


def photos(client, ad):
    code, _, body = call(client, "GET", f"{ORIGIN}/PlaceAd/LoadPictures/{ad}", headers=AJAX)
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response (HTTP {code})")
    try:
        return [{"id": p["Id"], "rank": p["Rank"], "url": p["Url"]} for p in json.loads(body)]
    except (ValueError, KeyError, TypeError):
        raise Failure(4, "photos: the picture list changed shape", "drift") from None


def ad(client, ad_id):
    pairs = ad_form(client, ad_id)
    if pairs is None:
        return None
    fields = {}
    for name, value in pairs:
        fields.setdefault(name, value)  # PriceType appears twice; the first select is the live one
    return {"id": ad_id, "title": fields["Title"], "description": fields["Description"], "price": fields["PriceVar"],
            "currency": fields.get("Currency"), "price_type": fields.get("PriceType"), "category_id": fields["CategoryId"],
            "photos": photos(client, ad_id)}


# ---- writes -----------------------------------------------------------------------------------------------

def token(client):
    """An antiforgery field value from the own-ads page (the form fields of this site share the cookie token)."""
    html = page(client, "/pagini-personale")
    found = BeautifulSoup(html or "", "html.parser").select_one('input[name="__RequestVerificationToken"]')
    if not found:
        raise Failure(4, "No antiforgery token on the own-ads page", "drift")
    return found["value"]


def redact(body, secret):
    return body.replace(quote_plus(secret), "<antiforgery token>")


def write(client, what, method, url, body, headers):
    """The one place that changes the account. A failure after the request may have left says so, so nobody retries blindly."""
    try:
        return call(client, method, url, body, headers)
    except Failure as exc:
        if exc.exit_code == 4:
            exc.write_happened, exc.retryable = True, False
            exc.next_step = f"The {what} may have been applied: read it back before sending again."
        raise


def rejected(what, code, detail=""):
    return Failure(4, f"Publi24 refused the {what} (HTTP {code}) {detail}".strip(), "rejected")


def edit_plan(client, ad_id, price, description):
    pairs = ad_form(client, ad_id)
    if pairs is None:
        return None
    new = editform.change(pairs, price, description)
    fields, old = dict(new), dict(pairs)
    body = editform.encode(new)
    lf = lambda value: value.replace("\r\n", "\n")
    changes = {k: {"from": lf(old[k]), "to": lf(fields[k])} for k in ("PriceVar", "Description") if lf(old[k]) != lf(fields[k])}
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": ORIGIN,
               "Referer": f"{ORIGIN}/editeaza-anuntul-{ad_id}.html"}
    url = f"{ORIGIN}/editeaza-anuntul-{ad_id}.html"
    return {"changes": changes, "request": {"method": "POST", "url": url, "headers": headers,
                                            "body": redact(body, fields["__RequestVerificationToken"])},
            "_send": ("edit", "POST", url, body.encode(), headers), "_ad": ad_id}


def validation_errors(html):
    soup = BeautifulSoup(html, "html.parser")
    return [" ".join(e.get_text().split()) for e in soup.select(".field-validation-error, .validation-summary-errors")
            if e.get_text().strip()]


def reply_plan(client, inbox_id, ad_public_id, title, text):
    secret = token(client)
    fields = [("MessageText", json.dumps({"messageType": "text", "messageContent": text, "attachments": []},
                                         separators=(",", ":"), ensure_ascii=False)),
              ("ObjectTitle", json.dumps(title, ensure_ascii=False)), ("ObjectId", ad_public_id),
              ("InboxId", inbox_id), ("__RequestVerificationToken", secret)]
    headers = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", **AJAX}
    body = urlencode(fields)
    url = ORIGIN + "/Inbox/SendInbox"
    return {"request": {"method": "POST", "url": url, "headers": headers, "body": redact(body, secret)},
            "_send": ("message", "POST", url, body.encode(), headers)}


def upload_plan(client, ad_id, path):
    file = Path(path)
    kind = IMAGES.get(file.suffix.lower())
    if not kind or not file.is_file():
        raise Failure(2, "photo-add takes an existing .jpg, .jpeg, .png or .webp file")
    rank = len(photos(client, ad_id)) + 1
    boundary = "----publi24cli" + secrets.token_hex(8)
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="picture"; filename="{file.name}"\r\n'
            f"Content-Type: {kind}\r\n\r\n")
    tail = f"\r\n--{boundary}--\r\n"
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary, **API, "Origin": ORIGIN}
    url = f"{ORIGIN}/mapi/MyArticles/UploadPictureMultipart?articleId={ad_id}&rank={rank}"
    return {"request": {"method": "POST", "url": url, "headers": headers,
                        "body": head + f"<{file.stat().st_size} bytes of {file.name}>" + tail},
            "_send": ("photo upload", "POST", url, head.encode() + file.read_bytes() + tail.encode(), headers)}


def remove_plan(client, ad_id, picture):
    if picture not in {p["id"] for p in photos(client, ad_id)}:
        return None
    headers = {**API, "Origin": ORIGIN}
    url = f"{ORIGIN}/mapi/MyArticles/DeletePicture/{picture}"
    return {"request": {"method": "DELETE", "url": url, "headers": headers, "body": None},
            "_send": ("photo removal", "DELETE", url, None, headers)}


def order_plan(client, ad_id, order):
    have = [p["id"] for p in photos(client, ad_id)]
    if sorted(order) != sorted(have):
        raise Failure(2, "--order must list every current picture id once: " + ",".join(map(str, have)))
    secret = token(client)
    headers = {"Content-Type": "application/json", "__RequestVerificationToken": secret, **AJAX}
    body = json.dumps({"pictureIds": order}, separators=(",", ":"))
    url = ORIGIN + "/PlaceAd/ReorderPictures"
    return {"request": {"method": "POST", "url": url, "headers": {**headers, "__RequestVerificationToken": "<antiforgery token>"},
                        "body": body}, "_send": ("photo order", "POST", url, body.encode(), headers)}


def preview(plan):
    return {"mode": "preview", **{k: v for k, v in plan.items() if not k.startswith("_")},
            "next_step": "Add --confirm to send; nothing was sent."}


def send(client, plan):
    """Send a previewed plan for real (--confirm). The answer must be a success the site's own page would accept."""
    what, method, url, body, headers = plan["_send"]
    code, reply, text = write(client, what, method, url, body, headers)
    if what == "edit":
        problems = validation_errors(text) if code == 200 else []
        if code not in (200, 302, 303) or problems:
            raise rejected(what, code, "; ".join(problems)[:300])
        after = {k: v.replace("\r\n", "\n") for k, v in dict(ad_form(client, plan["_ad"]) or []).items()}
        want = {k: v["to"] for k, v in plan["changes"].items()}
        return {"mode": "sent", "sent": [{"step": what, "status": code, "location": reply.get("Location")}],
                "verified": all(after.get(k) == v for k, v in want.items())}
    if what == "message" and text.strip().strip('"') != "sent":
        raise rejected(what, code, f"answer {text.strip()[:40]!r}")
    if not 200 <= code < 300:
        raise rejected(what, code)
    return {"mode": "sent", "sent": [{"step": what, "status": code}]}
