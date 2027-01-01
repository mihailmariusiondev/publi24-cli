"""Own-account commands: session, ads, stats, inbox, ad edits and photos.

The session is the user's own Chrome cookies, copied from the profile files on disk (`auth-import`) and kept
up to date by cli-session: requests use that Chrome's headers; a GET the site answers
logged-out or with a challenge re-reads the profile's cookies once and is repeated once (never a write). The CLI
never starts or talks to a browser. Requests go through the same lock, clock file, robots check and cooldown as
the public reads. Every write is a preview unless `--confirm`; a preview only reads.
"""
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import quote_plus, urlencode, urlsplit

from bs4 import BeautifulSoup
from cli_session import Blocked, LoggedOut, Pacer, Reply, Session, chrome_cookies, chrome_major, jar_from_entries, read_jar, renew_from_chrome, save_jar, user_agent
from cli_session.pacing import Count

from . import editform, listings
from .http import ORIGIN, Failure, config, is_challenge, met, stamp, xdg

GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ROUTES = {  # method -> allowed own-account paths
    "GET": (r"/(?:pagini-personale|anunturi-inactive|anunturi-in-asteptare|anunturi-respinse|mesaje)",
            r"/editeaza-anuntul-" + GUID + r"\.html", r"/PlaceAd/PlaceAdFormDetails/\d+", r"/PlaceAd/LoadPictures/" + GUID,
            r"/mapi/Statistics/PrivateStatisticsForArticle", r"/MyArticles/ActivateArticles", r"/mapi/account/(?:Profile|PhoneList|Notification)",
            r"/mapi/(?:notification/List|SearchAgents|FollowUsers/FollowedUsers|Credit/(?:CreditAmount|Transactions)|Counters/JobNotificationCounts)",
            r"/mapi/AutomaticReposts/GetActiveAutomaticRepostsCount", r"/mapi/LoyaltyPoints/(?:UserLoyaltyPointsInfo|UserMissions)",
            r"/mapi/Payment/(?:BillingAddresses|MyPaymentCards)", r"/mapi/Delivery/ArticlesForCurier",
            r"/(?:MyArticles/GetMyArticlesCount|Inbox/GetTotalMessagesCount|Notifications/GetUnreadCount)"),
    "POST": (r"/MyArticles/(?:InactivateArticles|RemoveArticles|ToggleAutoRenew/" + GUID + r")",
             r"/editeaza-anuntul-" + GUID + r"\.html", r"/Inbox/SendInbox", r"/PlaceAd/ReorderPictures",
             r"/mapi/MyArticles/UploadPictureMultipart"),
    "DELETE": (r"/mapi/MyArticles/DeletePicture/\d+",),
}
LISTS = {"active": "pagini-personale", "inactive": "anunturi-inactive", "waiting": "anunturi-in-asteptare",
         "rejected": "anunturi-respinse"}
API = {"x-tenant-name": "publi24", "x-source-name": "desktop", "x-api-version": "1.0", "X-Requested-With": "XMLHttpRequest"}
AJAX = {"X-Requested-With": "XMLHttpRequest", "Origin": ORIGIN}
API2 = {**API, "x-api-version": "2.0", "x-version": "1.0"}  # the payment and delivery pages ask for version 2
RELOGIN = "Open publi24.ro once in the logged-in Chrome so its cookies refresh, then run publi24 auth-import."
IMAGES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def route(method, url):
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc) != ("https", "www.publi24.ro") or parts.fragment or not any(
            re.fullmatch(p, parts.path) for p in ROUTES.get(method, ())):
        raise Failure(2, "URL is outside the supported own-account routes")


# ---- session ----------------------------------------------------------------------------------------------

DOMAIN = "publi24.ro"
SESSION = {".ASPXAUTH", "cf_clearance"}  # the cookies a renewal compares and replaces: the login and the site's session cookie
LOGIN_REDIRECT = re.compile(r"login|/Account/", re.I)


def login_failure(message, next_step):
    exc = Failure(3, message, "auth_required")
    exc.next_step = next_step
    return exc


def files():
    data = xdg("XDG_DATA_HOME", ".local/share")
    return data / "cookies.json", data / "ads.json"


