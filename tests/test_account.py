"""Own-account commands on synthetic pages and a fake transport; sockets stay disabled."""
from http.cookiejar import Cookie, CookieJar
import json
import os
import signal
import sys
import time
import types
from urllib.error import URLError
from urllib.parse import parse_qsl
from urllib.request import Request

import cli_session.jar
import cli_session.pacing
import cli_session.session
import pytest
from cli_session import read_jar, save_jar

from publi24 import account, cli, editform, http

GUID = "11111111-2222-4333-8444-555555555555"
PUBLIC = "a" * 32
AD_URL = f"https://www.publi24.ro/anunturi/imobiliare/de-vanzare/apartamente/anunt/flat/{PUBLIC}.html"
ORIGIN = "https://www.publi24.ro"
AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
TOKEN = "tok-123_abc"

ADS = f"""<div class="article-list"><div class="article-item article-item-myads"><div class="article-txt-wrap">
<div class="article-checkbox-container"><input type="checkbox" data-desktop-id="{GUID}"></div>
<h3 class="article-title"><a href="{AD_URL}?myarticle=true"> Flat, 2 rooms </a></h3>
<p class="article-price">48 000 EUR</p><p class="article-id">ID: <span>1700000000</span></p>
<div class="article-status"><span class="article-lbl">Activ: 21 zile</span><span class="article-lbl">Postat: 1 ianuarie</span></div></div>
<div class="article-footer"><div class="article-meta">
<p><span class="article-meta-label">Afișări nr. tel:</span> <span>1</span></p>
<p class="viewcount"><a href="/statistica-anunt-{PUBLIC}.html">Vizualizări</a>: <span class="viewcount-{GUID}">12</span></p>
<p><a href="/mesaje?articleId={PUBLIC}">Mesaje</a>: <span>2</span></p>
<p><span class="autorenew-state-{GUID}">Autoprelungire inactivă</span></p></div>
<a href="/editeaza-anuntul-{GUID}.html" class="btn-article btn-article-edit">Editează</a></div></div></div>"""
EMPTY_ADS = '<div class="empty"><p class="empty-ads-list-text">Momentan nu ai niciun anunț inactiv.</p></div>'
CHALLENGE = (403, {"cf-mitigated": "challenge"}, "<title>Just a moment...</title>")
LOGGED_OUT = (302, {"Location": "/Account/LogOn?ReturnUrl=%2Fpagini-personale"}, "")
INBOX_EMPTY = '<div class="messages radius"><div class="empty"><p>Momentan nu aveti nici un mesaj!</p></div></div>'
INBOX_ROW = ('<div class="messages"><table class="msglist"><tbody><tr class="unread"><td><input type="checkbox" data-id="c9"></td>'
             '<td><a href="/mesaje/c9"> Buyer </a></td><td>Is it free?</td></tr></tbody></table></div>')
STATS = {"articleTitle": "Flat", "articleUrl": AD_URL, "searchHitCount": 120, "viewHitCount": 7, "favoriteHitCount": 1,
         "phoneHitCount": 2, "messageHitCount": 0, "whatsAppHitCount": 0, "phoneSearchHitCount": 0, "whatsAppSearchHitCount": 0,
         **{k + "Hits": [{"date": "2026-12-01", "count": 3}, {"date": "2026-12-02", "count": 4}]
            for k in ("view", "search", "favorites", "phone", "email", "phoneSearch", "whatsApp", "whatsAppSearch")}}
PHOTOS = [{"Id": 11, "Url": "https://s3.example/a.webp", "Rank": 1}, {"Id": 12, "Url": "https://s3.example/b.webp", "Rank": 2}]

EDIT = f"""<html><script>
$(document).ready(function () {{ SetCategory(339, '', '', '', function () {{
$('#Price').val(48000.00); $('#Currency').val('EUR'); $('#PriceType').val('negociabil');
$('#Area').val('Central'); $('#Latitude').val('45.9'); $('#LocationRadiusInMeters').val('1000');
$('#Prop_roomno').val('2 camere'); $('#Prop_uses').val('A,B'); }}); }});
</script><form id="save-article-form" method="post">
<input name="__RequestVerificationToken" type="hidden" value="{TOKEN}" />
<input id="Id" name="Id" type="hidden" value="{GUID}" /><input id="EditMode" name="EditMode" type="hidden" value="True" />
<input type="text" id="Title" name="Title" value="Flat, 2 rooms" /><input id="CategoryId" name="CategoryId" type="hidden" value="339" />
<textarea id="Description" name="Description">
Line one
Line two &amp; more</textarea>
<input id="Latitude" name="Latitude" type="hidden" value="" /><input id="LocationRadiusInMeters" name="LocationRadiusInMeters" type="hidden" />
<input id="Area" name="Area" type="text" value="" />
<input type="radio" class="locationMode" name="locationMode" value="exact" checked /><input type="radio" name="locationMode" value="approximate" />
<input id="ContactName" name="ContactName" type="text" value="Seller" />
<div id="ProductsDetails"></div>
<input id="Price" name="PriceVar" type="number" /><input id="PriceSubmit" name="Price" type="hidden" />
<select id="Currency" name="Currency"><option value="RON">RON</option><option value="EUR">EUR</option></select>
<select id="PriceType" name="PriceType"><option value="">-</option><option value="negociabil">neg</option></select>
<select id="PriceType" name="PriceType"><option value="">-</option><option value="fix">fix</option></select>
<input type="checkbox" name="AutoRenew" value="true" /><input type="hidden" name="AutoRenew" value="false" />
<button type="submit" id="save-article-btn"></button></form></html>""".replace("\n", "\r\n")  # the live page ends its lines with CRLF
PARTIAL = ('<select id="Prop_roomno" name="Properties[roomno]"><option value="">-</option><option value="2 camere">2</option></select>'
           '<input id="Prop_uses" name="Properties[uses]" type="hidden" value="" /><input type="checkbox" value="A" />')
BASE_PAIRS = [("__RequestVerificationToken", TOKEN), ("Id", GUID), ("EditMode", "True"), ("Title", "Flat, 2 rooms"),
              ("CategoryId", "339"), ("Description", "Line one\nLine two & more"), ("Latitude", "45.9"),
              ("LocationRadiusInMeters", "1000"), ("Area", "Central"), ("locationMode", "approximate"),
              ("Properties[roomno]", "2 camere"), ("Properties[uses]", "A,B"), ("PriceVar", "48000"), ("Price", "48000"),
              ("Currency", "EUR"), ("PriceType", "negociabil"), ("PriceType", ""), ("ContactName", "Seller"),
              ("AutoRenew", "false")]


class Reply:
    def __init__(self, code, headers, body):
        self.code, self.headers = code, headers
        self.body = body if isinstance(body, bytes) else str(body).encode()

    def read(self, limit):
        return self.body[:limit]

    def close(self):
        pass


