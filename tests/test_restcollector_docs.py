"""The README, the Splunkbase listing and the manifest of restcollector agree with the code (item 217).

A claim in a README that a constant, a heading or a setting can contradict is pinned here, so
changing the code without the text fails the unit stage. The Limits table reads its numbers from
the modules (not from the README), so a changed constant fails.
"""
import base64
import json
import re
import socket
import ssl
import urllib.parse
from pathlib import Path

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_http as http
import restcollector_paginationcore as paginationcore
import restcollector_resultscore as resultscore
import restcollector_retrycore as retrycore
import restcollector_schema as schema
import restcollector_statecore as statecore
import restcollector_template_core as templatecore
import restcollector_testruncore as testruncore

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "restcollector"
README = (APP / "README.md").read_text(encoding="utf-8")
LISTING_PATH = ROOT / "splunkbase" / "restcollector" / "listing.md"


def headings():
    return set(re.findall(r"^## (.+)$", README, flags=re.M))


def section(title):
    match = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(title), README, flags=re.M | re.S)
    assert match, "no ## %s section" % title
    return match.group(1)


def number(value):
    return "{:,}".format(value)


# ---------------------------------------------------------------- headings

REQUIRED = ["Your first collector", "What a role needs", "Limits", "Troubleshooting", "Not supported",
            "Privacy", "App icon", "Compatibility"]


@pytest.mark.parametrize("title", REQUIRED)
def test_the_readme_has_the_publication_section(title):
    assert title in headings()


def test_out_of_scope_is_now_not_supported():
    assert "Out of scope" not in headings()
    assert 'See "Out of scope"' not in README


def test_every_heading_a_runtime_message_or_comment_names_exists():
    """A message that says 'see the README's Discover' must point at a heading that exists."""
    named = set()
    for path in (APP / "bin").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        named.update(re.findall(r"README's \"?([A-Z][A-Za-z ]+?)\"?[)\.,]", text))
    assert named, "the pattern found no heading name at all"
    known = headings() | set(re.findall(r"^\*\*([A-Z][A-Za-z ]+)\.\*\*", README, flags=re.M))
    assert sorted(name for name in named if name not in known) == []


def test_the_stale_sentences_about_missing_pages_are_gone():
    assert "There is no page for accounts" not in README
    assert "There is no setup page" not in README


# ---------------------------------------------------------------- settings

def test_every_setting_is_named_in_backticks_in_the_readme():
    missing = [name for name in schema.names() if "`%s`" % name not in README]
    assert missing == []


# ------------------------------------------------------------------ limits

def limits_rows():
    rows = {}
    for line in section("Limits").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 4 and cells[0] not in ("Limit", "---"):
            rows[cells[0]] = cells[1]
    return rows