def profile():
    return Path(config()[1].get("PUBLI24_CHROME_PROFILE") or "~/.config/google-chrome").expanduser()


def headers_for(extra=None):
    """Chrome's own request headers: the user agent and Client Hints agree with the profile's Chrome version."""
    agent = config()[1].get("PUBLI24_USER_AGENT") or user_agent(profile())
    found = re.search(r"Chrome/(\d+)", agent)
    major = found[1] if found else chrome_major(profile())
    base = {"User-Agent": agent, "Accept-Language": "ro-RO,ro;q=0.9", "Sec-CH-UA-Platform": '"Linux"', "Sec-CH-UA-Mobile": "?0",
            "Sec-CH-UA": f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not-A.Brand";v="24"'}
    if "X-Requested-With" in (extra or {}):  # a fetch() from the page, not a navigation
        base |= {"Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": None, "Upgrade-Insecure-Requests": None}
    return base | (extra or {})


def classify(reply):
    """cli-session verdicts. A challenge or 403 is «logged_out»: the user's Chrome may hold newer cookies."""
    if is_challenge(reply.headers, reply.body) or reply.status in (401, 403) or (
            reply.status in (301, 302, 303, 307) and LOGIN_REDIRECT.search(reply.headers.get("location", ""))):
        return "logged_out"
    return "rate_limited" if reply.status == 429 else "ok"


def ad_ids(html):
    return {box["data-desktop-id"] for box in BeautifulSoup(html, "html.parser").select("input[data-desktop-id]")}


def known_ads():
    try:
        return set(json.loads(files()[1].read_text()))
    except FileNotFoundError:
        return set()  # any other failure is said: with no known ad, another account's Chrome login would pass


def session(client):
    """A cli-session Session on the clock file the public reads use. Its renewal replaces the saved cookies with the user's Chrome only
    when that Chrome's own-ads page lists an ad this CLI has seen on the saved account: no cookie carries an account id, the ad ids are
    what the pages give."""
    jar = files()[0]
    delay = max(client.min_interval, client.policy.delay if client.policy else 0)

    def same_account(_saved, fresh):
        Count("publi24").take(over_cap=True)  # a check inside the pacer's turn, which cannot wait there
        try:
            status, headers, body = site.send(jar_from_entries(fresh), "GET", ORIGIN + "/pagini-personale", headers_for())
        except OSError:
            return False
        known = known_ads()
        site.refused = status != 200 or classify(Reply(status, headers, body)) != "ok" or bool(known and not known & ad_ids(body.decode("utf-8-sig", errors="replace")))
        return not site.refused

    site = Session(Pacer(client.clock, (max(1, delay), max(2, delay)), count=Count("publi24")), jar, profile(), classify=classify,
                   renew=lambda: renew_from_chrome(jar, profile(), DOMAIN, names=SESSION, same_account=same_account))
    site.refused, send = False, site.send

    def counted(*args):
        client.requests += 1
        return send(*args)

    site.send = counted
    return site


def import_session(client):
    """Bootstrap or deliberate account switch: copy the publi24.ro cookies of a logged-in Chrome profile from its files on disk."""
    fresh = chrome_cookies(profile(), DOMAIN)
    if not any(e["name"] == ".ASPXAUTH" for e in fresh):
        raise login_failure("That Chrome profile holds no Publi24 login (or its cookie store is unreadable).",
                            "Log in to publi24.ro in that Chrome and check PUBLI24_CHROME_PROFILE, then run publi24 auth-import.")
    cookies, ads = files()
    save_jar(cookies, fresh)
    ads.unlink(missing_ok=True)  # the saved account is whoever Chrome holds now
    return status()


def status():
    cookies = files()[0]
    entries = read_jar(cookies)
    if not entries:
        return {"logged_in": False, "cookie_names": [], "file": str(cookies)}
    now = time.time()
    login = next((e for e in entries if e["name"] == ".ASPXAUTH"), None)
    clearance = next((e for e in entries if e["name"] == "cf_clearance"), None)
    return {"logged_in": bool(login and (login["expires"] <= 0 or login["expires"] > now)),
            "login_expires_utc": stamp(login["expires"]) if login and login["expires"] > 0 else None,
            "clearance_expires_utc": stamp(clearance["expires"]) if clearance and clearance["expires"] > 0 else None,
            "cookie_names": sorted(e["name"] for e in entries), "file": str(cookies),
            "user_agent": headers_for()["User-Agent"]}


def stopped(site, stop, method, url):
    """The Failure for a cli-session stop. A challenge Chrome could not renew starts the cooldown here (6 h unless the site says otherwise)."""
    reply = stop.reply
    if isinstance(stop, Blocked):
        return Failure(5, f"{stop.verdict}. Site cooldown until " + stamp(site.pacer.state()["until"]))
    if reply is not None and (is_challenge(reply.headers, reply.body) or reply.status == 403):
        reason = met("challenge" if is_challenge(reply.headers, reply.body) else "HTTP 403", method, url)
        site.pacer.halt(reason, reply.headers.get("retry-after") or 21600)
        return Failure(5, f"{reason}. Site cooldown until " + stamp(site.pacer.state()["until"]))
    if site.refused:
        return login_failure("The user's Chrome is signed in to another Publi24 account than the saved session.",
                             "Log the saved account in again in that Chrome, or run publi24 auth-import to switch accounts.")
    return login_failure("Publi24 ended the session.", RELOGIN)


def call(client, method, url, data=None, headers=None, write=None):
    """One own-account request. Returns (status, lower-cased headers, text). A login redirect that Chrome's cookies do not fix ends in exit 3."""
    route(method, url)
    if not read_jar(files()[0]):
        raise login_failure("No saved Publi24 session.", "Run publi24 auth-import.")
    reply = client.account(url, lambda: send_saved(client, method, url, data, headers, write))
    return reply.status, reply.headers, reply.body.decode("utf-8-sig", errors="replace")


def send_saved(client, method, url, data=None, headers=None, write=None):
    """One request with the saved session, inside the caller's gate. Public reads use it too once a session is saved.
    `write` is (what, where to read it back) of a write, a GET one (activation) included: never repeated, and kept in client.wrote once it leaves."""
    site = session(client)
    if write:
        send = site.send

        def leaving(*args):
            client.wrote = write
            return send(*args)
        site.send = leaving
    try:
        reply = site.request(method, url, headers_for(headers), data, idempotent=False if write else None)
    except (Blocked, LoggedOut) as stop:
        failure = stopped(site, stop, method, url)
        failure.write_happened = stop.write_happened  # "unknown" for a write answered 403, 429 or with a challenge; a running cooldown sent nothing
        raise failure from None
    except OSError as exc:
        raise Failure(4, "Publi24 connection failed", retryable=True) from exc
    if reply.status >= 500:
        site.pacer.halt(f"HTTP {reply.status}", reply.headers.get("retry-after") or 60)
        raise Failure(4, f"HTTP {reply.status}. Site backoff until " + stamp(site.pacer.state()["until"]), retryable=True)
    return reply


def page(client, path):
    code, _, body = call(client, "GET", ORIGIN + path)
    if code == 404:
        return None
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response (HTTP {code})")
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

        def text(selector, item=item):
            found = item.select_one(selector)
            return " ".join(found.get_text().split()) if found else None
        labels = [" ".join(e.get_text().split()) for e in item.select(".article-status .article-lbl")]
        price = re.fullmatch(r"([\d\s.,]+)\s*([A-Za-z]{3})", (text(".article-price") or "").replace("\xa0", " "))
        days = next((int(m[1]) for m in (re.fullmatch(r"Activ: (\d+) zi(?:le)?", x) for x in labels) if m), None)
        stats = item.select_one("p.viewcount span")
        phone = next((p.find_all("span")[-1] for p in item.select(".article-meta p") if "tel" in p.get_text()), None)
        messages = item.select_one('a[href^="/mesaje?articleId="]')
        messages = messages and messages.find_parent("p").find_all("span")[-1].get_text().strip()
        rows.append({
            "id": box["data-desktop-id"], "public_id": re.search(r"/([a-z0-9]{32})\.html", url)[1], "url": url,
            "number": text(".article-id span"), "title": " ".join(link.get_text().split()),
            "price_text": text(".article-price"),
            "price": listings.shown(price[1]) if price else None,
            "currency": price[2].upper() if price else None, "labels": labels, "days_left": days,
            "views": int(stats.get_text()) if stats and stats.get_text().strip().isdigit() else None,
            "phone_views": int(phone.get_text()) if phone and phone.get_text().strip().isdigit() else None,
            "messages": int(messages) if messages and messages.isdigit() else None,
            "autorenew": text('[class^="autorenew-state-"]'), "editable": item.select_one("a.btn-article-edit") is not None})
        for field in ("views", "phone_views", "messages", "days_left"):
            if rows[-1][field] is None and (field != "days_left" or "inactive" not in rows[-1]["labels"]):
                warnings.append(f"my-ads: {field} missing for {rows[-1]['number']}")
    return rows


def next_page(soup):
    """shortcut: own-account lists read the first page only, and their pager was never observed (assumed the search page's); follow it once an account shows one."""
    return bool(soup.select_one("ul.pagination li.arrow a[href]"))


def my_ads(client, which, warnings):
    html = page(client, "/" + LISTS[which])
    if html is None:
        raise Failure(4, "Publi24 returned no ads page")
    rows = ads_page(html, warnings)
    save_jar(files()[1], sorted(known_ads() | {row["id"] for row in rows}))  # the ad ids are what tells this account from another
    return {"list": which, "rows": rows, "truncated": next_page(BeautifulSoup(html, "html.parser"))}


def stats(client, ad, days):
    code, _, body = call(client, "GET", f"{ORIGIN}/mapi/Statistics/PrivateStatisticsForArticle?"
                         + urlencode({"adId": ad, "intervalDays": days}), headers=API)
    if code in (400, 404):
        return None
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response (HTTP {code})")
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
    return {"box": "sent" if sent else "inbox", "unread_only": unread, "rows": rows, "truncated": next_page(soup)}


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


def unconfirmed(what, why, look):
    exc = Failure(6, f"The {what} was sent but is not confirmed: {why}")
    exc.write_happened = "unknown"
    exc.next_step = f"Not confirmed: check {look} (after the cooldown, if one started) before repeating the {what}, which may have been applied."
    return exc


def write(client, what, method, url, body, headers, look):
    """The one place that changes the account. A failure after the request may have left says so, so nobody retries blindly."""
    try:
        return call(client, method, url, body, headers, (what, look))
    except Failure as exc:
        if client.wrote and exc.exit_code == 4 or exc.write_happened == "unknown":
            raise unconfirmed(what, exc, look) from exc
        raise
    finally:
        client.forget()  # the read-back must be live, never a page cached before the write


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
            "_send": ("photo upload", "POST", url, head.encode() + file.read_bytes() + tail.encode(), headers), "_ad": ad_id}