def entry(name, value, domain=".publi24.ro"):
    return {"name": name, "value": value, "domain": domain, "path": "/", "secure": True, "expires": int(time.time()) + 86400}


@pytest.fixture
def acct(tmp_path, monkeypatch, capsys):
    for name in ("CONFIG", "CACHE", "STATE", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    profile = tmp_path / "chrome"
    profile.mkdir()
    (profile / "Last Version").write_text("150.0.1.2\n")
    monkeypatch.setenv("PUBLI24_CHROME_PROFILE", str(profile))
    monkeypatch.setattr(http.time, "sleep", lambda seconds: None)
    chrome = []  # what the user's Chrome profile holds for publi24.ro
    monkeypatch.setattr(cli_session.jar, "chrome_cookies", lambda *a, **k: list(chrome))  # never the host's real profile
    save_jar(account.files()[0], [entry(".ASPXAUTH", "secret-login", "www.publi24.ro"), entry("cf_clearance", "old")])
    seen, routes = [], {("GET", "/robots.txt"): (200, {}, "User-agent: *\nDisallow: /Account/\n")}

    def answer(method, url, data, headers):
        seen.append({"method": method, "url": url, "data": data, "headers": {k.lower(): v for k, v in headers.items() if v is not None}})
        reply = routes[(method, url.split("publi24.ro", 1)[1].split("?")[0])]
        reply = reply(seen[-1]) if callable(reply) else reply
        if isinstance(reply, Exception):
            raise reply
        return reply

    class Opener:  # the public reads (robots.txt) still go over urllib
        def open(self, request, timeout):
            return Reply(*answer(request.get_method(), request.full_url, request.data, dict(request.header_items())))

    def send(jar, method, url, headers, body=None, **_):  # cli_session's socket layer
        request = Request(url)
        jar.add_cookie_header(request)
        code, reply_headers, text = answer(method, url, body, {**headers, **dict(request.header_items())})
        return code, {k.lower(): v for k, v in reply_headers.items()}, text if isinstance(text, bytes) else str(text).encode()

    monkeypatch.setattr(http, "build_opener", lambda *handlers: Opener())
    monkeypatch.setattr(cli_session.session, "send", send)

    def call(*args):
        code = cli.main([*args, "--json"])
        return code, json.loads(capsys.readouterr().out)

    call.seen, call.routes, call.chrome = seen, routes, chrome
    return call


def sent(acct, method=None):
    return [r for r in acct.seen if r["method"] != "GET"] if method is None else [r for r in acct.seen if r["method"] == method]


def edit_routes(acct, post=(302, {"Location": "/promo"}, "")):
    acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = (200, {}, EDIT)
    acct.routes[("GET", "/PlaceAd/PlaceAdFormDetails/339")] = (200, {}, PARTIAL)
    acct.routes[("GET", f"/PlaceAd/LoadPictures/{GUID}")] = (200, {}, json.dumps(PHOTOS))
    acct.routes[("POST", f"/editeaza-anuntul-{GUID}.html")] = post


def applied(acct, price="47999"):
    """The edit POST of a site that stores the new price."""
    def post(request):
        acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = (200, {}, EDIT.replace("48000", price))
        return 302, {"Location": "/promo"}, ""
    return post


def test_import_copies_only_publi24_cookies_and_the_chrome_version(tmp_path, monkeypatch, acct):
    profile = tmp_path / "chrome152"
    profile.mkdir()
    (profile / "Last Version").write_text("152.0.1234.5\n")
    account.files()[1].write_text('["old-ad"]')
    mine = lambda name, domain: Cookie(0, name, "v-" + name, None, False, domain, True, False, "/", True, True, None, True, None, None, {})
    jar = CookieJar()
    for name, domain in ((".ASPXAUTH", "www.publi24.ro"), ("cf_clearance", ".publi24.ro"), ("other", ".example.com")):
        jar.set_cookie(mine(name, domain))
    module = types.ModuleType("yt_dlp.cookies")
    module.extract_cookies_from_browser = lambda browser, path: jar if (browser, path) == ("chrome", str(profile / "Default")) else 1 / 0
    monkeypatch.setitem(sys.modules, "yt_dlp.cookies", module)
    monkeypatch.setenv("PUBLI24_CHROME_PROFILE", str(profile))
    code, out = acct("auth-import")
    assert code == 0 and out["data"]["logged_in"] is True and not account.files()[1].exists()  # another account may be behind it now
    assert out["data"]["cookie_names"] == [".ASPXAUTH", "cf_clearance"]
    assert out["data"]["user_agent"].endswith("Chrome/152.0.0.0 Safari/537.36")
    assert oct(os.stat(account.files()[0]).st_mode & 0o777) == "0o600"
    assert "v-.ASPXAUTH" not in json.dumps(out) and acct.seen == []


def test_import_converts_chrome_expiry_so_status_works(tmp_path, monkeypatch, acct):
    jar = CookieJar()
    jar.set_cookie(Cookie(0, ".ASPXAUTH", "v", None, False, "www.publi24.ro", True, False, "/", True, True,
                          13_450_000_000_000_000, False, None, None, {}))  # Chrome microseconds since 1601 (March 2027)
    module = types.ModuleType("yt_dlp.cookies")
    module.extract_cookies_from_browser = lambda browser, path: jar
    monkeypatch.setitem(sys.modules, "yt_dlp.cookies", module)
    monkeypatch.setenv("PUBLI24_USER_AGENT", AGENT)
    code, out = acct("auth-import")
    assert code == 0 and out["data"]["logged_in"] is True and out["data"]["login_expires_utc"].startswith("2027-03")
    code, out = acct("auth-status")
    assert code == 0 and out["data"]["login_expires_utc"].startswith("2027-03")


def test_import_without_a_login_fails_with_exit_3(tmp_path, monkeypatch, acct):
    module = types.ModuleType("yt_dlp.cookies")
    module.extract_cookies_from_browser = lambda browser, path: CookieJar()
    monkeypatch.setitem(sys.modules, "yt_dlp.cookies", module)
    code, out = acct("auth-import")
    assert (code, out["error"]["code"]) == (3, "auth_required")


def test_status_is_offline_and_hides_values(acct):
    code, out = acct("auth-status")
    assert code == 0 and out["data"]["cookie_names"] == [".ASPXAUTH", "cf_clearance"] and out["data"]["user_agent"] == AGENT
    assert "secret-login" not in json.dumps(out) and acct.seen == []
    code, out = acct("doctor")
    assert out["data"]["auth_source"] == "chrome-cookies"


def test_my_ads_reads_the_price_as_it_is_printed(acct):
    for printed, price in (("99,50 RON", 99.5), ("1.250,00 EUR", 1250), ("1.250.000 RON", 1250000), ("48 000 EUR", 48000)):
        acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS.replace("48 000 EUR", printed))
        assert acct("my-ads")[1]["data"]["rows"][0]["price"] == price


