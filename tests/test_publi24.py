"""Synthetic captures and fake transport, with all sockets disabled."""
import csv
from email.message import Message
from http.client import IncompleteRead
import io
import json
import re
from pathlib import Path

import pytest

from publi24 import cli, http, listings, schema

SEARCH = cli.fixture_urls()["search"]
DETAIL = cli.fixture_urls()["detail"]
ID = "a" * 32


def test_anonymous_read_refused_outside_a_mise_install(run, monkeypatch):
    from cli_session import installed
    monkeypatch.setattr(installed, "INSTALLS", Path("/nonexistent"))
    code, _ = run("search", "--county", "Brașov", "--city", "Brașov", "--json")
    assert code == 4 and run.calls == []


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    for name in ("CONFIG", "CACHE", "STATE", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    monkeypatch.delenv("PUBLI24_MAX_AGE", raising=False)
    monkeypatch.setattr(http.time, "sleep", lambda seconds: None)
    calls, replies = [], {}

    class Reply:
        def __init__(self, status, headers, body):
            self.code, self.headers, self.body = status, Message(), body.encode()
            for name, value in headers.items():
                self.headers[name] = value  # names in any case, as urllib gives them

        def read(self, limit):
            return self.body[:limit]

        def close(self):
            pass

    class Opener:
        def open(self, request, timeout):
            # The real http.get runs; the fake sits below it, so a verb or body change fails here.
            assert request.get_method() == "GET" and request.data is None, request.full_url
            assert timeout == 30
            calls.append(request.full_url)
            return Reply(*replies[request.full_url])

    monkeypatch.setattr(http, "build_opener", lambda *handlers: Opener())
    replies[http.ROBOTS] = (200, {}, "User-agent: *\nDisallow: /DetailAd/\nDisallow: /Scripts/\n")
    replies[SEARCH] = (200, {}, cli.fixture("search")["body"])
    replies[DETAIL] = (200, {}, cli.fixture("detail")["body"])

    def call(*args):
        code = cli.main(list(args))
        stdout = capsys.readouterr().out
        if "--json" not in args:
            return code, stdout
        value = json.loads(stdout)
        assert set(value) == {"schema_version", "ok", "outcome", "exit_code", "data", "error"}
        assert value["schema_version"] == 2
        assert value["exit_code"] == code
        if code:
            assert value["ok"] is False
            assert set(value["error"]) - {"reason"} == {"code", "message", "retryable", "write_happened", "next_step"}
            assert value["error"]["write_happened"] is False
        else:
            assert value["ok"] and value["error"] is None
        return code, value

    call.calls, call.replies = calls, replies
    return call


def test_doctor_and_drift_offline(run, tmp_path):
    settings_dir = tmp_path / "config" / "publi24"
    settings_dir.mkdir(parents=True)
    (settings_dir / "config").write_text('PUBLI24_MAX_AGE="600"\nPRIVATE_TOKEN=unprinted\n')
    code, doc = run("--json", "doctor")
    assert code == 0 and doc["data"]["config_names"] == ["PUBLI24_MAX_AGE"]
    assert doc["data"]["max_age_seconds"] == 600
    assert doc["data"]["secret_names"] == []
    assert doc["data"]["auth_source"] == "none"
    assert doc["data"]["robots"]["status"] == "uncached"
    assert run("drift", "--json")[0] == 0
    assert run.calls == []
    assert run("doctor", "--live", "--json")[1]["data"]["requests"] == 1
    assert run.calls == [http.ROBOTS]
    assert run("drift", "--json", "--live", "--url", DETAIL)[1]["data"]["live"]["site_build"] == "494.3"


def test_detail_and_cache(run):
    _, data = run("detail", DETAIL, "--json")
    row = data["data"]["rows"][0]
    assert row["id"] == ID and row["source_url"] == DETAIL and row["retrieved_utc"]
    assert (row["price"], row["currency"], row["price_per_m2"]) == (75000, "EUR", 1485)
    assert (row["usable_m2"], row["built_m2"], row["rooms"]) == (50.5, 60, 2)
    assert (row["floor"], row["total_floors"], row["year_built"]) == ("etaj 2", 5, 1980)
    assert row["seller_type"] == "private" and row["latitude"] == 45.65
    assert row["neighbourhood"] == "Example" and row["photo_count"] == 1
    assert row["valid_from_local"].startswith("01.12.2025")
    assert row["auto_reposted"] is True and row["refreshed_at_local"] == row["valid_from_local"]
    assert row["created_at"] is None and row["created_at_estimate"].startswith("2025-10-09")
    assert row["views"] is None
    assert row["attributes"]["Numar bai"] == "1"
    assert run.calls == [http.ROBOTS, DETAIL]
    _, output = run("detail", DETAIL, "--format", "csv")
    assert list(csv.DictReader(io.StringIO(output)))[0]["id"] == ID
    _, output = run("detail", DETAIL, "--format", "jsonl")
    assert json.loads(output)["id"] == ID
    assert run.calls == [http.ROBOTS, DETAIL]


def test_search_pagination_and_cursor(run):
    flags = ("--county", "Brașov", "--city", "Brașov")
    original = run.replies[SEARCH][2]
    page2 = original.replace('class="current"><a>1', 'class="current"><a>2').replace("a" * 32, "b" * 32)
    run.replies[SEARCH + "?pag=2"] = (200, {}, page2)
    _, first = run("search", *flags, "--limit", "1", "--json")
    assert first["data"]["next_cursor"] == "2:0"
    _, second = run("search", *flags, "--all", "--cursor", "2:0", "--json")
    assert [row["id"] for row in second["data"]["rows"]] == ["b" * 32]
    _, complete = run("search", *flags, "--all", "--json")
    assert len(complete["data"]["rows"]) == complete["data"]["pages"] == 2
    assert complete["data"]["next_cursor"] is None
    assert run.calls == [http.ROBOTS, SEARCH, SEARCH + "?pag=2"]


@pytest.mark.parametrize("flags, place", [(("--county", "Brașov"), "brasov/"), ((), "")], ids=["county only", "no place"])
def test_search_without_a_city(run, flags, place):
    page = cli.fixture("search")["body"].replace("brasov/brasov/", place)  # its next-page link is of the same search
    run.replies[SEARCH.replace("brasov/brasov/", place)] = (200, {}, page)
    code, response = run("search", *flags, "--limit", "1", "--json")
    assert code == 0 and response["data"]["rows"], response["error"]


def test_search_filters(run):
    flags = ("--county", "Brasov", "--city", "Brasov", "--min-price", "4e4", "--max-price", "85000",
             "--floor", "2", "--seller", "private", "--rooms", "2", "--min-surface", "50.1")
    url = SEARCH + "?minprice=40000&maxprice=85000&storey=etaj+2&commercial=false"
    html = cli.fixture("search")["body"].split('<ul class="pagination">')[0]
    run.replies[url] = (200, {}, html)
    _, response = run("search", *flags, "--json")
    assert response["data"]["rows"][0]["seller_type"] == "private"
    assert run.calls == [http.ROBOTS, url]
    assert run("search", *flags, "--max-surface", "50.4", "--json")[1]["outcome"] == "empty"


def test_empty_and_not_found(run):
    run.replies[SEARCH] = (200, {}, '<meta name="search-result-total-items" content="0">')
    run.replies[DETAIL] = (404, {}, "")
    assert run("search", "--county", "Brasov", "--city", "Brasov", "--json")[1]["outcome"] == "empty"
    assert run("detail", DETAIL, "--json")[1]["outcome"] == "not_found"


@pytest.mark.parametrize("args, word, fix", [
    (("doctr",), "doctr", "Did you mean `publi24 doctor --json`?"),
    (("doctor", "--liev"), "--liev", "Did you mean `publi24 doctor --live --json`?"),
    (("search", "--conty", "Brasov"), "--conty", "Did you mean `publi24 search --county Brasov --json`?"),
    (("doctor", "--zzz"), "--zzz", "Run `publi24 doctor --help`."),
])
def test_usage_errors_name_the_fix(run, args, word, fix):
    code, value = run(*args, "--json")
    assert code == 2 and word in value["error"]["message"] and value["error"]["next_step"] == fix and run.calls == []


def test_fields_project_rows_but_the_snapshot_keeps_whole_ones(run):
    flags = ("--county", "Brasov", "--city", "Brasov")
    html = cli.fixture("search")["body"].split('<ul class="pagination">')[0].replace('content="21"', 'content="1"')
    run.replies[SEARCH] = (200, {}, html)
    rows = run("search", *flags, "--fields", "title,price", "--json")[1]["data"]["rows"]
    assert rows and all(set(row) == {"title", "price"} for row in rows)
    snapshot = run("snapshot", *flags, "--fields", "title", "--json")[1]["data"]
    assert snapshot["snapshot_id"] == 1 and all(set(row) == {"title"} for row in snapshot["rows"])
    assert "currency" in run("history", ID, "--json")[1]["data"]["rows"][0]
    code, value = run("search", *flags, "--fields", "titel", "--json")
    assert code == 2 and "titel" in value["error"]["message"] and "'title'" in value["error"]["next_step"]
    code, value = run("search", *flags, "--feilds", "title", "--json")
    assert code == 2 and value["error"]["next_step"] == "Did you mean `publi24 search --county Brasov --city Brasov --fields title --json`?"


@pytest.mark.parametrize("args", [
    ("search", "--coun", "Brasov"), ("detail",), ("raw", "/DetailAd/IncrementViewHit"),
    ("raw", "https://www.publi24.ro/DetailAd/IncrementViewHit?adid=sample"),
    ("raw", "https://www.publi24.ro/Account/Login"), ("post",), ("search", "--city", "Stefanesti"), ("search", "--city", "Rășinari"),
])
def test_usage_and_no_mutation_routes(run, args):
    assert run(*args, "--json")[0] == 2
    assert run.calls == []


@pytest.mark.parametrize(("status", "headers", "body"), [
    (403, {}, ""), (429, {"Retry-After": "120"}, ""), (200, {"cf-mitigated": "challenge"}, ""),
    (503, {}, "<title>Just a moment...</title>"),
])
def test_block_is_terminal_and_durable(run, status, headers, body):
    run.replies[DETAIL] = (status, headers, body)
    code, blocked = run("detail", DETAIL, "--json")
    assert code == 5
    assert blocked["error"]["next_step"] == "Stop. Check publi24 doctor for robots policy and cooldown."
    assert run.calls == [http.ROBOTS, DETAIL]
    assert run("detail", DETAIL, "--fresh", "--json")[0] == 5
    assert run.calls == [http.ROBOTS, DETAIL]
    assert run("doctor", "--json")[1]["data"]["clock"]["until"] > 0


@pytest.mark.parametrize("status, low, high", [(429, 50, 70), (503, 0, 5)])  # a block waits a minute at least; a server error as long as it says
def test_retry_after_0_shortens_only_a_server_error(run, status, low, high):
    run.replies[DETAIL] = (status, {"Retry-After": "0"}, "")
    assert run("detail", DETAIL, "--json")[0] == (5 if status == 429 else 4)
    assert low < run("doctor", "--json")[1]["data"]["clock"]["until"] - http.time.time() < high


def test_a_body_cut_half_way_is_a_retryable_connection_failure(run, monkeypatch):
    def cut(self, limit):
        raise IncompleteRead(b"half")
    monkeypatch.setattr(type(http.build_opener().open(http.Request(http.ROBOTS), 30)), "read", cut)
    code, value = run("search", "--city", "Brasov", "--json")
    assert (code, value["error"]["code"], value["error"]["retryable"]) == (4, "upstream", True)


@pytest.mark.parametrize("status", [403, 429])
def test_a_block_whose_page_is_cut_is_still_a_block(run, monkeypatch, status):
    run.replies[DETAIL] = (status, {}, "half")
    opener = type(http.build_opener())
    real = opener.open

    def cut(self, request, timeout):
        response = real(self, request, timeout)
        if response.code == status:
            response.read = lambda limit: (_ for _ in ()).throw(IncompleteRead(b"half"))
        return response
    monkeypatch.setattr(opener, "open", cut)
    assert run("detail", DETAIL, "--json")[0] == 5
    assert run("doctor", "--json")[1]["data"]["clock"]["until"] > 0


def test_detail_reads_grouped_thousands_in_areas(run):
    body = cli.fixture("detail")["body"].replace('"additionalProperty":[{"name":"Numar bai","value":"1"}]',
        '"additionalProperty":[{"name":"Suprafata teren","value":"1.200 m²"}]')
    run.replies[DETAIL] = (200, {}, body)
    assert run("detail", DETAIL, "--json")[1]["data"]["rows"][0]["land_m2"] == 1200


def test_robots_rules_are_kept_a_day(run, monkeypatch):
    now = [http.time.time()]
    monkeypatch.setattr(http.time, "time", lambda: now[0])
    for hours, reads in ((0, 1), (3, 1), (25, 2)):
        now[0] += hours * 3600
        stale = run("doctor", "--json")[1]["data"]["robots"].get("stale")
        assert run("detail", DETAIL, "--json")[0] == 0 and run.calls.count(http.ROBOTS) == reads
        assert stale is {0: None, 3: False, 25: True}[hours]  # what doctor says is what the next read does


def test_robots_denies_before_data_get(run):
    run.replies[http.ROBOTS] = (200, {}, "User-agent: *\nDisallow: /anunturi/*/sample/$\nDisallow: /anunturi/*/anunt/\n")
    assert run("detail", DETAIL, "--json")[1]["error"]["code"] == "robots_denied"
    assert run.calls == [http.ROBOTS]


@pytest.mark.parametrize(("status", "exit_code"), [(401, 3), (500, 4), (302, 4)])
def test_auth_and_upstream_failures(run, status, exit_code):
    run.replies[DETAIL] = (status, {}, "")
    code, response = run("detail", DETAIL, "--json")
    assert code == exit_code
    if status == 401:
        assert response["error"]["next_step"] == "Use a public listing or search URL."
    assert run.calls == [http.ROBOTS, DETAIL]


def test_snapshot_history_and_diff(run):
    flags = ("--county", "Brasov", "--city", "Brasov", "--json")
    assert run("diff", *flags)[1]["outcome"] == "insufficient_snapshots"
    assert run.calls == []
    html = cli.fixture("search")["body"].split('<ul class="pagination">')[0].replace('content="21"', 'content="2"')
    card = html[html.index('<div class="article-item"'):]
    run.replies[SEARCH] = (200, {}, html + card.replace(ID, "b" * 32))
    assert run("snapshot", *flags)[1]["data"]["snapshot_id"] == 1
    run.replies[SEARCH] = (200, {}, html.replace("75000.00", "73000.00").replace("75 000 EUR", "73 000 EUR") + card.replace(ID, "c" * 32))
    assert run("snapshot", *flags)[1]["data"]["snapshot_id"] == 2
    assert run.calls == [http.ROBOTS, SEARCH, http.ROBOTS, SEARCH]
    assert [row["change"] for row in run("diff", *flags)[1]["data"]["rows"]] == ["repriced", "removed", "new"]
    assert [row["price"] for row in run("history", ID, "--json")[1]["data"]["rows"]] == [75000, 73000]
    assert run.calls == [http.ROBOTS, SEARCH, http.ROBOTS, SEARCH]


def test_town_finds_its_county_and_native_sort(run):
    url = SEARCH + "?orderby=price&ordered=asc"
    run.replies[url] = (200, {}, cli.fixture("search")["body"].split('<ul class="pagination">')[0])
    _, response = run("search", "--city", "Brașov", "--sort", "price-asc", "--json")  # no --county: Brașov is a town
    assert response["data"]["source_url"] == url and response["data"]["rows"]
    assert run.calls == [http.ROBOTS, url]
    assert cli.TOWNS["brasov"] == "brasov" and cli.TOWNS["stefanesti"] is None


@pytest.mark.parametrize("command", ["search", "snapshot"])
def test_price_bounds_use_visible_currency_and_exclude_overpriced_rows(run, command):
    flags = ("--city", "Brasov", "--min-price", "75", "--max-price", "100")
    url = SEARCH + "?minprice=75&maxprice=100"
    html = cli.fixture("search")["body"].split('<ul class="pagination">')[0].replace('content="21"', 'content="2"')
    card = html[html.index('<div class="article-item"'):]
    run.replies[url] = (200, {}, html.replace("75 000 EUR", "75 EUR")
                        + card.replace(ID, "b" * 32).replace("75 000 EUR", "101 EUR"))
    code, response = run(command, *flags, "--json")
    assert code == 0
    assert [(row["id"], row["price"], row["currency"]) for row in response["data"]["rows"]] == [(ID, 75, "EUR")]
    if command == "snapshot":
        assert run("history", "b" * 32, "--json")[1]["data"]["rows"] == []
        assert run("history", ID, "--json")[1]["data"]["rows"][0]["price"] == 75


def test_price_filter_preserves_search_currency_when_enriching(run):
    url = SEARCH + "?maxprice=100&currency=ron"
    html = cli.fixture("search")["body"].split('<ul class="pagination">')[0]
    run.replies[url] = (200, {}, html.replace("75 000 EUR", '<span class="old-price">150 EUR</span>'
                                            '<span class="new-price">100 RON</span>'))
    args = ("search", "--city", "Brasov", "--currency", "ron", "--max-price", "100", "--details", "--json")
    code, response = run(*args)
    assert code == 0
    row = response["data"]["rows"][0]
    assert (row["price"], row["currency"], row["detail_status"]) == (100, "RON", "ok")
    run.replies[url] = (200, {}, html.replace("75 000 EUR", "100 EUR"))
    assert run(*args, "--fresh")[1]["outcome"] == "empty"


def test_offline_selftest_replays_every_read_without_network(run):
    code, result = run("selftest", "--json")
    assert code == 0
    assert {row["command"]: row["status"] for row in result["data"]["rows"]} == {
        "doctor": "ok", "drift": "ok", "search": "ok", "detail": "ok", "raw": "ok",
        "snapshot": "ok", "diff": "ok", "history": "ok",
    }
    assert run.calls == []


def test_drift_names_required_field_and_command(run):
    html = cli.fixture("detail")["body"].replace('"name":"Sample apartment",', "")
    html = html.replace("<h1>Sample apartment</h1>", "")
    run.replies[DETAIL] = (200, {}, html)
    code, result = run("detail", DETAIL, "--json", "--soft-drift")
    assert (code, result["outcome"]) == (4, "drift")
    assert result["error"]["message"] == "detail: detail.title is missing or malformed"
    assert "publi24 drift --live" in result["error"]["next_step"]
    run.replies[DETAIL] = (200, {}, cli.fixture("detail")["body"])
    assert run("drift", "--live", "--url", DETAIL, "--json")[0] == 0


@pytest.mark.parametrize("replacement", ['', '"floorLevel":["etaj 2"],', '"floorLevel":"   ",'])
def test_optional_drift_in_default_and_soft_modes(run, replacement):
    html = cli.fixture("detail")["body"].replace('"floorLevel":"etaj 2",', replacement)
    run.replies[DETAIL] = (200, {}, html)
    for flags in ((), ("--soft-drift",)):
        code, result = run("detail", DETAIL, "--json", *flags)
        assert code == 0
        assert not (result["data"]["rows"][0]["floor"] or "").strip()
        assert "detail.floor is missing or malformed" in result["data"]["warnings"]
        assert result["data"]["warnings"].count("detail.floor is missing or malformed") == 1


def test_strict_drift_is_opt_in(run):
    code, response = run("detail", DETAIL, "--strict-drift", "--json")
    assert (code, response["outcome"]) == (4, "drift")
    assert response["error"]["message"].startswith("detail: detail.")
    assert run("detail", DETAIL, "--strict-drift", "--soft-drift", "--json")[0] == 2


def test_strict_snapshot_does_not_store_rows(run):
    url = SEARCH + "?pag=2"
    body = cli.fixture("search")["body"]
    run.replies[url] = (200, {}, body.replace('class="current"><a>1', 'class="current"><a>2'))
    assert run("snapshot", "--city", "Brasov", "--strict-drift", "--json")[0] == 4
    assert run("history", ID, "--json")[1]["data"]["rows"] == []


def test_detail_title_uses_visible_decoded_text(run):
    body = cli.fixture("detail")["body"].replace('"name":"Sample apartment"', '"name":"&#238;nchiriere"')
    body = body.replace("<h1>Sample apartment</h1>", "<h1>&#238;nchiriere</h1>")
    run.replies[DETAIL] = (200, {}, body)
    assert run("detail", DETAIL, "--json")[1]["data"]["rows"][0]["title"] == "închiriere"


def test_network_error_recommends_checking_availability(run, monkeypatch):
    from urllib.error import URLError

    def unavailable(_):
        raise URLError("offline")

    monkeypatch.setattr(http, "get", unavailable)
    code, response = run("detail", DETAIL, "--json")
    assert (code, response["outcome"]) == (4, "upstream")
    assert response["error"]["retryable"] is True
    assert response["error"]["next_step"] == "Check Publi24 availability before retrying the read."


def test_changed_offer_object_warns_and_uses_visible_price(run):
    html = cli.fixture("detail")["body"].replace('"offers":{', '"offers":[{').replace('}}}\n</script>', '}}]}\n</script>')
    run.replies[DETAIL] = (200, {}, html)
    code, response = run("detail", DETAIL, "--json")
    assert (code, response["outcome"]) == (0, "ok")
    assert response["data"]["warnings"][0] == "offers is missing or malformed"
    row = response["data"]["rows"][0]
    assert (row["price"], row["currency"]) == (75000, "EUR")


def test_optional_nested_and_build_fields(run):
    body = cli.fixture("detail")["body"].replace('"image":[{"@type":"ImageObject","contentUrl":"https://example.invalid/photo.webp"}]',
                                                 '"image":[{"contentUrl":{}},42,"https://example.invalid/ok.webp"]')
    body = body.replace('"additionalProperty":[{"name":"Numar bai","value":"1"}]',
                        '"additionalProperty":[null,{"name":[],"value":"1"},{"name":"Example","value":"2"}]')
    body = body.replace('"@type":"Person"', '"@type":{}').replace('"description":"Synthetic listing with a balcony."',
                                                                 '"description":[],"extra":true')
    body = body.replace('/bundles/detailadjs', '/bundles/renamed')
    run.replies[DETAIL] = (200, {}, body)
    code, response = run("detail", DETAIL, "--json")
    assert code == 0
    data = response["data"]
    assert data["site_build"] is None
    row = data["rows"][0]
    assert row["description"].startswith("Synthetic listing")
    assert row["photo_urls"] == ["https://example.invalid/ok.webp"]
    assert row["attributes"]["Example"] == "2"
    assert row["seller_type"] is None
    for field in ("description", "detail.site_build", "image.contentUrl", "offers.seller.@type",
                  "offers.itemOffered.additionalProperty[]", "offers.itemOffered.additionalProperty[].name"):
        assert f"{field} is missing or malformed" in data["warnings"]
    code, drift = run("drift", "--live", "--url", DETAIL, "--json")
    assert code == 0 and drift["data"]["live"]["site_build"] is None


def test_search_uses_cards_when_optional_structured_items_change(run):
    html = cli.fixture("search")["body"]
    for value in ("null", "{}", "[]", '[null,{"url":42}]'):
        body = re.sub(r'(?<="itemListElement":).*?(?=,"numberOfItems")', value, html)
        run.replies[SEARCH] = (200, {}, body)
        code, result = run("search", "--city", "Brasov", "--limit", "1", "--fresh", "--json")
        assert code == 0 and result["data"]["rows"][0]["price"] == 75000
        assert any(warning.startswith("search.itemListElement") for warning in result["data"]["warnings"])


def test_selftest_drift_names_command_and_field(run, monkeypatch):
    fetch = cli.FixtureClient.fetch

    def changed(client, *args, **kwargs):
        data = fetch(client, *args, **kwargs)
        if data["source_url"] == SEARCH:
            data["body"] = data["body"].replace('name="search-result-total-items"', 'name="renamed"')
        return data

    monkeypatch.setattr(cli.FixtureClient, "fetch", changed)
    code, result = run("selftest", "--json")
    assert (code, result["outcome"]) == (4, "selftest_failed")
    assert {"command": "search", "status": "fail",
            "reason": "search: search.total is missing or malformed"} in result["data"]["rows"]
    assert run.calls == []


@pytest.mark.parametrize("kind", ["response", "search", "detail"])
def test_schema_required_and_optional_contract(kind):
    source = cli.fixture("search" if kind == "search" else "detail")
    row = {"response": lambda: source, "search": lambda: listings.search_page(source)["rows"][0],
           "detail": lambda: listings.detail_page(source)[0]}[kind]()
    shape = schema.SHAPES[kind]
    for field in shape["required"]:
        missing = row.copy()
        missing.pop(field)
        for invalid in (missing, {**row, field: None}, {**row, field: []}, {**row, field: {}}):
            with pytest.raises(http.Failure) as raised:
                schema.validate(invalid, kind, [])
            assert (raised.value.exit_code, raised.value.kind, str(raised.value)) == (
                4, "drift", f"{kind}.{field} is missing or malformed")
    for field in set(shape["properties"]) - set(shape["required"]):
        missing = row.copy()
        missing.pop(field)
        for invalid in (missing, {**row, field: None}, {**row, field: ""}, {**row, field: {}}):
            warnings = []
            schema.validate(invalid, kind, warnings)
            assert f"{kind}.{field} is missing or malformed" in warnings
    assert schema.validate({**row, "extra_key": 42}, kind, [])["extra_key"] == 42


@pytest.mark.parametrize(("command", "positionals", "flags", "values"), [
    ("search", [], "--deal --kind --county --city --min-price --max-price --currency --rooms --min-surface "
     "--max-surface --floor --seller --limit --cursor --sort --format",
     "rent houses Brasov Predeal 0 10.5 ron 1 0 12.5 0 agency 1 1:0 price-desc csv"),
    ("snapshot", [], "--city --format", "Predeal jsonl"),
    ("diff", [], "--currency --format", "eur csv"),
    ("detail", [DETAIL], "--format", "jsonl"),
    ("history", [ID], "--format", "csv"),
    ("doctor", [], "", ""),
    ("drift", [], "--url", DETAIL),
    ("raw", [http.ROBOTS], "", ""),
    ("selftest", [], "", ""),
])
def test_flag_parser_command_contract(command, positionals, flags, values, capsys):
    parser = cli.parser()
    boolean = {
        "search": ["--fresh", "--all", "--details", "--soft-drift", "--strict-drift"],
        "snapshot": ["--details", "--soft-drift", "--strict-drift"],
        "detail": ["--fresh", "--soft-drift", "--strict-drift"],
        "drift": ["--live", "--soft-drift", "--strict-drift"],
        "doctor": ["--live"], "raw": ["--fresh"], "selftest": ["--live"],
    }
    empty = parser.parse_args([command, *positionals])
    assert empty.command == command
    assert empty.json is False
    selected = parser.parse_args(["--json", command, *positionals,
                                  *(arg for pair in zip(flags.split(), values.split()) for arg in pair)])
    assert selected.json is True
    assert parser.parse_args([command, *positionals, "--json"]).json is True
    for option in boolean.get(command, []):
        field = option[2:].replace("-", "_")
        assert getattr(empty, field) is False
        assert getattr(parser.parse_args([command, *positionals, option]), field) is True
    if command in {"search", "snapshot", "diff"}:
        assert (empty.deal, empty.kind) == ("sale", "apartments")
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args([command, "--help"])
    assert help_exit.value.code == 0
    assert f"usage: publi24 {command}" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["--kind", "--property", "--estate", "--category"])