def remove_plan(client, ad_id, picture):
    if picture not in {p["id"] for p in photos(client, ad_id)}:
        return None
    headers = {**API, "Origin": ORIGIN}
    url = f"{ORIGIN}/mapi/MyArticles/DeletePicture/{picture}"
    return {"request": {"method": "DELETE", "url": url, "headers": headers, "body": None},
            "_send": ("photo removal", "DELETE", url, None, headers), "_ad": ad_id}


def order_plan(client, ad_id, order):
    have = [p["id"] for p in photos(client, ad_id)]
    if sorted(order) != sorted(have):
        raise Failure(2, "--order must list every current picture id once: " + ",".join(map(str, have)))
    secret = token(client)
    headers = {"Content-Type": "application/json", "__RequestVerificationToken": secret, **AJAX}
    body = json.dumps({"pictureIds": order}, separators=(",", ":"))
    url = ORIGIN + "/PlaceAd/ReorderPictures"
    return {"request": {"method": "POST", "url": url, "headers": {**headers, "__RequestVerificationToken": "<antiforgery token>"},
                        "body": body}, "_send": ("photo order", "POST", url, body.encode(), headers), "_ad": ad_id}


DEACTIVATE_REASONS = ("S-a realizat prin Publi24", "S-a realizat prin alt portal", "Alt motiv")  # the buttons of the site's own dialog
AD_ACTIONS = ("deactivate", "activate", "remove", "auto-renew")