def test_my_ads_parses_a_card_and_sends_the_saved_user_agent(acct):
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS)
    code, out = acct("my-ads")
    row = out["data"]["rows"][0]
    assert code == 0 and row == {
        "id": GUID, "public_id": PUBLIC, "url": AD_URL, "number": "1700000000", "title": "Flat, 2 rooms",
        "price_text": "48 000 EUR", "price": 48000, "currency": "EUR", "labels": ["Activ: 21 zile", "Postat: 1 ianuarie"],
        "days_left": 21, "views": 12, "phone_views": 1, "messages": 2, "autorenew": "Autoprelungire inactivă", "editable": True}
    assert acct.seen[-1]["headers"]["user-agent"] == AGENT
    assert "warnings" not in out["data"]
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS.replace("<span>2</span>", "<span>99+</span>"))
    code, out = acct("my-ads")
    assert code == 0 and out["data"]["rows"][0]["messages"] is None and "messages missing" in out["data"]["warnings"][0]


def test_my_ads_empty_list_and_changed_card(acct):
    acct.routes[("GET", "/anunturi-inactive")] = (200, {}, EMPTY_ADS)
    code, out = acct("my-ads", "--list", "inactive")
    assert (code, out["outcome"], out["data"]["rows"]) == (0, "empty", [])
    acct.routes[("GET", "/pagini-personale")] = (200, {}, '<div class="article-item-myads"><p>x</p></div>')
    code, out = acct("my-ads")
    assert (code, out["error"]["code"]) == (4, "drift")


def test_stats_totals_and_daily_series(acct):
    acct.routes[("GET", "/mapi/Statistics/PrivateStatisticsForArticle")] = (200, {}, json.dumps(STATS))
    code, out = acct("stats", GUID, "--days", "2")
    row = out["data"]["rows"][0]
    assert code == 0 and row["totals"]["views"] == 7 and row["totals"]["search_appearances"] == 120
    assert row["daily"][1] == {"date": "2026-12-02", "view": 4, "search": 4, "favorites": 4, "phone": 4, "email": 4, "whatsApp": 4}
    sent_request = acct.seen[-1]
    assert sent_request["url"].endswith(f"adId={GUID}&intervalDays=2") and sent_request["headers"]["x-tenant-name"] == "publi24"
    acct.routes[("GET", "/mapi/Statistics/PrivateStatisticsForArticle")] = (200, {}, '{"x": 1}')
    assert acct("stats", GUID)[1]["error"]["code"] == "drift"


def test_inbox_empty_rows_and_unknown_page(acct):
    acct.routes[("GET", "/mesaje")] = (200, {}, INBOX_EMPTY)
    assert acct("inbox")[1]["outcome"] == "empty"
    acct.routes[("GET", "/mesaje")] = lambda request: (200, {}, INBOX_ROW)
    code, out = acct("inbox", "--sent", "--unread", "--ad", PUBLIC)
    assert out["data"]["rows"] == [{"id": "c9", "link": "/mesaje/c9", "classes": ["unread"], "cells": ["", "Buyer", "Is it free?"]}]
    assert acct.seen[-1]["url"].endswith("/mesaje?sentonly=True&unreadonly=True&articleId=" + PUBLIC)
    acct.routes[("GET", "/mesaje")] = (200, {}, "<html></html>")
    assert acct("inbox")[1]["error"]["code"] == "drift"


def test_ad_shows_form_values_and_photos(acct):
    edit_routes(acct)
    code, out = acct("ad", GUID)
    row = out["data"]["rows"][0]
    assert code == 0 and (row["title"], row["price"], row["currency"], row["price_type"]) == ("Flat, 2 rooms", "48000", "EUR", "negociabil")
    assert row["description"] == "Line one\nLine two & more" and [p["id"] for p in row["photos"]] == [11, 12]


def test_form_serialization_matches_the_browser_rules():
    assert editform.controls(EDIT, PARTIAL) == BASE_PAIRS
    assert editform.number("48000.00") == "48000" and editform.number("12.50") == "12.5"
    changed = editform.change(BASE_PAIRS, price="90000", description="a\nb")
    assert dict(changed)["PriceVar"] == dict(changed)["Price"] == "90000" and dict(changed)["Description"] == "a\r\nb"
    assert editform.controls("<html></html>", "") is None


def test_edit_preview_is_the_exact_post_and_sends_nothing(acct):
    edit_routes(acct)
    code, out = acct("edit-ad", GUID, "--price", "47999", "--description", "New\ntext")
    request = out["data"]["request"]
    expected = editform.encode(editform.change(BASE_PAIRS, "47999", "New\ntext"))
    assert (code, out["outcome"], out["data"]["mode"]) == (0, "preview", "preview")
    assert request["body"] == expected.replace(TOKEN, "<antiforgery token>")
    assert dict(parse_qsl(request["body"]))["Description"] == "New\r\ntext"
    assert out["data"]["changes"]["PriceVar"] == {"from": "48000", "to": "47999"}
    assert sent(acct) == [] and TOKEN not in json.dumps(out)


def test_edit_confirm_posts_the_preview_body_and_reads_back(acct):
    edit_routes(acct, post=applied(acct))
    code, out = acct("edit-ad", GUID, "--price", "47999", "--confirm")
    post = sent(acct)[0]
    assert code == 0 and post["method"] == "POST" and post["url"] == f"{ORIGIN}/editeaza-anuntul-{GUID}.html"
    assert post["data"].decode() == editform.encode(editform.change(BASE_PAIRS, "47999"))
    assert post["headers"]["content-type"] == "application/x-www-form-urlencoded"
    assert out["data"]["verified"] is True


def unconfirmed(code, out, check):
    error = out["error"]
    assert (code, out["exit_code"], out["ok"], error["write_happened"], error["retryable"]) == (6, 6, False, "unknown", False), out
    assert "Not confirmed" in error["next_step"] and check in error["next_step"]


def test_an_edit_the_form_does_not_show_is_unconfirmed(acct):
    edit_routes(acct)  # the page still shows the old price after the POST
    code, out = acct("edit-ad", GUID, "--price", "47999", "--confirm")
    unconfirmed(code, out, f"publi24 ad {GUID}")
    assert len(sent(acct)) == 1