# row name -> the text each cell must hold, built from the code constants
def expected_limits():
    return {
        "Response size": ["%d MiB" % core.MAX_RESPONSE_MIB],
        "Time to receive one whole response": ["%d seconds" % http.MAX_TOTAL_SECONDS],
        "Wait for the server": ["%d seconds by default" % int(schema.default("request_timeout")),
                                "%d to %d" % schema.bounds("request_timeout")],
        "Pages in one run": ["%d by default" % paginationcore.DEFAULT_PAGE_LIMIT,
                             "at most %d" % paginationcore.MAX_PAGES_PER_RUN],
        "Paging time of one run": ["%d times `interval`" % paginationcore.RUN_TIME_INTERVALS,
                                   "at least %d" % paginationcore.MIN_RUN_PAGING_SECONDS,
                                   "at most %d seconds" % paginationcore.MAX_RUN_PAGING_SECONDS],
        "Records asked for per page": ["%d by default" % paginationcore.DEFAULT_RECORD_LIMIT,
                                       "1 to %d" % paginationcore.MAX_RECORD_LIMIT],
        "Items one discover step returns": [str(discovercore.MAX_ITEMS)],
        "One discovered item": ["%s characters" % number(discovercore.MAX_ITEM_CHARS)],
        "Redirects followed": [str(core.MAX_REDIRECTS)],
        "A run, retries included": ["%d%% of `interval`" % round(retrycore.BUDGET_SHARE * 100),
                                    "at most %d seconds" % retrycore.BUDGET_CEILING_SECONDS],
        "Retries of one request": ["%d by default" % retrycore.DEFAULT_LIMIT,
                                   "at most %d" % retrycore.MAX_LIMIT],
        "A `Retry-After` wait": ["%d seconds" % retrycore.MAX_RETRY_AFTER_SECONDS],
        "A test run": ["%d items" % testruncore.MAX_ITEMS, "%d pages" % testruncore.MAX_PAGES,
                       "%d records" % testruncore.MAX_RECORDS, "%d seconds" % testruncore.TIME_LIMIT],
        "Saved state": ["%d keys" % statecore.MAX_KEYS,
                        "%s characters a value" % number(statecore.MAX_VALUE_CHARS),
                        "%d KB a record" % (statecore.MAX_RECORD_BYTES // 1024)],
        "Search for a key with a dot in its name": ["%s keys tried in one read" % number(templatecore.MAX_PATH_TRIES)],
        "A placeholder in a template": [number(templatecore.MAX_PLACEHOLDER_LENGTH) + " characters",
                                        "%d placeholders" % templatecore.MAX_PLACEHOLDERS],
        "What one filter produces": ["%s characters" % number(templatecore.MAX_RENDERED_LENGTH)],
        "A URL": ["%d characters" % core.MAX_URL_LENGTH],
        "A body": ["%s characters" % number(core.MAX_BODY_LENGTH)],
        "Parameters and headers of a collector": ["%d parameters" % core.MAX_PAIRS["collect_params"],
                                                   "%d headers" % core.MAX_PAIRS["collect_headers"]],
        "Event fields and captured headers": [
            "%d fields" % resultscore.MAX_EVENT_FIELDS,
            "%s characters a value" % number(resultscore.MAX_FIELD_VALUE),
            "%d headers" % resultscore.MAX_HEADERS_SHOWN,
            "%s characters a value" % number(resultscore.MAX_TEXT)],
    }


def test_the_limits_table_has_a_row_for_every_limit_and_no_other():
    assert sorted(limits_rows()) == sorted(expected_limits())


@pytest.mark.parametrize("limit", sorted(expected_limits()))
def test_each_limit_in_the_table_equals_the_code(limit):
    value = limits_rows().get(limit)
    assert value is not None, "no row for %r" % limit
    for text in expected_limits()[limit]:
        assert text in value, "%r: the table says %r, the code says %r" % (limit, value, text)


def test_the_limits_table_names_where_each_limit_is_explained():
    for line in section("Limits").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 4 and cells[0] not in ("Limit", "---"):
            for title in re.findall(r'"([^"]+)"', cells[3]):
                assert title in headings(), "%r: no section %r" % (cells[0], title)


# ------------------------------------------------------------ not supported

NOT_SUPPORTED = ["Running an external command on results", "Turning certificate checks off", "Plain HTTP",
                 "User-supplied code", "Output throttling", "Custom event-breaking rules"]


@pytest.mark.parametrize("topic", NOT_SUPPORTED)
def test_each_refusal_has_its_own_entry_with_a_reason_and_an_alternative(topic):
    body = section("Not supported")
    match = re.search(r"^\* \*\*%s\.\*\*(.*?)(?=^\* \*\*|\Z)" % re.escape(topic), body, flags=re.M | re.S)
    assert match, "no entry for %s" % topic
    assert "Instead:" in match.group(1)
    assert len(match.group(1).split("Instead:")[0].split()) >= 8, "no reason is given"


# ------------------------------------------------------------ troubleshooting

@pytest.mark.parametrize("entry", ["**429 Too Many Requests.**", "**Certificate errors.**",
                                   "**Encoding only part of a URL.**"])
def test_the_troubleshooting_entries_the_issue_asks_for(entry):
    assert entry in section("Troubleshooting")


def test_the_log_lines_quoted_in_troubleshooting_are_the_ones_the_code_builds():
    text = " ".join(section("Troubleshooting").split())
    assert core.describe_error(ssl.SSLError()) in text
    assert core.describe_error(socket.gaierror()) in text
    assert ("the server asked to wait 120 s, more than the %d s a run waits"
            % retrycore.MAX_RETRY_AFTER_SECONDS) in text


# ----------------------------------------------------------------- manifest

def manifest():
    return json.loads((APP / "app.manifest").read_text(encoding="utf-8"))


def test_the_manifest_points_its_privacy_policy_at_the_readme_section():
    policy = manifest()["info"]["privacyPolicy"]
    assert policy["text"] == "README.md"
    assert policy["name"] == "Privacy"
    assert "Privacy" in headings()
    assert (APP / policy["text"]).is_file()


def test_the_privacy_section_says_where_data_goes_and_that_there_is_no_telemetry():
    text = " ".join(section("Privacy").split())
    assert "no telemetry" in text
    assert "only to the HTTPS endpoints an administrator configures" in text


# ------------------------------------------------------------------ listing

def app_conf_label():
    match = re.search(r"^label\s*=\s*(.+)$", (APP / "default" / "app.conf").read_text(encoding="utf-8"),
                      flags=re.M)
    return match.group(1).strip()


def listing_field(title):
    text = LISTING_PATH.read_text(encoding="ascii")
    match = re.search(r"^%s  \([^)]*\)\n=+\n(.*?)(?=^={20,}\n[A-Z ]+  \(|\Z)" % re.escape(title), text,
                      flags=re.M | re.S)
    assert match, "no %s field" % title
    body = match.group(1)
    if "\n-------------------------------------------------------------------------------\n" in body:
        body = body.split("\n-------------------------------------------------------------------------------\n", 1)[1]
    return body.strip()


def test_the_listing_is_ascii_without_a_byte_order_mark():
    data = LISTING_PATH.read_bytes()
    assert not [b for b in data if b > 127]
    assert not data.startswith(b"\xef\xbb\xbf")


def test_the_listing_name_is_the_label_and_the_manifest_title():
    assert listing_field("APP NAME").splitlines()[0] == app_conf_label() == manifest()["info"]["title"]


def test_the_listing_respects_the_form_limits():
    assert len(listing_field("SUMMARY")) <= 3000
    assert len(listing_field("SHORT DESCRIPTION")) <= 380


@pytest.mark.parametrize("field", ["SUMMARY", "SHORT DESCRIPTION", "DETAILS"])
def test_the_listing_says_the_app_calls_third_party_endpoints(field):
    assert "third-party" in listing_field(field)


def test_the_listing_is_reviewed_against_this_version():
    version = re.search(r"^version = (\S+)", (APP / "default" / "app.conf").read_text(encoding="utf-8"),
                        flags=re.M).group(1)
    assert "Last reviewed against app version %s." % version in LISTING_PATH.read_text(encoding="ascii")


def test_the_listing_names_no_other_products_as_a_model():
    for text in (LISTING_PATH.read_text(encoding="ascii"), README):
        assert ("cri" + "bl") not in text.lower()


def test_the_listing_limits_are_the_readmes():
    details = listing_field("DETAILS")
    for limit in ("Response size", "Pages in one run", "A run, retries included", "Saved state"):
        assert limits_rows()[limit] in details or all(
            part in details for part in expected_limits()[limit]), limit


def test_the_role_table_gives_the_roles_the_endpoints_check():
    """The accounts and state endpoints let `admin_all_objects` through as well (accountscore, statecore)."""
    table = {}
    for line in section("What a role needs").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 2:
            table[cells[0]] = cells[1]
    for row in ("See, add, edit and delete accounts and their secrets", "Read a collector's saved state",
                "Change or delete a collector's saved state"):
        assert "`admin_all_objects`" in table[row] and "`sc_admin`" in table[row], row


def test_the_root_readme_row_describes_the_current_app():
    row = [line for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
           if line.startswith("| [`restcollector`]")][0]
    for text in ("Inputs", "Configuration", "OAuth", "HMAC", "pagination", "HTTPS only"):
        assert text in row


def test_the_limits_note_says_what_each_kind_of_limit_does_to_the_time_range():
    """A page limit lets the run succeed and the range move on ("Pagination"); a size or time limit
    fails the run and keeps the range. The note under the table must not say one rule for all."""
    note = " ".join(section("Limits").strip().split("\n\n")[-1].split())
    paging = " ".join(section("Pagination").split())
    assert "the run still succeeds, and the range moves on, so those pages are not collected later" in paging
    assert "never moves the time range" not in note
    assert "the time range does not move" in note
    assert ("Reaching `page_limit`, the %d-page ceiling or the paging time limit is a `WARNING` and the run "
            "succeeds: the time range moves on" % paginationcore.MAX_PAGES_PER_RUN) in note
    assert ("A run also stops asking for pages once it has run for %d times `interval`, but not under %d seconds "
            "and not over %d seconds" % (paginationcore.RUN_TIME_INTERVALS, paginationcore.MIN_RUN_PAGING_SECONDS,
                                         paginationcore.MAX_RUN_PAGING_SECONDS)) in paging
    assert "the %d-second paging limit per run" % paginationcore.MIN_RUN_PAGING_SECONDS in paging


def test_the_spec_and_discover_section_name_the_paging_time_limit():
    spec = " ".join((APP / "README" / "inputs.conf.spec").read_text(encoding="utf-8").replace("* ", "").split())
    assert ("once it has run for %d times interval (at least %d, at most %d seconds)" % (
        paginationcore.RUN_TIME_INTERVALS, paginationcore.MIN_RUN_PAGING_SECONDS,
        paginationcore.MAX_RUN_PAGING_SECONDS)) in spec
    discover = " ".join(section("Discover").split())
    assert "once it has passed, each later item collects its first page only" in discover


def _spec_stanzas():
    """``{setting: text}`` of inputs.conf.spec, each entry's lines joined."""
    spec = (APP / "README" / "inputs.conf.spec").read_text(encoding="utf-8")
    found = {}
    for block in re.split(r"\n\s*\n", spec):
        match = re.match(r"(?:#[^\n]*\n)*(\w+) = ", block)
        if match:
            found[match.group(1)] = " ".join(block.replace("* ", "").split())
    return found


def test_discover_paging_settings_say_their_real_default_not_the_collect_one():
    # #267: the spec said "Default: as pagination_type" for every one, but discover never reads the
    # collect settings, so an administrator expected discover to page and got one page.
    stanzas = _spec_stanzas()
    names = sorted(n for n in stanzas if n.startswith("discover_")
                   and n[len("discover_"):] in paginationcore.SETTING_NAMES)
    assert names == sorted("discover_" + n for n in paginationcore.SETTING_NAMES)
    for name in names:
        assert "Default: as " not in stanzas[name], name

    def default(kind, **raw):
        raw = {"discover_" + key: value for key, value in raw.items()}
        return paginationcore.parse_pagination(dict(raw, discover_pagination_type=kind), "discover_")

    def text(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        return "blank" if value in ("", None) else str(value)

    # Every collect setting set, no discover one: discover still does not page.
    collect = {"pagination_type": "response_body", "response_attribute": "meta.next",
               "page_limit": "7", "next_relation": "prev", "offset_field": "o"}
    assert paginationcore.parse_pagination(collect, "discover_").type == "none"
    assert "Default: none" in stanzas["discover_pagination_type"]
    # The block comment names the collect setting by its real name: there is no collect_ prefix.
    spec = (APP / "README" / "inputs.conf.spec").read_text(encoding="utf-8")
    assert "collect_ twin" not in spec

    link = default("rfc5988")
    offset, page = default("offset_limit"), default("page_size")
    zero_offset = default("offset_limit", zero_based_index="true")
    zero_page = default("page_size", zero_based_index="true")
    expected = {
        "page_limit": offset.page_limit, "stop_on_empty_results": offset.stop_on_empty,
        "next_relation": link.next_relation, "current_relation": link.current_relation,
        "offset_field": offset.offset_field, "limit_field": offset.limit_field,
        "starting_offset": offset.starting_offset, "record_limit": offset.record_limit,
        "total_record_field": offset.total_record_field, "zero_based_index": offset.zero_based_index,
        "page_field": page.page_field, "size_field": page.size_field,
        "starting_page": page.starting_page, "total_page_field": page.total_page_field,
    }
    for setting, value in expected.items():
        assert re.search(r"Default: %s[.,]" % re.escape(text(value)), stanzas["discover_" + setting]), setting
    assert "0 when discover_zero_based_index is true" in stanzas["discover_starting_offset"]
    assert "0 when discover_zero_based_index is true" in stanzas["discover_starting_page"]
    assert zero_offset.starting_offset == 0 and zero_page.starting_page == 0

    # The response_body settings: blank attribute refused, blank parameter and expression.
    assert "Default: blank" in stanzas["discover_next_parameter"]
    assert "Default: blank." in stanzas["discover_last_page_expression"]
    assert default("response_body", response_attribute="a.b").condition is None
    assert "Default: blank, which is refused for response_body and response_header" \
        in stanzas["discover_response_attribute"]
    for kind in ("response_body", "response_header"):
        with pytest.raises(paginationcore.SettingError) as caught:
            default(kind)
        assert caught.value.setting == "discover_response_attribute"


# ------------------------------------------------------------- HMAC key encoding

def test_the_readme_and_the_spec_name_exactly_the_hmac_key_encodings():
    words = [word for word, _ in auth_core.HMAC_KEY_ENCODINGS]
    spec = (APP / "README" / "restcollector_accounts.conf.spec").read_text(encoding="utf-8")
    listed = re.findall(r"^hmac_key_encoding = (.+)$", spec, flags=re.M)
    assert [line.split(" | ") for line in listed] == [words]
    rows = [line for line in README.splitlines() if line.startswith("| `hmac_key_encoding` |")]
    assert len(rows) == 1
    assert re.findall(r"`([a-z0-9]+)`", rows[0].split("|")[2]) == words


# ------------------------------------------------------------- Configure as JSON

def test_the_readme_names_the_defaults_the_json_view_lists():
    """The page builds its list from the settings file; the README types it out."""
    part = README.split("#### Configure as JSON\n", 1)[1].split("\n**Configuration**", 1)[0]
    bullet = [b for b in part.split("\n* ") if b.startswith("Above the text area")]
    assert len(bullet) == 1
    listed = bullet[0].split("The form's other two lists")[0]
    choices = [name for name in schema.names() if schema.setting(name)["kind"] == "choice"]
    named = re.findall(r"`([a-z_]+)`\s+`([a-z0-9_]+)`", listed)
    assert named == [(name, schema.default(name)) for name in choices if schema.default(name)]
    assert [name for name in choices if not schema.default(name)] == ["discover_verb", "collect_verb"]


def test_the_readme_says_what_hiding_every_value_still_shows():
    text = " ".join(README.split())
    start = text.index("**Hide every value.**")
    said = text[start:text.index("**Who may use it.**", start)]
    assert "**Still shown:** field, parameter and header names, so an API that uses a secret as a name shows it" in said
    for header in testruncore.ALLOWED_HEADERS:
        assert "`%s`" % header.title() in said


def test_the_readme_says_a_name_written_with_a_space_is_hidden_and_what_stays_shown():
    text = " ".join(README.split())
    assert ("so do one or more spaces or tabs between the two words of `api_key` or `private_key`, as in "
            "`API key`") in text
    # What the paragraph says of each of its examples is what a test run does with it.
    nothing = testruncore.auth_core.Redactor()
    mask = testruncore.MASK
    for given, shown in (("RapidAPI key: abc", "RapidAPI key: " + mask), ("API key id: abc", "API key id: abc"),
                         ('{"API key id": "abc"}', '{"API key id": "%s"}' % mask),
                         ("API\nkey: abc", "API\nkey: abc"), ("Access key: abc", "Access key: abc"),
                         ("Private key: abc", "Private key: " + mask),
                         ("see the docs for the API key: it is on page 2", "see the docs for the API key: " + mask),
                         ('<api key="abc"/>', '<api key="%s"/>' % mask),
                         ("password: abc, API key: def", "password: " + mask)):
        assert testruncore.mask_text(given, nothing) == shown, given
    for link in ("?API+key=abc", "?API%20key=abc"):
        assert testruncore.mask_url("https://h.example/x" + link, nothing) == \
            "https://h.example/x" + link.replace("abc", mask)


def test_the_readme_says_a_name_is_hidden_as_markdown_writes_it():
    mask = testruncore.MASK
    assert ("with a backslash before its `_` or `-`: `private\\_key: abc` is shown as `private\\_key: %s`" % mask
            in " ".join(README.split()))
    nothing = testruncore.auth_core.Redactor()
    for mark in "_-":
        for name in ("private", "api", "x\\_api"):
            text = "%s\\%skey: abc" % (name, mark)
            assert testruncore.mask_text(text, nothing) == text.replace("abc", mask)
            assert json.loads(testruncore.mask_text(json.dumps({"note": text}), nothing)) == {
                "note": text.replace("abc", mask)}


def test_the_readme_lists_every_name_a_test_run_hides_a_field_by():
    text = " ".join(README.split())
    start = text.index("3. A field of a JSON or form-encoded body")
    listed = text[start:text.index("(a `-` reads as `_`", start)]
    assert re.findall(r"`([a-z_]+)`", listed) == list(testruncore.SENSITIVE_PARTS)
    assert testruncore.mask_text('{"private_key_id": "abc"}', testruncore.auth_core.Redactor()) == \
        '{"private_key_id": "%s"}' % testruncore.MASK


def test_the_readme_says_how_a_private_key_block_is_hidden():
    text = " ".join(README.split())
    for claim in (
            "a private key block is one `********` whatever name it stands under, or none",
            "from its `-----BEGIN PRIVATE KEY-----` line to the next `END` line of a private key, both lines included",
            "So are the `RSA`, `EC`, `ENCRYPTED` and `OPENSSH PRIVATE KEY` blocks, the `PGP PRIVATE KEY BLOCK` and "
            "ssh.com's `---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----`",
            "Where a JSON list holds one line of the key in each item, each of those items is `********`",
            "Certificates and public keys are shown.",
            "all behind the `BEGIN` line is hidden to the end of the text",
            "outside a text that is whole JSON, when a value holds nothing behind the `BEGIN` line",
            "A form field that holds percent-encoded JSON is hidden to the end of the field.",
            "every text item behind one that ends in the `BEGIN` line is `********`, up to the first item that is "
            "not text",
            "or, in JSON, each in a field or an object of its own",
            "URLs, headers and messages are not searched for key blocks."):
        assert claim in text, claim
    nothing = testruncore.auth_core.Redactor()
    mask = testruncore.MASK
    form = "application/x-www-form-urlencoded"

    def block(label="PRIVATE KEY", end=True, dashes="-----", gap=""):
        # Put together here: no file holds a block for secret scanning to flag.
        lines = ["%s%sBEGIN %s%s%s" % (dashes, gap, label, gap, dashes), "MIIEv1"]
        if end:
            lines.append("%s%sEND %s%s%s" % (dashes, gap, label, gap, dashes))
        return "\n".join(lines)

    # One mask under any name or none, the marker lines with it.
    for label in ("PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "ENCRYPTED PRIVATE KEY",
                  "OPENSSH PRIVATE KEY", "PGP PRIVATE KEY BLOCK"):
        assert testruncore.mask_text("a %s b" % block(label), nothing) == "a %s b" % mask
    assert testruncore.mask_text(block("SSH2 ENCRYPTED PRIVATE KEY", dashes="----", gap=" "), nothing) == mask
    assert testruncore.mask_text("pem=" + block(), nothing) == "pem=" + mask
    # Line breaks in a JSON string, an XML element, a percent-encoded form, a list of lines.
    assert testruncore.mask_text(json.dumps({"k": block(), "id": 5}), nothing) == '{"k": "%s", "id": 5}' % mask
    assert testruncore.mask_text("<k>%s</k>" % block(), nothing) == "<k>%s</k>" % mask
    assert testruncore.mask_text(urllib.parse.urlencode({"k": block(), "id": 5}), nothing, form) == "k=%s&id=5" % mask
    assert json.loads(testruncore.mask_text(json.dumps(block().split("\n") + ["x"]), nothing)) == [mask] * 3 + ["x"]
    for label in ("CERTIFICATE", "PUBLIC KEY"):
        shown = "-----BEGIN %s-----\nMIIB\n-----END %s-----" % (label, label)
        assert testruncore.mask_text(shown, nothing) == shown
    # No END line.
    cut = block(end=False)
    assert testruncore.mask_text(cut + "\nid=5", nothing) == mask
    assert testruncore.mask_text(json.dumps({"k": cut, "id": 5}), nothing) == '{"k": "%s", "id": 5}' % mask
    assert testruncore.mask_text("<k>%s</k><id>5</id>" % cut, nothing) == "<k>%s</k><id>5</id>" % mask
    assert testruncore.mask_text(urllib.parse.urlencode({"k": cut, "id": 5}), nothing, form) == "k=%s&id=5" % mask
    # A value that is only the BEGIN line: what follows may be the key, unless the text is whole JSON.
    begin = cut.split("\n")[0]
    assert testruncore.mask_text("<k>%s</k><id>5</id>" % begin, nothing) == "<k>%s" % mask
    assert testruncore.mask_text(urllib.parse.urlencode({"k": begin, "id": 5}), nothing, form) == "k=%s" % mask
    assert testruncore.mask_text('{"k": "%s", "id": 5,}' % begin, nothing) == '{"k": "%s' % mask
    assert testruncore.mask_text(json.dumps({"k": begin, "id": 5}), nothing) == '{"k": "%s", "id": 5}' % mask
    packed = urllib.parse.urlencode({"k": json.dumps({"a": cut, "b": "c"}), "id": 5})
    assert testruncore.mask_text(packed, nothing, form).endswith(mask + "&id=5")
    assert "%22b%22" not in testruncore.mask_text(packed, nothing, form)
    assert json.loads(testruncore.mask_text(json.dumps(cut.split("\n") + ["x", 1, "y"]), nothing)) == \
        [mask] * 3 + [1, "y"]
    # Not found.
    encoded = base64.b64encode(block().encode()).decode()
    assert testruncore.mask_text(encoded, nothing) == encoded
    for shown in ("PuTTY-User-Key-File-3: ssh-rsa\nPrivate-Lines: 1\nMIIEv1", '{"kty": "RSA", "d": "MIIEv1"}'):
        assert testruncore.mask_text(shown, nothing) == shown
    for apart in ({"1": "MIIEv1"}, [{"line": "MIIEv1"}]):
        given = json.dumps([{"0": begin}, apart])
        assert "MIIEv1" in testruncore.mask_text(given, nothing)
        assert "MIIEv1" not in testruncore.hide_text(given, nothing)
    # URLs, headers and messages are not searched; "Hide every value" is one mask.
    url = "https://h.example/p?k=" + urllib.parse.quote_plus(block())
    assert testruncore.mask_url(url, nothing) == url
    assert testruncore.hide_text(block(), nothing, "text/plain") == mask


def test_a_key_with_a_dot_in_its_name_is_explained_where_it_is_typed():
    settings = section("Settings")
    assert "`@odata.nextLink`" in settings and "`meta.@odata.count`" in settings
    assert "cannot name a key with a dot" in " ".join(settings.split())
    assert "response_attribute = @odata.nextLink" in section("Pagination")
    assert "`nextLink=<value>`" in section("Pagination")
    assert "a key with a dot in its name cannot be named" in " ".join(section("Templates and conditions").split())
    assert "@odata.nextLink" in (APP / "README" / "inputs.conf.spec").read_text(encoding="utf-8")
    for setting in ("response_attribute", "discover_response_attribute"):
        assert "@odata.nextLink" in schema.setting(setting)["help"]
    for setting in ("data_field", "discover_data_field"):
        assert "a key with a dot in its name" in schema.setting(setting)["help"]


def test_the_readme_spec_and_help_say_which_order_greatest_and_least_need():
    """#516: a failed run saves such a key only for records that came in that order."""
    readme = " ".join(README.split())
    spec = " ".join((APP / "README" / "inputs.conf.spec").read_text(encoding="utf-8").replace("\n*", "\n").split())
    assert "the smallest (oldest) first for `greatest`, the largest first for `least`" in readme
    for text in (spec, schema.setting("state_merge_expression")["help"]):
        assert "greatest needs an API that lists the smallest (oldest) value first and least one that " \
               "lists the largest first" in text
    for said in ("**What a failed run does not save.**", "The example below asks for `order=asc`",
                 "the records read before it do not show that the API lists the smallest value first",
                 "one line per key, with the number of items when there is more than one"):
        assert said in readme


def test_the_readme_quotes_what_the_inputs_page_says_of_a_run_that_stopped_early():
    def stop(at, certain=True):
        return paginationcore.Stop("", True, at, certain)

    flat = " ".join(README.split())
    page, ceiling = stop("page_limit"), stop("the %d-page ceiling per run" % paginationcore.MAX_PAGES_PER_RUN)
    limit = stop("the %d-second paging limit per run" % paginationcore.MIN_RUN_PAGING_SECONDS)
    for text in (
            paginationcore.incomplete_text([page]),
            paginationcore.incomplete_text([ceiling]),
            paginationcore.incomplete_text([limit]),
            paginationcore.incomplete_text([stop("a repeated next-page value", False)]),
            paginationcore.incomplete_text([page] * 3, 12),
            paginationcore.incomplete_text(discover=stop("discover_page_limit"))):
        assert "`%s`" % text in flat, text
    both = paginationcore.incomplete_text([page, limit], 2)
    assert "`... %s`" % both[both.index("stopped"):] in flat, both


def test_the_readme_limits_which_saved_value_reaches_the_pages_left_at_a_limit():
    # The behaviour itself: test_pages_left_at_page_limit_are_reached_later_only_from_a_saved_value_oldest_first.
    flat = " ".join(README.split())
    for said in ("for what comes after a saved value read from the records themselves",
                 "has the same value as that last one is skipped",
                 "The default saved value, `latestTime`, does not reach those pages: it is the end of the run",
                 "The default `latestTime` is not such a value"):
        assert said in flat, said


def test_the_readme_quotes_the_note_of_a_first_response_with_nothing_at_the_attribute():
    limits = rc.Limits(2)
    limits.absent("collect_url", "response_attribute")
    assert '"%s"' % limits.hints[0] in " ".join(section("Test run").split())


def test_the_readme_quotes_the_notes_of_records_against_a_keys_order():
    said = " ".join(section("Test run").split())
    order = statecore.order_note("newest", "greatest", {"number"})
    text = statecore.order_note("newest", "greatest", {"text"})[len(order) + 1:]
    for quoted in (order, text, statecore.order_note("newest", "greatest", {"mixed"})):
        assert '"%s"' % quoted in said, quoted