def action_plan(client, ad_id, action, reason):
    """Status changes of an own ad, as the My Ads page sends them (captured from its script, 2026-12-15). Reads only: the ad must be on one of the lists."""
    if on_list(client, ad_id) is None:
        return None
    ids = json.dumps([ad_id])
    headers = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", **AJAX}
    if action == "activate":  # the page navigates to this GET
        url = f"{ORIGIN}/MyArticles/ActivateArticles?" + urlencode({"ArticleIds": ids})
        return {"request": {"method": "GET", "url": url, "headers": AJAX, "body": None}, "_send": ("activation", "GET", url, None, AJAX), "_ad": ad_id, "_action": action}
    secret = token(client)
    if action == "auto-renew":
        path, fields = f"/MyArticles/ToggleAutoRenew/{ad_id}", [("__RequestVerificationToken", secret)]
    else:
        path = "/MyArticles/" + ("InactivateArticles" if action == "deactivate" else "RemoveArticles")
        fields = [("__RequestVerificationToken", secret), ("ArticleIds", ids)] + ([("Reason", reason)] if action == "deactivate" else [])
    body, url = urlencode(fields), ORIGIN + path
    return {"request": {"method": "POST", "url": url, "headers": headers, "body": redact(body, secret)},
            "_send": (action, "POST", url, body.encode(), headers), "_ad": ad_id, "_action": action}