def test_a_description_edit_the_site_stored_is_verified(acct):
    """The live page writes CRLF after <textarea>; it was read as part of the text, so no description edit ever matched."""
    def post(request):
        acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = (200, {}, EDIT.replace("Line one\r\nLine two &amp; more", "New\r\ntext"))
        return 302, {"Location": "/promo"}, ""
    edit_routes(acct, post=post)
    code, out = acct("edit-ad", GUID, "--description", "New\ntext", "--confirm")
    assert (code, out["data"].get("verified")) == (0, True)
    assert dict(parse_qsl(sent(acct)[0]["data"].decode()))["Description"] == "New\r\ntext"


def test_only_the_line_break_after_the_textarea_tag_is_dropped():
    assert dict(editform.controls(EDIT.replace("Line one", "\r\nLine one"), PARTIAL))["Description"] == "\nLine one\nLine two & more"


@pytest.mark.parametrize("page", [URLError("reset"), (502, {}, ""), CHALLENGE, (200, {}, "<html></html>"),
                                  (200, {}, EDIT.replace("48000.00", "4.8.0"))])
def test_an_edit_whose_read_back_fails_never_says_it_was_not_written(acct, page):
    def post(request):
        acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = page
        return 302, {"Location": "/promo"}, ""
    edit_routes(acct, post=post)
    code, out = acct("edit-ad", GUID, "--price", "47999", "--confirm")
    unconfirmed(code, out, f"publi24 ad {GUID}")
    assert len(sent(acct)) == 1


def test_edit_refused_or_lost_answer(acct):
    edit_routes(acct, post=(200, {}, '<span class="field-validation-error">Titlul este obligatoriu</span>'))
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    assert (code, out["error"]["code"], out["error"]["write_happened"]) == (4, "rejected", False)
    assert "Titlul este obligatoriu" in out["error"]["message"]
    edit_routes(acct, post=URLError("reset"))
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    unconfirmed(code, out, f"publi24 ad {GUID}")


def test_edit_needs_a_change_and_an_ad(acct):
    assert acct("edit-ad", GUID)[1]["error"]["code"] == "usage"
    acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = (404, {}, "")
    assert acct("edit-ad", GUID, "--price", "1")[1]["outcome"] == "not_found"


def test_edit_refuses_a_changed_page(acct):
    edit_routes(acct)
    acct.routes[("GET", f"/editeaza-anuntul-{GUID}.html")] = (200, {}, EDIT.replace('name="Description"', 'name="Text"'))
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    assert (code, out["error"]["code"]) == (4, "drift") and sent(acct) == []


def test_reply_preview_and_confirm(acct):
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/Inbox/SendInbox")] = (200, {}, "sent")
    args = ("reply", "c9", "--ad", PUBLIC, "--title", "Flat & co", "--text", "Hello, ok?")
    code, out = acct(*args)
    body = dict(parse_qsl(out["data"]["request"]["body"]))
    assert code == 0 and sent(acct) == []
    assert body == {"MessageText": '{"messageType":"text","messageContent":"Hello, ok?","attachments":[]}',
                    "ObjectTitle": '"Flat & co"', "ObjectId": PUBLIC, "InboxId": "c9",
                    "__RequestVerificationToken": "<antiforgery token>"}
    code, out = acct(*args, "--confirm")
    post = sent(acct)[0]
    assert code == 0 and dict(parse_qsl(post["data"].decode()))["__RequestVerificationToken"] == TOKEN
    assert post["headers"]["x-requested-with"] == "XMLHttpRequest"
    acct.routes[("POST", "/Inbox/SendInbox")] = (200, {}, "vip")
    code, out = acct(*args, "--confirm")
    assert (code, out["error"]["code"], out["error"]["write_happened"]) == (4, "rejected", False)


PAGE = "<!DOCTYPE html><html><body>Site in maintenance</body></html>"


@pytest.mark.parametrize("answer, exit_code", [((200, {}, PAGE), 6), ((200, {}, ""), 6), ((302, {"Location": "/"}, ""), 6), ((408, {}, ""), 6), ((400, {}, ""), 4)])
def test_a_reply_or_photo_is_refused_only_by_a_refusal(acct, tmp_path, answer, exit_code):
    edit_routes(acct)
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/Inbox/SendInbox")] = acct.routes[("POST", "/mapi/MyArticles/UploadPictureMultipart")] = answer
    image = tmp_path / "pic.jpg"
    image.write_bytes(b"\xff\xd8JPEGDATA")
    for args, look in ((("reply", "c9", "--ad", PUBLIC, "--title", "Flat", "--text", "Hello"), "publi24 inbox --sent"), (("photo-add", GUID, str(image)), f"publi24 ad {GUID}")):
        code, out = acct(*args, "--confirm")
        if exit_code == 6:
            unconfirmed(code, out, look)
        else:
            assert (code, out["error"]["code"], out["error"]["write_happened"]) == (4, "rejected", False)
    assert len(sent(acct)) == 2


def test_a_photo_change_the_site_answers_false_is_refused(acct):
    edit_routes(acct)
    acct.routes[("DELETE", "/mapi/MyArticles/DeletePicture/11")] = (200, {}, "false")
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/PlaceAd/ReorderPictures")] = (200, {}, "False")
    for args in (("photo-remove", GUID, "11"), ("photo-order", GUID, "--order", "12,11")):
        code, out = acct(*args, "--confirm")
        assert (code, out["error"]["code"], out["error"]["write_happened"]) == (4, "rejected", False), args


def test_a_reply_answered_with_the_new_message_is_sent(acct):
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/Inbox/SendInbox")] = (200, {}, '<div class="chat-message">Hello</div>')
    code, out = acct("reply", "c9", "--ad", PUBLIC, "--title", "Flat", "--text", "Hello", "--confirm")
    assert (code, out["data"]["mode"]) == (0, "sent")


def test_an_edit_or_activation_answered_408_is_unconfirmed(acct):
    edit_routes(acct, post=(408, {}, ""))
    unconfirmed(*acct("edit-ad", GUID, "--price", "1", "--confirm"), f"publi24 ad {GUID}")
    activation(acct, (408, {}, ""))
    unconfirmed(*acct("ad-action", GUID, "activate", "--confirm"), "publi24 my-ads")


def test_photo_add_preview_confirm_and_bad_file(acct, tmp_path):
    edit_routes(acct)
    acct.routes[("POST", "/mapi/MyArticles/UploadPictureMultipart")] = (200, {}, '{"id":13,"blocked":false}')  # the fields the site's script reads
    image = tmp_path / "pic.jpg"
    image.write_bytes(b"\xff\xd8JPEGDATA")
    code, out = acct("photo-add", GUID, str(image))
    request = out["data"]["request"]
    assert code == 0 and request["url"] == f"{ORIGIN}/mapi/MyArticles/UploadPictureMultipart?articleId={GUID}&rank=3"
    assert 'name="picture"; filename="pic.jpg"' in request["body"] and "<10 bytes of pic.jpg>" in request["body"]
    assert sent(acct) == []
    code, out = acct("photo-add", GUID, str(image), "--confirm")
    post = sent(acct)[0]
    assert code == 0 and b"JPEGDATA" in post["data"] and post["headers"]["x-tenant-name"] == "publi24"
    assert post["headers"]["content-type"].split("boundary=")[1] in post["data"].decode("latin-1")
    code, out = acct("photo-add", GUID, str(tmp_path / "x.gif"))
    assert (code, out["error"]["code"]) == (2, "usage")