def test_search_takes_the_sibling_tools_names(run, name):
    code, value = run("search", name, "house", "--transaction", "rent", "--count", "40", "--dry-run", "--json")
    assert (code, value["data"]["estimated_requests"]) == (0, 2)
    args = cli.parser().parse_args(["diff", name, "house"])
    assert args.kind == "houses" and "/de-vanzare/case/" in cli.query(args)[0]
    assert cli.parser().parse_args(["search", "--all-pages"]).all is True


@pytest.mark.parametrize("argv", [
    [], ["--j", "doctor"], ["search", "--j"], ["search", "--limit", "1", "--all"],
    ["search", "--min-price", "nonsense"], ["search", "--min-price", "nan"],
    ["search", "--min-price", "inf"], ["search", "--max-price", "-1"], ["search", "--limit", "0"],
    ["search", "--rooms", "-1"], ["search", "--limit", "1.1"], ["search", "--cursor", "0:0"],
    ["search", "--cursor", "1:-1"], ["search", "--cursor", "1:0:0"], ["search", "--format", "xml"],
    ["search", "--sort", "random"], ["search", "--seller", "everyone"], ["search", "--currency", "usd"],
    ["search", "--deal", "lease"], ["search", "--kind", "villas"],
])
def test_flag_parser_rejects_invalid_input(argv):
    with pytest.raises(http.Failure) as raised:
        cli.parser().parse_args(argv)
    assert (raised.value.exit_code, raised.value.kind) == (2, "usage")