def on_list(client, ad_id):
    return next((which for which in LISTS if ad_id in {r["id"] for r in my_ads(client, which, [])["rows"]}), None)


def preview(plan):
    return {"mode": "preview", **{k: v for k, v in plan.items() if not k.startswith("_")},
            "next_step": "Add --confirm to send; nothing was sent."}


def send(client, plan):
    """Send a previewed plan for real (--confirm). The answer must be a success the site's own page would accept, and what is read back must show it."""
    what, method, url, body, headers = plan["_send"]
    look = ("`publi24 inbox --sent`" if what == "message" else "`publi24 my-ads --list active` (then inactive, waiting, rejected)" if "_action" in plan
            else f"`publi24 ad {plan['_ad']}`")
    code, reply, text = write(client, what, method, url, body, headers, look)
    if code == 408:
        raise unconfirmed(what, "HTTP 408", look)
    if code >= 400:
        raise rejected(what, code)
    if what == "edit":
        problems = validation_errors(text) if code == 200 else []
        if problems:
            raise rejected(what, code, "; ".join(problems)[:300])
        form = read_back(what, look, lambda: ad_form(client, plan["_ad"]))
        after = {k: v.replace("\r\n", "\n") for k, v in dict(form or []).items()}
        if any(after.get(k) != v["to"] for k, v in plan["changes"].items()):
            raise unconfirmed(what, "the edit form does not show the new values", look)
        return {"mode": "sent", "sent": [{"step": what, "status": code, "location": reply.get("location")}], "verified": True}
    if plan.get("_action"):
        found = read_back(what, look, lambda: on_list(client, plan["_ad"]))  # the lists are fetched live after the write
        if plan["_action"] == "auto-renew":
            if '"success":true' not in "".join(text.split()):  # a page or a redirect is no answer
                raise unconfirmed(what, f"HTTP {code}, answer {text.strip()[:40]!r}", look)
            return {"mode": "sent", "sent": [{"step": what, "status": code, "answer": text.strip()[:200]}], "list": found}
        if found not in {"deactivate": ("inactive",), "remove": (None,)}.get(plan["_action"], ("active", "waiting")):
            raise unconfirmed(what, f"the ad is on {f'the {found} list' if found else 'no list'}", look)
        return {"mode": "sent", "sent": [{"step": what, "status": code}], "list": found, "verified": True}
    answer = text.strip().strip('"')
    # the refusals the site's script knows; it undoes a photo change answered False
    if answer in ("vip", "phone confirmation", "offer too low") if what == "message" else answer.lower() == "false":
        raise rejected(what, code, f"answer {answer!r}")
    # the script takes "sent" for a message from an ad page and the new message's HTML in the inbox; a photo call answers JSON or True, never a page or nothing
    if not 200 <= code < 300 or (answer != "sent" and 'class="chat' not in answer if what == "message" else not answer or answer.startswith("<")):
        raise unconfirmed(what, f"HTTP {code}, answer {answer[:40]!r}", look)
    return {"mode": "sent", "sent": [{"step": what, "status": code}]}