def test_photo_remove_and_order(acct):
    edit_routes(acct)
    acct.routes[("DELETE", "/mapi/MyArticles/DeletePicture/11")] = (200, {}, "true")
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/PlaceAd/ReorderPictures")] = (200, {}, "True")
    code, out = acct("photo-remove", GUID, "11")
    assert code == 0 and out["data"]["request"]["method"] == "DELETE" and sent(acct) == []
    assert acct("photo-remove", GUID, "99")[1]["outcome"] == "not_found"
    assert acct("photo-remove", GUID, "11", "--confirm", "--dry-run")[1]["outcome"] == "preview" and sent(acct) == []
    assert acct("photo-remove", GUID, "11", "--confirm")[0] == 0 and sent(acct)[0]["url"].endswith("/DeletePicture/11")
    code, out = acct("photo-order", GUID, "--order", "12,11")
    assert out["data"]["request"]["body"] == '{"pictureIds":[12,11]}'
    assert out["data"]["request"]["headers"]["__RequestVerificationToken"] == "<antiforgery token>"
    assert acct("photo-order", GUID, "--order", "12")[1]["error"]["code"] == "usage"
    code, out = acct("photo-order", GUID, "--order", "12,11", "--confirm")
    assert code == 0 and sent(acct)[-1]["headers"]["__requestverificationtoken"] == TOKEN


def test_login_redirect_means_exit_3_with_the_chrome_refresh_step(acct):
    acct.routes[("GET", "/pagini-personale")] = (302, {"Location": "/Account/LogOn?ReturnUrl=%2Fpagini-personale"}, "")
    code, out = acct("my-ads")
    assert (code, out["error"]["code"], out["error"]["next_step"]) == (3, "auth_required", account.RELOGIN)


def test_challenge_starts_the_cooldown_and_names_the_chrome_step(acct):
    acct.routes[("GET", "/pagini-personale")] = (403, {"cf-mitigated": "challenge"}, "<title>Just a moment...</title>")
    code, out = acct("my-ads")
    assert (code, out["error"]["next_step"]) == (5, account.RELOGIN)
    n = len(acct.seen)
    code, out = acct("my-ads")
    assert code == 5 and len(acct.seen) == n  # refused locally during the cooldown


def test_no_session_and_route_allowlist(acct):
    os.unlink(account.files()[0])
    assert acct("my-ads")[1]["error"]["code"] == "auth_required"
    for method, url in (("GET", ORIGIN + "/Account/LogOff"), ("POST", ORIGIN + "/pagini-personale"),
                        ("DELETE", ORIGIN + "/mesaje"), ("GET", "https://example.com/mesaje")):
        with pytest.raises(http.Failure):
            account.route(method, url)
    account.route("GET", ORIGIN + f"/editeaza-anuntul-{GUID}.html")


def test_robots_deny_stops_an_account_route(acct):
    acct.routes[("GET", "/robots.txt")] = (200, {}, "User-agent: *\nDisallow: /pagini-personale\n")
    code, out = acct("my-ads")
    assert (code, out["error"]["code"]) == (5, "robots_denied") and len(acct.seen) == 1


# ---- session renewal, cooldown, headers ------------------------------------------------------------------



def by_cookie(cookie, good, bad):
    """Answers `good` to a request carrying `cookie`, `bad` to any other."""
    return lambda request: good if cookie in request["headers"]["cookie"] else bad


def own_ads(acct):
    return [r for r in acct.seen if r["url"].endswith("/pagini-personale")]


def clock(tmp_path):
    return json.loads((tmp_path / "state" / "publi24" / "clock.json").read_text())


def test_a_challenged_read_takes_the_new_clearance_from_chrome_and_repeats_once(acct, tmp_path):
    account.files()[1].write_text(json.dumps([GUID]))  # an ad this CLI saw on the saved account
    acct.chrome[:] = [entry("cf_clearance", "new"), entry(".ASPXAUTH", "secret-login", "www.publi24.ro")]
    acct.routes[("GET", "/pagini-personale")] = by_cookie("cf_clearance=new", (200, {}, ADS), CHALLENGE)
    code, out = acct("my-ads")
    sent_cookies = [r["headers"]["cookie"] for r in own_ads(acct)]
    assert code == 0 and out["data"]["rows"][0]["id"] == GUID
    assert ["cf_clearance=old" in c for c in sent_cookies] == [True, False, False] and len(sent_cookies) == 3  # stale, same-account check, repeat
    assert {e["name"]: e["value"] for e in read_jar(account.files()[0])}["cf_clearance"] == "new"
    assert oct(os.stat(account.files()[0]).st_mode & 0o777) == "0o600" and clock(tmp_path)["until"] == 0
    assert out["data"]["requests"] == 4  # robots + the three


def test_a_logged_out_read_takes_the_new_login_from_chrome_and_repeats_once(acct):
    acct.chrome[:] = [entry(".ASPXAUTH", "newer-login", "www.publi24.ro")]
    acct.routes[("GET", "/pagini-personale")] = by_cookie(".ASPXAUTH=newer-login", (200, {}, ADS), LOGGED_OUT)
    code, out = acct("my-ads")
    assert code == 0 and len(own_ads(acct)) == 3
    assert "secret-login" not in account.files()[0].read_text() and "newer-login" in account.files()[0].read_text()


def test_the_same_cookies_in_chrome_mean_a_cooldown_and_no_repeat(acct, tmp_path):
    acct.chrome[:] = [entry("cf_clearance", "old"), entry(".ASPXAUTH", "secret-login", "www.publi24.ro")]
    acct.routes[("GET", "/pagini-personale")] = CHALLENGE
    code, out = acct("my-ads")
    assert (code, out["error"]["code"]) == (5, "blocked") and len(own_ads(acct)) == 1
    state = clock(tmp_path)
    assert state["reason"] == "challenge" and 21000 < state["until"] - time.time() <= 21600
    n = len(acct.seen)
    assert acct("my-ads")[0] == 5 and len(acct.seen) == n  # refused locally during the cooldown