def test_response_baseline_shape_and_search_metadata():
    search = listings.search_page(cli.fixture("search"))
    detail, build = listings.detail_page(cli.fixture("detail"))
    assert set(search["rows"][0]) == set(schema.SHAPES["search"]["properties"])
    assert set(detail) == set(schema.SHAPES["detail"]["properties"])
    assert (search["total"], search["page"], search["next_url"], search["site_build"]) == (
        21, 1, SEARCH + "?pag=2", "494.3")
    assert build == "494.3"
    assert search["rows"][0]["neighbourhood"] == "Sample area"
    assert search["rows"][0]["listing_date_text"] == "1 decembrie"
    assert search["rows"][0]["photo_urls"] == detail["photo_urls"] == ["https://example.invalid/photo.webp"]


@pytest.mark.parametrize("url", [DETAIL, SEARCH, SEARCH + "?orderby=price&ordered=asc&pag=2&minprice=1&maxprice=2&storey=parter&commercial=false&currency=eur",
                                 http.ORIGIN + "/bundles/detailadjs?v=sample&av=1", http.ROBOTS])
def test_read_route_boundary_accepts_only_public_gets(url):
    assert http.checked(url).geturl() == url


@pytest.mark.parametrize("url", [
    DETAIL + "?extra=1", DETAIL + "#frag", SEARCH + "?unknown=1",
    http.ORIGIN + "/bundles/detailadjs?v=sample&unknown=1", http.ROBOTS + "?v=1",
    SEARCH.replace("https:", "http:"), SEARCH.replace("www.publi24.ro", "publi24.ro"),
    SEARCH.replace("www.publi24.ro", "example.invalid"), "https://[broken",
])
def test_read_route_boundary_rejects_unsupported_urls(url):
    with pytest.raises(http.Failure) as raised:
        http.checked(url)
    assert raised.value.exit_code == 2