def read_back(what, look, read):
    """The read after a write: its failure (a block too) says nothing about the write, which the site had already accepted."""
    try:
        return read()
    except Exception as exc:  # a page that no longer parses too
        raise unconfirmed(what, f"reading it back failed ({exc})", look) from exc


# ---- account pages: JSON reads behind the site's own pages (captured 2026-12-15, docs/COVERAGE.md) ------------------

ONE = {  # command -> (path, headers): one object
    "profile": ("/mapi/account/Profile", API), "phones": ("/mapi/account/PhoneList", API),
    "notification-settings": ("/mapi/account/Notification", API), "credits": ("/mapi/Credit/CreditAmount", API),
    "loyalty": ("/mapi/LoyaltyPoints/UserLoyaltyPointsInfo", API), "missions": ("/mapi/LoyaltyPoints/UserMissions", API),
    "billing-addresses": ("/mapi/Payment/BillingAddresses", API2), "cards": ("/mapi/Payment/MyPaymentCards", API),
    "courier-ads": ("/mapi/Delivery/ArticlesForCurier", API2),
}
PAGED = {  # command -> (path, page param, size param, fixed parameters)
    "notifications": ("/mapi/notification/List", "page", "pageSize", {"hideRead": "false"}),
    "saved-searches": ("/mapi/SearchAgents", "page", "pageSize", {"useSingleSelect": "false"}),
    "followed-users": ("/mapi/FollowUsers/FollowedUsers", "page", "size", {}),
    "transactions": ("/mapi/Credit/Transactions", "pag", "size", {"from": "2017-04-01", "productType": ""}),
}
COUNTERS = (("ads", "/MyArticles/GetMyArticlesCount"), ("messages", "/Inbox/GetTotalMessagesCount"),
            ("notifications", "/Notifications/GetUnreadCount"), ("auto_reposts", "/mapi/AutomaticReposts/GetActiveAutomaticRepostsCount"),
            ("jobs", "/mapi/Counters/JobNotificationCounts"))


def json_get(client, path, headers, what):
    code, _, body = call(client, "GET", ORIGIN + path, headers=headers)
    if code == 204:  # an empty list can come as «no content»
        return {}
    if code != 200:
        raise Failure(4, f"Unexpected Publi24 response for {what} (HTTP {code})")
    try:
        return json.loads(body)
    except ValueError:
        raise Failure(4, f"{what}: the answer is not JSON any more", "drift") from None


def read_one(client, name):
    path, headers = ONE[name]
    data = json_get(client, path, headers, name)
    return {"rows": data if isinstance(data, list) else [data] if data else []}


def read_paged(client, name, page_no, size):
    path, page_key, size_key, extra = PAGED[name]
    query = {**extra, page_key: page_no, size_key: size}
    if name == "transactions":
        query["to"] = time.strftime("%Y-%m-%d", time.gmtime())
    data = json_get(client, path + "?" + urlencode(query), API, name)
    if not isinstance(data, dict) or data and "items" not in data:  # {} is the 204 of an empty list
        raise Failure(4, f"{name}: the answer has no items", "drift")
    paging = data.get("paging") or data.get("pagingInfo") or {}
    total = paging.get("totalCount", paging.get("totalItems"))
    pages = paging.get("pageCount", paging.get("totalPages"))
    rows = data.get("items", [])
    return {"rows": rows, "page": page_no, "total": len(rows) if total is None else total, "next_cursor": page_no + 1 if pages and page_no < pages else None,
            "truncated": bool(pages and page_no < pages)}


def counters(client):
    return {"rows": [{key: json_get(client, path, {**API, **AJAX}, f"the {key} counter") for key, path in COUNTERS}]}