def test_a_write_is_never_repeated(acct, tmp_path):
    edit_routes(acct, post=CHALLENGE)
    acct.chrome[:] = [entry("cf_clearance", "new")]
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    unconfirmed(code, out, f"publi24 ad {GUID}")
    assert len(sent(acct)) == 1 and clock(tmp_path)["reason"] == "challenge"
    os.unlink(tmp_path / "state" / "publi24" / "clock.json")
    edit_routes(acct, post=LOGGED_OUT)
    acct.chrome[:] = [entry(".ASPXAUTH", "newer-login", "www.publi24.ro")]
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    assert (code, out["error"]["code"], out["error"]["write_happened"]) == (3, "auth_required", False) and len(sent(acct)) == 2  # one more POST, not two


@pytest.mark.parametrize("answer", [(403, {}, ""), (429, {}, ""), CHALLENGE])
def test_a_write_the_site_blocks_is_unconfirmed_and_starts_the_cooldown(acct, tmp_path, answer):
    """A 403 has come back for a change the site had applied."""
    edit_routes(acct, post=answer)
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    unconfirmed(code, out, f"publi24 ad {GUID}")
    assert (out["outcome"], out["error"]["code"]) == ("unconfirmed", "upstream")
    assert len(sent(acct)) == 1 and clock(tmp_path)["until"] > time.time()


@pytest.mark.parametrize("reason, exit_code", [("HTTP 429", 5), ("HTTP 503", 4)])
def test_a_cooldown_that_starts_before_the_write_sent_nothing(acct, tmp_path, monkeypatch, reason, exit_code):
    edit_routes(acct)
    write = account.write

    def blocked_meanwhile(*args):  # another command is blocked between this command's reads and its write
        (tmp_path / "state" / "publi24" / "clock.json").write_text(json.dumps({"last": time.time(), "until": time.time() + 600, "reason": reason}))
        return write(*args)
    monkeypatch.setattr(account, "write", blocked_meanwhile)
    code, out = acct("edit-ad", GUID, "--price", "1", "--confirm")
    assert (code, out["error"]["write_happened"]) == (exit_code, False) and sent(acct) == []


@pytest.mark.parametrize("stop", ["cache", "cooldown", "bug", "interrupt", "sigterm"])
def test_whatever_stops_the_command_once_the_write_left_is_unconfirmed(acct, monkeypatch, stop):
    def full(*_):
        raise OSError(28, "No space left on device")

    def post(request):
        if stop == "sigterm":
            os.kill(os.getpid(), signal.SIGTERM)
        if stop in ("bug", "interrupt"):
            raise ZeroDivisionError if stop == "bug" else KeyboardInterrupt
        monkeypatch.setattr(http.Client, "forget", full) if stop == "cache" else monkeypatch.setattr(cli_session.pacing.Pacer, "halt", full)
        return (503, {}, "") if stop == "cooldown" else (302, {"Location": "/promo"}, "")
    edit_routes(acct, post=post)
    old = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(RuntimeError("nobody turned SIGTERM into an envelope")))
    try:
        unconfirmed(*acct("edit-ad", GUID, "--price", "1", "--confirm"), f"publi24 ad {GUID}")
        assert len(sent(acct)) == 1
        if stop in ("bug", "interrupt", "sigterm"):  # the same stop in a read wrote nothing
            acct.routes[("GET", "/mesaje")] = post
            code, out = acct("inbox")
            assert (code, out["error"]["code"], out["error"]["write_happened"]) == (1, "local_error", False)
    finally:
        signal.signal(signal.SIGTERM, old)


@pytest.mark.parametrize("answer, exit_code", [((200, {}, '{"success": true}'), 0), ((200, {}, "<html>maintenance</html>"), 6), ((302, {"Location": "/"}, ""), 6)])
def test_auto_renew_is_done_only_when_the_site_says_so(acct, answer, exit_code):
    page = ADS + f'<input name="__RequestVerificationToken" value="{TOKEN}">'
    acct.routes[("GET", "/pagini-personale")] = (200, {}, page)
    acct.routes[("POST", f"/MyArticles/ToggleAutoRenew/{GUID}")] = answer
    assert acct("ad-action", GUID, "auto-renew", "--confirm")[0] == exit_code


def test_every_list_says_whether_it_was_cut(acct):
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS)
    acct.routes[("GET", "/mesaje")] = (200, {}, INBOX_EMPTY)
    acct.routes[("GET", "/mapi/account/PhoneList")] = (200, {}, "[]")
    for name in ("my-ads", "inbox", "phones"):
        data = acct(name)[1]["data"]
        assert data["truncated"] is False and data["next_cursor"] is None, name
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS + '<ul class="pagination"><li class="current"><a>1</a></li><li class="arrow"><a href="?pag=2">2</a></li></ul>')
    acct.routes[("GET", "/mesaje")] = (200, {}, INBOX_ROW + '<ul class="pagination"><li class="arrow"><a href="?pag=2">2</a></li></ul>')
    for name in ("my-ads", "inbox"):
        data = acct(name)[1]["data"]
        assert data["truncated"] is True and data["next_cursor"] is None, name


@pytest.mark.parametrize("answer, code", [(LOGGED_OUT, 3), (CHALLENGE, 5)])
def test_chrome_signed_in_as_another_account_is_refused(acct, answer, code):
    account.files()[1].write_text('["someone-elses-ad"]')
    acct.chrome[:] = [entry("cf_clearance", "new"), entry(".ASPXAUTH", "other-login", "www.publi24.ro")]
    acct.routes[("GET", "/pagini-personale")] = by_cookie("cf_clearance=new", (200, {}, ADS), answer)  # the other account lists a different ad
    got, out = acct("my-ads")
    assert got == code and len(own_ads(acct)) == 2  # the saved session's try and the check, no repeat
    assert "secret-login" in account.files()[0].read_text() and "other-login" not in account.files()[0].read_text()
    if code == 3:
        assert "another Publi24 account" in out["error"]["message"]


def test_a_server_error_starts_the_short_backoff(acct, tmp_path):
    acct.routes[("GET", "/pagini-personale")] = (503, {"Retry-After": "120"}, "")
    code, out = acct("my-ads")
    assert (code, out["error"]["retryable"]) == (4, True) and 100 < clock(tmp_path)["until"] - time.time() <= 120
    n = len(acct.seen)
    assert acct("my-ads")[0] == 4 and len(acct.seen) == n


def test_the_clock_file_of_the_public_reads_is_the_cooldown_and_an_old_one_lapses(acct, tmp_path):
    path = tmp_path / "state" / "publi24" / "clock.json"
    path.parent.mkdir(parents=True)
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS)
    path.write_text(json.dumps({"last": 152476.7, "until": time.time() + 600, "reason": "challenge"}))  # the shape older versions wrote
    assert acct("my-ads")[0] == 5 and own_ads(acct) == []
    path.write_text(json.dumps({"last": 152476.7, "until": 1, "reason": "challenge"}))
    assert acct("my-ads")[0] == 0