def test_search_card_only_land_and_photo_fallbacks():
    source = cli.fixture("search")
    land = DETAIL.replace("/apartamente/apartamente-2-camere/", "/terenuri/")
    source["body"] = f"""
        <meta name="search-result-total-items" content="1">
        <div class="article-item" data-articleid="">
            <h2 class="article-title"><a href="{land}">Ignored card</a></h2>
        </div>
        <div class="article-item" data-articleid="unknown">
            <h2 class="article-title"><a href="https://example.invalid">Off-site card</a></h2>
        </div>
        <div class="article-item" data-articleid="sample">
            <h2 class="article-title"><a href="{land}">Garden plot</a></h2>
            <p class="article-description">Near the station.</p>
            <span class="article-short-info">1.234 m<sup>2</sup></span>
            <span class="article-location">Brasov, Brasov</span>
            <span class="article-lbl-reposted">Reposted</span><span class="art-promoted">Promoted</span>
            <span class="article-img-count-number">3</span>
            <span class="art-img"><img src="data:image/gif,blank" data-src="/example.jpg"></span>
        </div>
    """
    rows = listings.search_page(source)["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "Garden plot" and row["description"] == "Near the station."
    assert (row["land_m2"], row["usable_m2"], row["rooms"]) == (1234, None, None)
    assert (row["price_per_m2"], row["price_per_m2_currency"]) == (None, None)
    assert (row["city"], row["county"], row["neighbourhood"]) == ("Brasov", "Brasov", None)
    assert (row["auto_reposted"], row["promoted"], row["photo_count"]) == (True, True, 3)
    assert row["photo_urls"] == [http.ORIGIN + "/example.jpg"]
    source["body"] = source["body"].replace(' data-src="/example.jpg"', "").replace(
        '<span class="article-location">Brasov, Brasov</span>', "")
    parsed = listings.search_page(source)["rows"][0]
    assert parsed["photo_urls"] == [] and parsed["location_text"] is None


def test_rooms_from_property_path():
    assert listings.rooms_from_path(DETAIL) == 2
    assert listings.rooms_from_path(DETAIL.replace("apartamente-2-camere", "garsoniera")) == 1
    assert listings.rooms_from_path(DETAIL.replace("apartamente-2-camere", "garsoniere")) is None


@pytest.mark.parametrize(("changes", "field"), [
    ({"retrieved_utc": "2026-01-01T00:00:00"}, "retrieved_utc"),
    ({"retrieved_utc": "invalid"}, "retrieved_utc"),
    ({"source_url": "http://example.invalid"}, "source_url"),
])
def test_response_schema_names_invalid_metadata(changes, field):
    with pytest.raises(http.Failure, match=rf"response\.{field} is missing or malformed") as raised:
        schema.validate({**cli.fixture("detail"), **changes}, "response", [])
    assert raised.value.exit_code == 4


def test_detail_html_backfills_optional_fields():
    source = cli.fixture("detail")
    source["body"] = """
        <div class="detail-title"><h1>Sample studio</h1>
          <div class="product-price"><span>750</span><span>RON</span></div>
          <span class="previous-price">800 RON</span>
        </div>
        <span class="detail-price-type">per month</span>
        <div class="detail-info"><p><a class="maincolor">Brasov</a><a class="maincolor">Predeal</a></p></div>
        <div class="article-detail"><p class="article-description">Visible copy only.</p></div>
        <a href="/public-user-profile-sample">Profile</a>
        <div class="partner-site-link"><a href="https://example.invalid/ad">Partner ad</a></div>
        <span class="article-views-count">1.234</span>
        <script>imageList.push({src: '/first.webp'}); imageList.push({src: '/first.webp'});</script>
    """
    row, _ = listings.detail_page(source)
    assert (row["title"], row["description"]) == ("Sample studio", "Visible copy only.")
    assert (row["county"], row["city"], row["location_text"]) == ("Brasov", "Predeal", "Brasov, Predeal")
    assert (row["price"], row["currency"], row["previous_price"], row["views"]) == (750, "RON", 800, 1234)
    assert (row["price_period_text"], row["valid_from_local"], row["refreshed_at_local"]) == ("per month", None, None)
    assert row["seller_profile_url"] == http.ORIGIN + "/public-user-profile-sample"
    assert row["partner_url"] == "https://example.invalid/ad"
    assert (row["photo_urls"], row["photo_count"]) == (["/first.webp"], 1)


def test_detail_uses_structured_title_without_heading():
    source = cli.fixture("detail")
    source["body"] = source["body"].replace("<h1>Sample apartment</h1>", "").replace(
        '"name":"Sample apartment"', '"name":"Col&#539; central"')
    assert listings.detail_page(source)[0]["title"] == "Colț central"


def test_search_pagination_reports_which_field_drifted():
    source = cli.fixture("search")
    for markup, field in (('class="current"', "page"), ('class="arrow"><a', "next_url")):
        body = source["body"].replace(markup, 'class="renamed"><a' if "<a" in markup else 'class="renamed"')
        with pytest.raises(http.Failure, match=rf"search\.{field} is missing") as raised:
            listings.search_page({**source, "body": body})
        assert raised.value.exit_code == 4


def test_search_warns_on_missing_build_and_preserves_structured_land_area():
    source = cli.fixture("search")
    body = source["body"].replace("apartamente/apartamente-2-camere/", "terenuri/").replace(
        "/bundles/searchfilters_js", "/bundles/renamed")
    warnings = []
    parsed = listings.search_page({**source, "body": body}, warnings)
    assert parsed["site_build"] is None and "search.site_build is missing or malformed" in warnings
    assert (parsed["rows"][0]["usable_m2"], parsed["rows"][0]["land_m2"]) == (None, 50.5)


def test_detail_maps_organization_to_agency():
    source = cli.fixture("detail")
    body = source["body"].replace('"@type":"Person"', '"@type":"Organization"')
    assert listings.detail_page({**source, "body": body})[0]["seller_type"] == "agency"


def test_search_card_without_area_separator_has_no_unit_price():
    source = cli.fixture("search")
    body = source["body"].replace("1 485 EUR/m<sup>2</sup> | 50 m<sup>2</sup>", "750 EUR")
    row = listings.search_page({**source, "body": body})["rows"][0]
    assert (row["price_per_m2"], row["price_per_m2_currency"]) == (None, None)


@pytest.mark.parametrize(("ad_number", "date"), [(946684800, "2000-01-01"), (1767312000, "2026-01-02")])
def test_creation_estimate_includes_both_evidence_boundaries(ad_number, date):
    source = cli.fixture("detail")
    body = source["body"].replace("1760000000", str(ad_number))
    record, _ = listings.detail_page({**source, "body": body})
    assert record["created_at_estimate"].startswith(date)


def test_displayed_comma_grouping_in_search(run):
    body = cli.fixture("search")["body"].replace("75 000 EUR", "250,000 EUR")
    run.replies[SEARCH] = (200, {}, body)
    code, response = run("search", "--city", "Brasov", "--limit", "1", "--json")
    assert code == 0
    assert response["data"]["rows"][0]["price"] == 250000


@pytest.mark.parametrize(("display", "expected"), [
    ("1,234,567 EUR", 1234567), ("1,234.50 EUR", 1234.5),
    ("250,50 EUR", 250.5), ("75 000 EUR", 75000),
    ("0,125 EUR", 0.125), ("0.125 EUR", 0.125), ("10,125 EUR", 10125),
])
def test_displayed_money_formats(display, expected):
    assert listings.money(display) == (expected, "EUR")


def test_config_example_uses_supported_defaults(run, tmp_path):
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "config.example"
    config_path = tmp_path / "config" / "publi24" / "config"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    code, response = run("doctor", "--json")
    assert code == 0
    assert response["data"]["config_names"] == sorted(http.SETTINGS)
    assert response["data"]["max_age_seconds"] == 300
    assert run.calls == []


# Chaos matrix: cooldown / drifted page / server error cells.
def clock_file(tmp_path):
    return tmp_path / "state" / "publi24" / "clock.json"


def test_expired_cooldown_lets_reads_through_again(run, tmp_path):
    run.replies[DETAIL] = (429, {"Retry-After": "120"}, "")
    assert run("detail", DETAIL, "--json")[0] == 5
    clock = json.loads(clock_file(tmp_path).read_text())
    assert clock["until"] > __import__("time").time() + 100
    clock["until"] = 1
    clock_file(tmp_path).write_text(json.dumps(clock))
    run.replies[DETAIL] = (200, {}, cli.fixture("detail")["body"])
    code, response = run("detail", DETAIL, "--json")
    assert code == 0 and response["ok"] is True


@pytest.mark.parametrize("garbage", ["", "{not json", '"x"'])
def test_corrupt_clock_file_fails_closed_never_ok(run, tmp_path, garbage):
    clock_file(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    clock_file(tmp_path).write_text(garbage)
    code, response = run("detail", DETAIL, "--json")
    assert code != 0 and response["ok"] is False
    assert DETAIL not in run.calls


@pytest.mark.parametrize("body", ["", "<html></html>", "\x00\xff garbage", '{"error":"login"}'])
@pytest.mark.parametrize("command", [("search", "--city", "Brasov"), ("detail", DETAIL)])
def test_200_with_unrecognised_page_is_drift_not_ok(run, body, command):
    run.replies[SEARCH] = run.replies[DETAIL] = (200, {}, body)
    code, response = run(*command, "--json")
    assert response["ok"] is False and code == 4, response


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_error_backs_off_and_refuses_next_read_offline(run, status):
    run.replies[DETAIL] = (status, {}, "")
    code, response = run("detail", DETAIL, "--json")
    assert (code, response["error"]["retryable"]) == (4, True)
    calls = list(run.calls)
    code, response = run("detail", DETAIL, "--json")
    assert code == 4 and run.calls == calls and "backoff" in response["error"]["message"]


def serve_pages(run, pages):
    """A search of `pages` pages, one distinct ad each, with a detail page for every ad."""
    first, detail = run.replies[SEARCH][2], cli.fixture("detail")["body"]
    for n in range(1, pages + 1):
        ident = f"{n:032x}"
        html = first.replace("a" * 32, ident).replace('class="current"><a>1', f'class="current"><a>{n}')
        html = html.replace("?pag=2", f"?pag={n + 1}")
        if n == pages:
            html = html.split('<ul class="pagination">')[0] + "</body></html>"
        run.replies[SEARCH + (f"?pag={n}" if n > 1 else "")] = (200, {}, html)
        run.replies[DETAIL.replace("a" * 32, ident)] = (200, {}, detail)


@pytest.mark.parametrize("flags, ceiling", [(("--limit", "9999"), 20), (("--all",), 200)])
def test_request_budget_stops_with_a_cursor(run, flags, ceiling):
    serve_pages(run, 300)
    code, response = run("search", "--city", "Brasov", *flags, "--json")
    data = response["data"]
    assert code == 0 and len(run.calls) == ceiling  # robots.txt plus ceiling - 1 pages
    assert data["truncated"] and data["max_requests"] == ceiling and data["pages"] == ceiling - 1
    assert data["next_cursor"] == f"{ceiling}:0"
    run.calls.clear()
    _, resumed = run("search", "--city", "Brasov", "--cursor", data["next_cursor"], "--limit", "1", "--json")
    assert [row["id"] for row in resumed["data"]["rows"]] == [f"{ceiling:032x}"]


def test_details_spend_the_same_budget(run):
    serve_pages(run, 300)
    _, response = run("search", "--city", "Brasov", "--limit", "9999", "--details", "--json")
    data = response["data"]
    assert len(run.calls) == 20  # robots.txt, then pages and details alternating
    assert len(data["rows"]) == data["detail_pages"] == 9 and data["next_cursor"] == "10:0"
    _, resumed = run("search", "--city", "Brasov", "--cursor", "10:0", "--limit", "1", "--json")
    assert [row["id"] for row in resumed["data"]["rows"]] == [f"{10:032x}"]


def test_filters_read_the_card_and_details_only_when_asked(run):
    html = cli.fixture("search")["body"].replace(',"floorSize":{"value":"50.5","unitText":"MTK"}', "").replace("1 485 EUR/m<sup>2</sup> | 50 m<sup>2</sup>", "")
    run.replies[SEARCH] = (200, {}, html.split('<ul class="pagination">')[0])
    _, response = run("search", "--city", "Brasov", "--min-surface", "40", "--json")
    assert response["data"]["rows"] == [] and response["data"]["unverified"] == 1 and run.calls == [http.ROBOTS, SEARCH]
    _, response = run("search", "--city", "Brasov", "--min-surface", "40", "--details", "--json")
    assert len(response["data"]["rows"]) == 1 and run.calls[-1] == DETAIL


def test_dry_run_sends_nothing(run):
    for args, estimate, ceiling in ((("search", "--limit", "10"), 1, 20), (("search", "--limit", "20", "--details"), 20, 20),
                                    (("search", "--all"), 200, 200), (("snapshot",), 200, 200)):
        data = run(*args, "--city", "Brasov", "--dry-run", "--json")[1]["data"]
        assert (data["estimated_requests"], data["max_requests"], data["requests"]) == (estimate, ceiling, 0)
    assert run.calls == []


def test_truncated_snapshot_is_not_saved(run):
    serve_pages(run, 300)
    _, response = run("snapshot", "--city", "Brasov", "--json")
    data = response["data"]
    assert len(run.calls) == 200 and data["truncated"] and data["next_cursor"] and data["snapshot_id"] is None
    assert "not saved" in data["warnings"][-1]
    assert run("diff", "--city", "Brasov", "--json")[1]["outcome"] == "insufficient_snapshots"


def test_a_full_count_says_busy_in_reason_and_waits_without_the_lock(run, monkeypatch, tmp_path):
    import fcntl

    from cli_session import pacing

    assert run("detail", DETAIL, "--json")[0] == 0
    asked = len(run.calls)
    pacing.CAPS.write_text(json.dumps({"publi24": {"hour": 1}}))
    code, out = run("detail", DETAIL, "--fresh", "--json")
    assert (code, out["error"]["code"], out["error"]["reason"], len(run.calls)) == (5, "busy", "busy", asked)

    waited = []

    def nap(seconds):  # room appears during the wait: the lock must be free meanwhile
        if not waited:
            lock = next(tmp_path.rglob("http.lock"))
            with lock.open("a") as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            pacing.CAPS.write_text("{}")
        waited.append(seconds)

    pacing.CAPS.write_text(json.dumps({"publi24": {"30s": 1}}))
    monkeypatch.setattr(http.time, "sleep", nap)
    assert run("detail", DETAIL, "--fresh", "--json")[0] == 0 and waited and len(run.calls) == asked + 2  # --fresh asks for robots.txt again