def test_requests_carry_matching_client_hints_and_the_ajax_ones_look_like_fetch(acct):
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS)
    acct.routes[("GET", "/mapi/Statistics/PrivateStatisticsForArticle")] = (200, {}, json.dumps(STATS))
    acct("my-ads")
    acct("stats", GUID)
    page, ajax = own_ads(acct)[0]["headers"], acct.seen[-1]["headers"]
    for headers in (page, ajax):
        assert "Chrome/150.0.0.0" in headers["user-agent"] and '"Google Chrome";v="150"' in headers["sec-ch-ua"]
        assert headers["sec-ch-ua-platform"] == '"Linux"' and headers["sec-ch-ua-mobile"] == "?0"
    assert "sec-fetch-mode" not in page and ajax["sec-fetch-mode"] == "cors" and "sec-fetch-user" not in ajax


def test_a_captcha_widget_on_a_form_page_is_not_a_challenge():
    widget = b'<div class="g-recaptcha" data-sitekey="k"></div>'
    assert account.classify(cli_session.session.Reply(200, {}, widget)) == "ok"
    assert account.classify(cli_session.session.Reply(200, {}, b"<title>Just a moment...</title>")) == "logged_out"
    assert account.classify(cli_session.session.Reply(403, {}, b"")) == "logged_out"  # a bare 403 may be a stale clearance too
    assert account.classify(cli_session.session.Reply(429, {}, b"")) == "rate_limited"


def test_other_cookies_changing_in_chrome_do_not_trigger_a_renewal(acct):
    acct.chrome[:] = [entry("cf_clearance", "old"), entry(".ASPXAUTH", "secret-login", "www.publi24.ro"), entry("OnlineStatus", "other")]
    acct.routes[("GET", "/pagini-personale")] = CHALLENGE
    assert acct("my-ads")[0] == 5 and len(own_ads(acct)) == 1  # no same-account check, no repeat


def test_public_reads_use_the_saved_session_when_there_is_one(acct):
    search = cli.fixture_urls()["search"]
    acct.routes[("GET", search.split("publi24.ro", 1)[1])] = by_cookie("cf_clearance=old", (200, {}, cli.fixture("search")["body"]), CHALLENGE)
    code, out = acct("search", "--county", "Brașov", "--city", "Brașov", "--limit", "1")
    assert code == 0 and out["data"]["rows"] and out["data"]["requests"] == 2
    for request in acct.seen:  # robots.txt too
        assert "cf_clearance=old" in request["headers"]["cookie"] and "Chrome/150.0.0.0" in request["headers"]["user-agent"]


def test_a_challenged_public_read_cools_down_once_chrome_has_nothing_newer(acct, tmp_path):
    search = cli.fixture_urls()["search"]
    acct.chrome[:] = [entry("cf_clearance", "old"), entry(".ASPXAUTH", "secret-login", "www.publi24.ro")]
    acct.routes[("GET", search.split("publi24.ro", 1)[1])] = CHALLENGE
    code, out = acct("search", "--county", "Brașov", "--city", "Brașov")
    assert (code, out["error"]["code"]) == (5, "blocked") and clock(tmp_path)["reason"] == "challenge"


def test_a_confirmed_write_clears_cached_pages_so_the_read_back_is_live(acct):
    """P6: after photo-order the next `detail` answered from cache and the agent opened Chrome to see the live page."""
    page = cli.fixture("detail")
    path = cli.fixture_urls()["detail"].split("publi24.ro", 1)[1]
    acct.routes[("GET", path)] = (200, {}, page["body"])
    edit_routes(acct)
    acct.routes[("GET", "/pagini-personale")] = (200, {}, f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    acct.routes[("POST", "/PlaceAd/ReorderPictures")] = (200, {}, "True")
    url = cli.fixture_urls()["detail"]
    pages = lambda: [r for r in acct.seen if r["url"] == url]
    assert acct("detail", url)[0] == 0 and acct("detail", url)[0] == 0 and len(pages()) == 1  # the second read is cached
    assert acct("photo-order", GUID, "--order", "12,11")[0] == 0 and acct("detail", url)[0] == 0 and len(pages()) == 1  # a preview changes nothing
    assert acct("photo-order", GUID, "--order", "12,11", "--confirm")[0] == 0
    assert acct("detail", url)[0] == 0 and len(pages()) == 2  # live again


def test_account_page_reads_use_the_mapi_headers_and_shape_their_rows(acct):
    acct.routes[("GET", "/mapi/account/Profile")] = (200, {}, json.dumps({"email": "o@example.invalid", "city": "Town"}))
    acct.routes[("GET", "/mapi/Payment/BillingAddresses")] = (200, {}, "[]")
    acct.routes[("GET", "/mapi/Credit/CreditAmount")] = (200, {}, json.dumps({"creditAmount": 3.5}))
    for name, key in (("profile", "city"), ("credits", "creditAmount")):
        code, out = acct(name)
        assert code == 0 and key in out["data"]["rows"][0], name
    assert acct.seen[-1]["headers"]["x-tenant-name"] == "publi24" and acct.seen[-1]["headers"]["x-api-version"] == "1.0"
    code, out = acct("billing-addresses")
    assert (code, out["outcome"]) == (0, "empty") and acct.seen[-1]["headers"]["x-api-version"] == "2.0"
    assert sent(acct) == []


def test_account_page_lists_page_and_say_when_more_follow(acct):
    acct.routes[("GET", "/mapi/notification/List")] = (200, {}, json.dumps({"items": [{"id": "n1"}], "paging": {"totalCount": 9, "pageCount": 3, "page": 2}}))
    code, out = acct("notifications", "--page", "2", "--limit", "3")
    assert code == 0 and out["data"]["rows"] == [{"id": "n1"}] and (out["data"]["total"], out["data"]["next_cursor"], out["data"]["truncated"]) == (9, 3, True)
    assert "page=2" in acct.seen[-1]["url"] and "pageSize=3" in acct.seen[-1]["url"] and "hideRead=false" in acct.seen[-1]["url"]
    acct.routes[("GET", "/mapi/Credit/Transactions")] = (200, {}, json.dumps({"items": [], "pagingInfo": {"totalItems": 0, "totalPages": 1}}))
    code, out = acct("transactions")
    assert (code, out["outcome"], out["data"]["next_cursor"]) == (0, "empty", None)
    assert "pag=1" in acct.seen[-1]["url"] and "from=2017-04-01" in acct.seen[-1]["url"] and "to=20" in acct.seen[-1]["url"]
    acct.routes[("GET", "/mapi/FollowUsers/FollowedUsers")] = (204, {}, "")
    code, out = acct("followed-users")
    assert (code, out["outcome"], out["data"]["total"]) == (0, "empty", 0)
    acct.routes[("GET", "/mapi/FollowUsers/FollowedUsers")] = (200, {}, json.dumps({"rows": [{"id": "u1"}], "paging": {"totalCount": 1}}))
    code, out = acct("followed-users")
    assert (code, out["error"]["code"]) == (4, "drift")  # a renamed key is not an empty list
    for body in ("<html>moved</html>", '[{"id": 1}]'):
        acct.routes[("GET", "/mapi/SearchAgents")] = (200, {}, body)
        code, out = acct("saved-searches")
        assert (code, out["error"]["code"]) == (4, "drift"), body


def test_counters_read_five_cheap_endpoints(acct):
    acct.routes[("GET", "/MyArticles/GetMyArticlesCount")] = (200, {}, '{"Active":1,"Inactive":0}')
    acct.routes[("GET", "/Inbox/GetTotalMessagesCount")] = (200, {}, "4")
    acct.routes[("GET", "/Notifications/GetUnreadCount")] = (200, {}, "2")
    acct.routes[("GET", "/mapi/AutomaticReposts/GetActiveAutomaticRepostsCount")] = (200, {}, "0")
    acct.routes[("GET", "/mapi/Counters/JobNotificationCounts")] = (200, {}, '{"myCandidates":0,"myApplications":0}')
    code, out = acct("counters")
    assert code == 0 and out["data"]["rows"][0] == {"ads": {"Active": 1, "Inactive": 0}, "messages": 4, "notifications": 2,
                                                    "auto_reposts": 0, "jobs": {"myCandidates": 0, "myApplications": 0}}
    acct.routes[("GET", "/Inbox/GetTotalMessagesCount")] = (200, {}, PAGE)
    code, out = acct("counters")
    assert (code, out["error"]["code"]) == (4, "drift") and "messages counter" in out["error"]["message"]


def test_ad_action_previews_the_pages_own_requests_then_reads_back(acct):
    state = {"list": "active"}  # where the fake site currently keeps the ad
    page = lambda which: (lambda r: (200, {}, ADS if state["list"] == which else EMPTY_ADS))
    acct.routes[("GET", "/pagini-personale")] = lambda r: (200, {}, ADS.replace("</div></div></div>", f'</div></div></div><input name="__RequestVerificationToken" value="{TOKEN}">', 1) if state["list"] == "active" else EMPTY_ADS + f'<input name="__RequestVerificationToken" value="{TOKEN}">')
    for which, path in (("inactive", "/anunturi-inactive"), ("waiting", "/anunturi-in-asteptare"), ("rejected", "/anunturi-respinse")):
        acct.routes[("GET", path)] = page(which)
    acct.routes[("POST", "/MyArticles/InactivateArticles")] = lambda r: (state.update(list="inactive") or (200, {}, ""))
    acct.routes[("POST", "/MyArticles/RemoveArticles")] = lambda r: (state.update(list=None) or (200, {}, ""))
    acct.routes[("GET", "/MyArticles/ActivateArticles")] = lambda r: (state.update(list="active") or (302, {"Location": "/pagini-personale"}, ""))
    acct.routes[("POST", f"/MyArticles/ToggleAutoRenew/{GUID}")] = (200, {}, '{"success":true,"isActive":true}')
    code, out = acct("ad-action", GUID, "deactivate", "--reason", "Alt motiv")
    body = dict(parse_qsl(out["data"]["request"]["body"]))
    assert code == 0 and out["data"]["mode"] == "preview" and sent(acct) == []
    assert body == {"__RequestVerificationToken": "<antiforgery token>", "ArticleIds": json.dumps([GUID]), "Reason": "Alt motiv"}
    code, out = acct("ad-action", GUID, "deactivate", "--confirm")
    post = sent(acct)[0]
    assert post["url"].endswith("/MyArticles/InactivateArticles") and dict(parse_qsl(post["data"].decode()))["__RequestVerificationToken"] == TOKEN
    assert out["data"]["verified"] is True and out["data"]["list"] == "inactive"
    code, out = acct("ad-action", GUID, "activate", "--confirm")
    assert out["data"]["verified"] is True and any(r["url"].endswith("/MyArticles/ActivateArticles?ArticleIds=%5B%22" + GUID + "%22%5D") for r in acct.seen)
    code, out = acct("ad-action", GUID, "auto-renew", "--confirm")
    assert code == 0 and "isActive" in out["data"]["sent"][0]["answer"]
    code, out = acct("ad-action", GUID, "remove", "--confirm")
    assert out["data"]["verified"] is True and out["data"]["list"] is None
    code, out = acct("ad-action", "00000000-0000-4000-8000-000000000000", "remove")
    assert (code, out["outcome"]) == (0, "not_found")
    code, out = acct("ad-action", GUID, "explode")
    assert code == 2


def activation(acct, answer, after=None):
    """An inactive ad, and `answer` to its activation GET; `after` replaces every own-ads page once it was sent. Returns the activation requests seen."""
    lists = {"/pagini-personale": EMPTY_ADS, "/anunturi-inactive": ADS, "/anunturi-in-asteptare": EMPTY_ADS, "/anunturi-respinse": EMPTY_ADS}
    acct.routes.update({("GET", path): (200, {}, html) for path, html in lists.items()})

    def activate(request):
        if after:
            acct.routes.update({("GET", path): after for path in lists})
        if isinstance(answer, Exception):
            raise answer
        return answer
    acct.routes[("GET", "/MyArticles/ActivateArticles")] = activate
    return lambda: [r for r in acct.seen if "/ActivateArticles" in r["url"]]


@pytest.mark.parametrize("answer, exit_code", [((403, {}, ""), 6), (CHALLENGE, 6), (LOGGED_OUT, 3)])
def test_an_activation_is_a_write_and_is_never_repeated_with_newer_cookies(acct, answer, exit_code):
    tries = activation(acct, answer)
    acct.routes[("GET", "/pagini-personale")] = (200, {}, ADS)  # Chrome's newer cookies belong to the same account, so a read would take them
    acct.chrome[:] = [entry("cf_clearance", "new"), entry(".ASPXAUTH", "newer-login", "www.publi24.ro")]
    assert acct("ad-action", GUID, "activate", "--confirm")[0] == exit_code and len(tries()) == 1


@pytest.mark.parametrize("answer, after", [(URLError("reset"), None), ((502, {}, ""), None), ((302, {"Location": "/pagini-personale"}, ""), None),
                                           ((302, {"Location": "/pagini-personale"}, ""), URLError("reset")), ((302, {"Location": "/pagini-personale"}, ""), CHALLENGE)])
def test_an_activation_without_proof_is_unconfirmed(acct, answer, after):
    tries = activation(acct, answer, after)
    code, out = acct("ad-action", GUID, "activate", "--confirm")
    unconfirmed(code, out, "publi24 my-ads")
    assert len(tries()) == 1
