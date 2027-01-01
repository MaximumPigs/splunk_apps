"""Two tables that look for a secret where it must not show.

1. Every account type x every chain of one or two encoding filters: the server echoes every
   spelling of every secret and token of the run, and the test run's answer, the indexed events
   and restcollector.log must show the mask for each. A new type in ``core.AUTH_TYPES`` fails
   here by name until it has a row; a new filter in ``template_core.ENCODING_FILTERS`` joins the
   chains by itself.
2. Fields hidden by their name (the test run only): every name x container x way of writing the
   value. The cases that do show are listed with their reason, and each is asserted to show, so
   the list stays true.

Each output is first seen to carry the value with the mask taken out.
"""
import base64
import html
import html.entities
import itertools
import json
import re
import urllib.parse
import xml.etree.ElementTree as ElementTree
from xml.sax import saxutils

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_template_core as template_core
import restcollector_testrun as tr
import restcollector_testruncore as tc
import restcollector_sa_testkeys as keys
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    NOW, FakeTime, FakeWriter, Reply, Transport, env, log_text, reply_json)

MASK = tc.MASK
API = "https://api.example.test/records"
ITEMS = "https://api.example.test/items"
IDP = "https://idp.example.test/token"

# ASCII that needs escaping in a URL, JSON and a form; the basic password and the HMAC key add a
# character of two bytes. A token a header carries cannot hold one.
PASSWORD = "Pw w/+=&\"q\\z-Zq81 \u00e9"
API_TOKEN = "Tk w/+=&\"q\\z-Zq81xT"
CLIENT_SECRET = "Cs w/+=&\"q\\z-Zq81cS"
STORED_REFRESH = "Rt w/+=&\"q\\z-Zq81rT"
NEW_REFRESH = "Nr w/+=&\"q\\z-Zq81nR"
ACCESS = "Ac w/+=&\"q\\z-Zq81aC"
SESSION = "Se w/+=&\"q\\z-Zq81sE"
NAMED = "Nm w/+=&\"q\\z-Zq81nM"
HMAC_KEY = "Hk w/+=&\"q\\z-Zq81hK \u00e9"
HMAC_STORED = base64.b64encode(HMAC_KEY.encode()).decode()


class Row:
    """One account type. ``account`` and ``stored``: its settings and secrets. ``root``: what the
    collector sends through the chain. ``echoed``: every secret and token the server could know.
    ``sign_in``: the answers before the collector's own requests."""

    def __init__(self, account, stored, root, sent, echoed, sign_in=lambda: []):
        self.account, self.stored, self.root, self.sent = account, stored, root, sent
        self.echoed, self.sign_in = echoed, sign_in


def token_answer(access, refresh=None):
    body = {"access_token": access, "token_type": "Bearer", "expires_in": 3599}
    if refresh:
        body["refresh_token"] = refresh
    return reply_json(body)


ROWS = {
    "basic": Row({"username": "alice"}, {"password": PASSWORD}, "secret:password", PASSWORD,
                 [PASSWORD, "alice:" + PASSWORD]),
    "token": Row({}, {"api_token": API_TOKEN}, "token", API_TOKEN, [API_TOKEN]),
    "login": Row({"username": "alice", "login_url": IDP, "token_attribute": "session"},
                 {"password": PASSWORD}, "token", SESSION, [PASSWORD, SESSION],
                 lambda: [reply_json({"session": SESSION})]),
    "oauth": Row({"login_url": IDP, "client_authentication": "basic", "client_id": "cid-1",
                  "auth_request_params": '[{"name": "grant_type", "value": "client_credentials"}]',
                  "refresh_grant_params": '[{"name": "grant_type", "value": "refresh_token"}]',
                  "rotate_refresh_token": "true"},
                 {"client_secret": CLIENT_SECRET, "refresh_token": STORED_REFRESH}, "token", ACCESS,
                 [CLIENT_SECRET, STORED_REFRESH, ACCESS, NEW_REFRESH],
                 lambda: [token_answer(ACCESS, NEW_REFRESH)]),
    "google_service_account": Row(
        {"scopes": "https://www.googleapis.com/auth/admin.directory.user.readonly"},
        {"service_account_key": json.dumps(keys.key_file(2048), separators=(",", ":"))}, "token",
        ACCESS, [ACCESS], lambda: [token_answer(ACCESS)]),
    # The key only signs: a named secret goes through the chain, and the server echoes both.
    "hmac": Row({"hmac_key_encoding": "base64"}, {"hmac_key": HMAC_STORED, "apikey": NAMED},
                "secret:apikey", NAMED, [HMAC_STORED, HMAC_KEY, NAMED]),
}

CHAINS = [chain for length in (1, 2)
          for chain in itertools.product(template_core.ENCODING_FILTERS, repeat=length)]


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def base64_spellings(text):
    """The base64 of ``text`` as encoders write it: either alphabet, with padding and without."""
    url_safe = base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")
    return [b64(text), b64(text).rstrip("="), url_safe, url_safe.rstrip("=")]


def lower_escapes(text):
    return re.sub("%[0-9A-F]{2}", lambda found: found.group().lower(), text)


def element_text(value):
    """An element's text by a writer that keeps to ASCII, so a letter such as an e acute is ``&#233;``."""
    element = ElementTree.Element("n")
    element.text = value
    return ElementTree.tostring(element).decode("ascii")[len("<n>"):-len("</n>")]


def refer(pattern, how):
    """A writer that gives every character ``pattern`` finds as the reference ``how`` makes of its number."""
    return lambda value: re.sub(pattern, lambda found: how(ord(found.group())), value)


MARKUP = "[&<>\"']"
# How servers write a value into XML or HTML: they differ in the quotes, >, the letters outside ASCII
# and the form of a reference, and some escape more than XML asks for.
XML_WRITERS = {
    "text": saxutils.escape,
    "ASCII text": element_text,
    "only & and <": lambda value: value.replace("&", "&amp;").replace("<", "&lt;"),
    "attribute": lambda value: saxutils.escape(value, {'"': "&quot;"}),
    "HTML": html.escape,
    "named references": lambda value: saxutils.escape(value, {'"': "&quot;", "'": "&apos;"}),
    "decimal references": lambda value: saxutils.escape(value, {'"': "&#34;", "'": "&#39;"}),
    "a zero before the number": refer(MARKUP, "&#%03d;".__mod__),
    "hex references": refer(MARKUP + "|[^\0-\x7f]", "&#x%X;".__mod__),
    "hex references in lower case": refer(MARKUP + "|[^\0-\x7f]", "&#x%x;".__mod__),
    "hex references with X and zeros": refer(MARKUP + "|[^\0-\x7f]", "&#X%04X;".__mod__),
    "named letters": refer("[&<>\"]|[^\0-\x7f]", lambda number: "&%s;" % html.entities.codepoint2name[number]),
    "every mark": refer("[^A-Za-z0-9 ]", "&#x%X;".__mod__),
}


def spellings(value):
    """Every way an answer could write ``value``."""
    hexed = value.encode("utf-8").hex()
    encoded = base64_spellings(value) + [twice for once in base64_spellings(value) for twice in base64_spellings(once)]
    percent = [urllib.parse.quote(one, safe="") for one in [value] + encoded] + [urllib.parse.quote_plus(value)]
    return ([value, hexed, hexed.upper()] + encoded + percent
            + [lower_escapes(p) for p in percent] + [write(value) for write in XML_WRITERS.values()])


def through(chain, value):
    """``value`` as the chain sends it."""
    for name in chain:
        value = template_core._Filter(name, None, 0).apply(value)  # pylint: disable=protected-access
    return value


def chunks(items, limit=700):
    """``items`` in runs short enough that neither a record nor a header value is cut."""
    out, size = [[]], 0
    for item in items:
        if out[-1] and size + len(item) > limit:
            out.append([])
            size = 0
        out[-1].append(item)
        size += len(item) + 8
    return out


class Case:
    """One account type and one chain: its settings, its echo and the three outputs."""

    def __init__(self, kind, chain):
        self.row = row = ROWS[kind]
        self.account = dict({"authentication": kind}, **row.account)
        placeholder = "${%s|%s}" % (row.root, "|".join(chain))
        if kind == "login":
            self.account["login_body"] = json.dumps({"u": "${username}", "p": "${password|%s}" % "|".join(chain)})
        self.params = {"collect_url": API, "interval": "60", "account": "orders", "retry_type": "disabled",
                       "collect_method": "post_with_body", "collect_body": json.dumps({"c": placeholder}),
                       "collect_params": json.dumps([{"name": "c", "value": placeholder}])}
        self.sent = through(chain, row.sent)
        values = list(row.echoed) + [self.sent]
        if kind == "login":
            values.append(through(chain, PASSWORD))
        # One of each, in a fixed order.
        self.spellings = list(dict.fromkeys(s for value in values for s in spellings(value)))

    def read_account(self, name):
        return dict(self.account) if name == "orders" else None

    def echo(self):
        """A record and a response header for every spelling."""
        body = json.dumps([{"e": chunk} for chunk in chunks(self.spellings)]).encode()
        ascii_only = [s for s in self.spellings if s.isascii()]
        headers = {"X-Echo-%d" % n: " | ".join(chunk) for n, chunk in enumerate(chunks(ascii_only))}
        return Reply(body, headers=headers)

    def safe_headers(self):
        return ", ".join(["Authorization"] + ["X-Echo-%d" % n for n in range(len(chunks(
            [s for s in self.spellings if s.isascii()])))])

    def test_run(self, answers, params):
        fake = FakeTime()
        stored = dict(self.row.stored)
        return tr.run_test("restcollector://swept", params, None, None, self.read_account, stored.get,
                           lambda: sorted(stored), stored.__setitem__, lambda: None, None,
                           opener=Transport(*answers), clock=fake.clock, wall=fake.wall, now=NOW,
                           sleep=fake.wait)

    def real_run(self, env, answers, params):
        fake = FakeTime()
        stored = dict(self.row.stored)
        writer = FakeWriter()
        transport = Transport(*answers)
        ok = rc.collect("restcollector://swept", params, env["checkpoints"], writer, opener=transport,
                        now=NOW, flush=lambda: None, read_secret=stored.get, read_account=self.read_account,
                        clock=fake.clock, wall=fake.wall, stop=fake, write_secret=stored.__setitem__)
        assert not transport.answers, "not every scripted answer was asked for"
        return ok, writer


def strings(value):
    """Every string of a JSON-ready value, a record's own JSON read too."""
    if isinstance(value, dict):
        return [s for key, item in value.items() for s in strings(key) + strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in strings(item)]
    if not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except ValueError:
        return [value]
    return [value] + strings(parsed) if isinstance(parsed, (dict, list)) else [value]


def shown_spellings(found, spelled):
    return [s for s in spelled if any(s in text for text in found)]


def echo_answer(case):
    params = dict(case.params, safe_headers=case.safe_headers())
    result = case.test_run(case.row.sign_in() + [case.echo()], params)
    assert result["ok"], result["message"]
    return result


def echo_events(env, case):
    params = dict(case.params, safe_headers=case.safe_headers(), capture_response_headers="true")
    ok, writer = case.real_run(env, case.row.sign_in() + [case.echo()], params)
    assert ok, log_text(env)
    return [json.loads(event.data) for event in writer.events], [event.data for event in writer.events]


def label(value):
    """A discovered id as a failure line names it."""
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in value)[:64]


def failed_items(case, ids):
    """The answers and settings of a run whose discover lists ``ids`` and whose every item fails."""
    answers = case.row.sign_in() + [reply_json(ids)] + [Reply(b"x", status=500) for _ in ids]
    return answers, dict(case.params, discover_type="http_request", discover_url=ITEMS)


def log_labels(env, case):
    """``[(id, what the log shows for it)]`` of every spelling given as a failed item's id."""
    found = []
    for start in range(0, len(case.spellings), rc.MAX_LISTED_FAILURES):
        ids = case.spellings[start:start + rc.MAX_LISTED_FAILURES]
        before = len(log_text(env))
        ok, _ = case.real_run(env, *failed_items(case, ids))
        assert not ok
        shown = re.findall(r"item \d+ of \d+ \(id (.*)\): failed: ", log_text(env)[before:])
        assert len(shown) == len(ids), log_text(env)[before:]
        found.extend(zip(ids, shown))
    return found


def answer_labels(case):
    """The three longest spellings as failed items of a test run, as its messages show them."""
    ids = sorted(case.spellings, key=len, reverse=True)[:tc.MAX_ITEMS]
    result = case.test_run(*failed_items(case, ids))
    shown = [found for line in result["messages"]
             for found in re.findall(r"item \d+ of \d+ \(id (.*)\): failed: ", line)]
    assert len(shown) == len(ids), result
    return ids, shown, result


def check_every_output(env, case, mask_on):
    spelled = case.spellings
    result = echo_answer(case)
    records, raw_events = echo_events(env, case)
    labels = log_labels(env, case)
    ids, in_answer, failed = answer_labels(case)
    if not mask_on:
        # Each output carries each spelling, or the rest of this test would prove nothing.
        assert shown_spellings(strings(result["records"]), spelled) == spelled
        assert shown_spellings(strings(records), spelled) == spelled
        assert [shown for _, shown in labels] == [label(value) for value, _ in labels]
        assert in_answer == [label(value) for value in ids]
        return
    for output, found in (("the test-run answer", strings(result) + [json.dumps(result, ensure_ascii=False)]),
                          ("the test-run answer of failed items", strings(failed)),
                          ("the events", raw_events + strings(records))):
        assert shown_spellings(found, spelled) == [], output
    # Whole, not in part: what stood for an echo is the mask and nothing else.
    assert {text for r in result["records"] for text in json.loads(r["text"])["e"]} == {MASK}
    assert {text for r in records for text in r["e"]} == {MASK}
    headers = [value for r in records for name, value in r["response_headers"].items() if name.startswith("x-echo-")]
    assert headers and {part for value in headers for part in value.split(" | ")} == {MASK}
    assert [(value, shown) for value, shown in labels if shown != MASK] == []
    assert in_answer == [MASK] * len(ids)


@pytest.mark.parametrize("chain", CHAINS, ids="|".join)
@pytest.mark.parametrize("kind", sorted(set(core.AUTH_TYPES) - {"none"}))
def test_no_spelling_of_a_secret_is_in_an_answer_an_event_or_the_log(env, kind, chain):
    assert kind in ROWS, "the account type %s has no row in ROWS: add one, so its secrets are swept" % kind
    case = Case(kind, chain)
    check_every_output(env, case, mask_on=True)


@pytest.mark.parametrize("kind", sorted(ROWS))
def test_the_sweep_carries_every_spelling_when_the_redactor_masks_nothing(env, monkeypatch, kind):
    monkeypatch.setattr(auth_core.Redactor, "redact", lambda self, text: text)
    # The input's own redactor too: another test that patched it leaves the method on the object.
    monkeypatch.setitem(rc.redactor.__dict__, "redact", lambda text: text)
    # Two filters, so the chain's own output differs from the secret; which two does not matter here.
    check_every_output(env, Case(kind, ("base64", "urlencode")), mask_on=False)


@pytest.mark.parametrize("writer", sorted(XML_WRITERS))
@pytest.mark.parametrize("within", ["", "XML"])
def test_a_secret_an_xml_answer_holds_is_masked_as_xml_writes_it(env, monkeypatch, writer, within):
    # Every character a writer may escape; the note's name says nothing, so only the value hides it.
    secret = "Zq81&a<b>c\"d'\u00e9-end"
    monkeypatch.setitem(ROWS, "basic", Row({"username": "alice"}, {"password": secret}, "secret:password",
                                           secret, [secret]))
    case = Case("basic", ("base64",))
    written = XML_WRITERS[writer](secret)
    if within:  # a document held in an element of another, as a SOAP answer holds one
        written = saxutils.escape(written)
    text = '<r a="1"><note>%s</note><id>5</id></r>' % written
    hidden = '<r a="1"><note>%s</note><id>5</id></r>' % MASK
    result = case.test_run([Reply(text.encode(), content_type="text/xml")], case.params)
    ok, writer_ = case.real_run(env, [Reply(text.encode(), content_type="text/xml")], case.params)
    assert ok and result["ok"]
    assert [r["text"] for r in result["records"]] == [hidden]
    assert [event.data for event in writer_.events] == [hidden]


def go_json(value):
    """A JSON string's text as a writer that escapes for HTML gives it."""
    return json.dumps(value)[1:-1].replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


JSON_WRITERS = {
    "plain": lambda value: json.dumps(value)[1:-1],
    "UTF-8": lambda value: json.dumps(value, ensure_ascii=False)[1:-1],
    "escaped for HTML": go_json,
    "escaped slashes": lambda value: json.dumps(value)[1:-1].replace("/", "\\/"),
}


@pytest.mark.parametrize("held", ["in a string", "as text"])
@pytest.mark.parametrize("writer", sorted(JSON_WRITERS))
def test_a_secret_in_json_that_is_a_string_or_plain_text_is_masked(env, monkeypatch, writer, held):
    # An API that answers with the body it was sent holds it as one string: escaped twice in the event.
    secret = "Zq81&/<b>\"q\\z'\u00e9-end"
    monkeypatch.setitem(ROWS, "basic", Row({"username": "alice"}, {"password": secret}, "secret:password",
                                           secret, [secret]))
    case = Case("basic", ("base64",))
    document = '{"n":"%s"}'
    body, hidden = document % JSON_WRITERS[writer](secret), document % MASK
    kind = "text/plain"
    if held == "in a string":
        body, hidden, kind = json.dumps({"data": body}), json.dumps({"data": hidden}, separators=(",", ":")), "application/json"
    else:
        body, hidden = "sent: " + body, "sent: " + hidden
    result = case.test_run([Reply(body.encode(), content_type=kind)], case.params)
    ok, writer_ = case.real_run(env, [Reply(body.encode(), content_type=kind)], case.params)
    assert ok and result["ok"]
    assert [event.data for event in writer_.events] == [hidden]
    assert [r["text"].replace('": "', '":"') for r in result["records"]] == [hidden]


# ------------------------------------------- base64 wherever it stands, however it is written

STANDS = {
    "JSON": '{"k": "%s"}', "form": "a=1&k=%s&z=2", "query string": "https://h.test/p?k=%s&z=2",
    "XML text": "<r><k>%s</k></r>", "XML attribute": '<r k="%s"/>', "CDATA": "<r><![CDATA[%s]]></r>",
    "key: value": "k: %s", "key=value": "k=%s", "in a link": "see https://h.test/%s/x",
}
# way of writing -> (what stands around it, how its characters are written)
WRITTEN = {
    "plain": ("%s", str),
    "double quoted": ('"%s"', str),
    "single quoted": ("'%s'", str),
    "on its own line": ("\n  %s\n", str),
    "never closed": ('"%s', str),
    "percent-encoded": ("%s", lambda value: urllib.parse.quote(value, safe="")),
    "percent-encoded in lower case": ("%s", lambda value: lower_escapes(urllib.parse.quote(value, safe=""))),
    "character references": ("%s", lambda value: "".join("&#%d;" % ord(c) for c in value)),
    "marks as references": ("%s", refer("[^A-Za-z0-9]", "&#x%X;".__mod__)),
    "slashes escaped": ("%s", lambda value: value.replace("/", "\\/")),
}


@pytest.mark.parametrize("written", sorted(WRITTEN))
@pytest.mark.parametrize("stands", sorted(STANDS))
def test_each_base64_of_a_secret_is_masked_wherever_it_stands_however_written(stands, written):
    # Its base64 holds a /, which is a mark in a link, a =, which is one in a form, and both
    # alphabets and both paddings differ.
    secret = "Zq?>~81xYv9-ab"
    spelled = base64_spellings(secret)
    spelled += [again for once in spelled for again in base64_spellings(once)]
    redactor = auth_core.Redactor()
    redactor.add(secret)
    around, write = WRITTEN[written]
    for one in dict.fromkeys(spelled):
        text = STANDS[stands] % (around % write(one))
        assert redactor.redact(text) == STANDS[stands] % (around % MASK), text


# ------------------------------------------------- fields hidden by their name

# The two ends of every value: no container or writing changes them (references apart), so either
# one in an output means part of the value is shown.
HEAD, TAIL = "Zq81", "xYv9"
PLAIN = HEAD + TAIL


def references(text):
    return "".join("&#%d;" % ord(c) for c in text)


# way of writing -> (the value as written, the head and the tail as written)
WRITINGS = {
    "plain": (PLAIN, HEAD, TAIL),
    "double-quoted": ('"%s"' % PLAIN, HEAD, TAIL),
    "single-quoted": ("'%s'" % PLAIN, HEAD, TAIL),
    "double-quoted, text behind": ('"%s"%s' % (HEAD, TAIL), HEAD, TAIL),
    "single-quoted, text behind": ("'%s'%s" % (HEAD, TAIL), HEAD, TAIL),
    "spaced": (HEAD + " mid " + TAIL, HEAD, TAIL),
    "own line": ("\n  %s\n" % PLAIN, HEAD, TAIL),
    "starting with &": ("&" + PLAIN, HEAD, TAIL),
    "starting with ;": (";" + PLAIN, HEAD, TAIL),
    "starting with ,": ("," + PLAIN, HEAD, TAIL),
    "starting with }": ("}" + PLAIN, HEAD, TAIL),
    "starting with ]": ("]" + PLAIN, HEAD, TAIL),
    "starting with <": ("<" + PLAIN, HEAD, TAIL),
    "starting with >": (">" + PLAIN, HEAD, TAIL),
    "looks like another field": (HEAD + "&user=" + TAIL, HEAD, TAIL),
    "holding &": (HEAD + "&" + TAIL, HEAD, TAIL),
    "holding ;": (HEAD + ";" + TAIL, HEAD, TAIL),
    "holding ,": (HEAD + "," + TAIL, HEAD, TAIL),
    "holding }": (HEAD + "}" + TAIL, HEAD, TAIL),
    "holding ]": (HEAD + "]" + TAIL, HEAD, TAIL),
    "holding #": (HEAD + "#" + TAIL, HEAD, TAIL),
    "holding <": (HEAD + "<" + TAIL, HEAD, TAIL),
    "holding >": (HEAD + ">" + TAIL, HEAD, TAIL),
    "holding )": (HEAD + ")" + TAIL, HEAD, TAIL),
    "holding =": (HEAD + "=" + TAIL, HEAD, TAIL),
    "holding a double quote": (HEAD + '"' + TAIL, HEAD, TAIL),
    "holding a single quote": (HEAD + "'" + TAIL, HEAD, TAIL),
    "percent-encoded": (urllib.parse.quote(HEAD + " &;#<" + TAIL, safe=""), HEAD, TAIL),
    "as character references": (references(PLAIN), references(HEAD), references(TAIL)),
    "with &amp;": (HEAD + "&amp;" + TAIL, HEAD, TAIL),
    "cut off": (PLAIN, HEAD, TAIL),
}

def encoded(name, value, cut=False):
    """A JSON object as one parameter's value holds it, percent-encoded; ``cut``: stopping after the value."""
    document = json.dumps({name: value})[:-2] if cut else json.dumps({name: value, "id": 5})
    return urllib.parse.quote(document, safe="")


# The containers whose text is percent-encoded JSON: what they show is decoded before it is searched.
ENCODED = ("JSON in a form value", "JSON in a query string", "JSON in a link in a JSON string")

# container -> (content type, text of (name, value), the same text stopping after the value,
#               the places a test run shows such a text)
TEXTS = ("body", "record")
CONTAINERS = {
    "JSON": ("application/json", lambda n, v: json.dumps({n: v, "id": 5}),
             lambda n, v: json.dumps({n: v})[:-2], TEXTS),
    "form": ("application/x-www-form-urlencoded", lambda n, v: "a=1&%s=%s&b=2" % (n, v),
             lambda n, v: "a=1&%s=%s" % (n, v), TEXTS),
    "query string": ("", lambda n, v: "%s?a=1&%s=%s&b=2" % (API, n, v),
                     lambda n, v: "%s?a=1&%s=%s" % (API, n, v), ("url", "message")),
    "XML text": ("text/xml", lambda n, v: "<r><%s>%s</%s><id>5</id></r>" % (n, v, n),
                 lambda n, v: "<r><%s>%s" % (n, v), TEXTS),
    "XML attribute": ("text/xml", lambda n, v: '<r %s="%s" id="5"/>' % (n, v),
                      lambda n, v: '<r %s="%s' % (n, v), TEXTS),
    "CDATA": ("text/xml", lambda n, v: "<r><%s><![CDATA[%s]]></%s></r>" % (n, v, n),
              lambda n, v: "<r><%s><![CDATA[%s" % (n, v), TEXTS),
    "key: value": ("text/plain", lambda n, v: "user: bob\n%s: %s\nid: 5" % (n, v),
                   lambda n, v: "user: bob\n%s: %s" % (n, v), TEXTS),
    "key=value": ("text/plain", lambda n, v: "user=bob %s=%s id=5" % (n, v),
                  lambda n, v: "user=bob %s=%s" % (n, v), TEXTS),
    "link": ("application/json", lambda n, v: json.dumps({"next": "/items?page=2&%s=%s&b=2" % (n, v)}),
             lambda n, v: '{"next": "/items?page=2&%s=%s' % (n, v), TEXTS + ("message",)),
    # JSON as the value of a parameter, percent-encoded or written out.
    "JSON in a form value": ("application/x-www-form-urlencoded", lambda n, v: "a=1&p=%s&b=2" % encoded(n, v),
                             lambda n, v: "a=1&p=%s" % encoded(n, v, True), TEXTS),
    "JSON in a query string": ("", lambda n, v: "%s?a=1&p=%s&b=2" % (API, encoded(n, v)),
                               lambda n, v: "%s?a=1&p=%s" % (API, encoded(n, v, True)), ("url", "message")),
    "raw JSON in a query string": ("", lambda n, v: "%s?a=1&p=%s&b=2" % (API, json.dumps({n: v, "id": 5})),
                                   lambda n, v: "%s?a=1&p=%s" % (API, json.dumps({n: v})[:-2]),
                                   ("url", "message")),
    "JSON in a link in a JSON string": (
        "application/json", lambda n, v: json.dumps({"next": "/items?p=%s&b=2" % encoded(n, v)}),
        lambda n, v: '{"next": "/items?p=%s' % encoded(n, v, True), TEXTS + ("message",)),
    # A string of a JSON document that holds JSON text, or lines of a log.
    "JSON in a JSON string": ("application/json", lambda n, v: json.dumps({"p": json.dumps({n: v, "id": 5})}),
                              lambda n, v: json.dumps({"p": json.dumps({n: v})[:-2]})[:-2], TEXTS),
    "key: value in a JSON string": (
        "application/json", lambda n, v: json.dumps({"p": "user: bob\n%s: %s\nid: 5" % (n, v)}),
        lambda n, v: json.dumps({"p": "user: bob\n%s: %s" % (n, v)})[:-2], TEXTS),
    # The name in one field, attribute or element, the value in another.
    "JSON pair": ("application/json", lambda n, v: json.dumps({"name": n, "value": v, "id": 5}),
                  lambda n, v: json.dumps({"name": n, "value": v})[:-2], TEXTS),
    "JSON pair, value first": ("application/json", lambda n, v: json.dumps({"value": v, "name": n}),
                               # Cut behind the name: cut before it, a value is hidden whatever the name is.
                               lambda n, v: json.dumps({"value": v, "name": n})[:-1], TEXTS),
    "JSON pair in a JSON string": (
        "application/json", lambda n, v: json.dumps({"p": json.dumps({"name": n, "value": v, "id": 5})}),
        lambda n, v: json.dumps({"p": json.dumps({"name": n, "value": v})[:-2]})[:-2], TEXTS),
    "pair as Python prints it": ("", lambda n, v: repr({"name": n, "value": v, "id": 5}),
                                 lambda n, v: repr({"name": n, "value": v})[:-2], TEXTS),
    "tag pair": ("text/xml", lambda n, v: '<r><p name="%s" value="%s"/><id>5</id></r>' % (n, v),
                 lambda n, v: '<r><p name="%s" value="%s' % (n, v), TEXTS),
    "named element": ("text/xml", lambda n, v: '<r><e key="%s">%s</e><id>5</id></r>' % (n, v),
                      lambda n, v: '<r><e key="%s">%s' % (n, v), TEXTS),
    "two elements": ("text/xml", lambda n, v: "<r><p><name>%s</name><value>%s</value></p><id>5</id></r>" % (n, v),
                     lambda n, v: "<r><p><name>%s</name><value>%s" % (n, v), TEXTS),
}

SEPARATES = "a raw & or ; ends a field of a form, a query string or a link, as a server reads it"
SPACE_ENDS = "no URL or key=value text holds a raw space or line break: the value ends there"
FRAGMENT = "# starts a link's fragment: what follows is not the parameter's value"
NOT_IN_A_LINK = 'no link holds <, > or " unencoded: the link ends there'
ONE_LINE = "after : the value is read on its own line, so one on the next line is shown (README, What is hidden)"
LOOKS_LIKE_A_FIELD = ("in text that is neither JSON nor a form a separator before what reads as another field "
                      "ends a value: the two cannot be told apart (README, What is hidden)")
NOT_XML = "a double quote closes an attribute written in double quotes: what follows it is not XML"

# (container, way of writing) -> (the places that show the value, why that is accepted)
EXCEPTIONS = {}
SEPARATED = ("starting with &", "starting with ;", "holding &", "holding ;", "looks like another field",
             "with &amp;", "as character references")
for writing in SEPARATED:
    for container in ("query string", "link"):
        EXCEPTIONS[container, writing] = (CONTAINERS[container][3], SEPARATES)
    # Only the body is declared a form: a sample record is read as loose text.
    EXCEPTIONS["form", writing] = (("body",), SEPARATES)
EXCEPTIONS["form", "looks like another field"] = (TEXTS, SEPARATES)
# A body declared a form is split on & and ; alone, so there a space or a line break stays in the
# value; a sample record has no content type and is read as loose text.
EXCEPTIONS["form", "spaced"] = (("record",), SPACE_ENDS)
EXCEPTIONS["form", "own line"] = (("record",), SPACE_ENDS)
for writing in ("spaced", "own line"):
    # A query string is cut into its fields first, so the request's URL hides them.
    EXCEPTIONS["query string", writing] = (("message",), SPACE_ENDS)
    EXCEPTIONS["link", writing] = (CONTAINERS["link"][3], SPACE_ENDS)
    EXCEPTIONS["key=value", writing] = (TEXTS, SPACE_ENDS)
EXCEPTIONS["query string", "holding #"] = (("url", "message"), FRAGMENT)
EXCEPTIONS["link", "holding #"] = (CONTAINERS["link"][3], FRAGMENT)
# Only in a message: the URL of a request is cut into its fields first, so there the value is whole.
for writing in ("starting with <", "starting with >", "holding <", "holding >", "holding a double quote"):
    EXCEPTIONS["link", writing] = (CONTAINERS["link"][3], NOT_IN_A_LINK)
    EXCEPTIONS["query string", writing] = (("message",), NOT_IN_A_LINK)
EXCEPTIONS["key: value", "own line"] = (TEXTS, ONE_LINE)
EXCEPTIONS["key: value in a JSON string", "own line"] = (TEXTS, ONE_LINE)
for container in ("key: value", "key=value", "key: value in a JSON string"):
    EXCEPTIONS[container, "looks like another field"] = (TEXTS, LOOKS_LIKE_A_FIELD)
for writing in ("double-quoted", "double-quoted, text behind"):
    EXCEPTIONS["tag pair", writing] = (TEXTS, NOT_XML)
EXCEPTIONS["tag pair", "holding a double quote"] = (TEXTS, NOT_XML)
for container in ("query string", "link"):
    EXCEPTIONS[container, "double-quoted, text behind"] = (("message",), NOT_IN_A_LINK)


def shown_in(place, text, content_type):
    """``text`` as the answer of a test run shows it at ``place``."""
    exchange = tc.Exchange("collect_url", None, 1, 0, "POST",
                           text if place == "url" else API,
                           [("Content-Type", content_type)] if place == "body" else [],
                           text.encode() if place == "body" else None)
    if place == "message" and text.startswith("{") and text.endswith("}"):
        text = json.loads(text)["next"]  # a discovered item that is the link itself
    result = tc.public_result([exchange], [text] if place == "record" else [], 1,
                              [], [text] if place == "message" else [], True, "", None, None,
                              auth_core.Redactor(min_length=1), frozenset())
    if place == "url":
        return result["exchanges"][0]["request"]["url"]
    if place == "body":
        return result["exchanges"][0]["request"]["body"]
    return result["records"][0]["text"] if place == "record" else result["messages"][0]


# A listed name with a space in it, as an API's display name is. In these two containers the name is an element's,
# which holds no space.
SPACED_NAMES = ("API key", "private key")
ELEMENT_NAMED = ("XML text", "CDATA")
# As Markdown writes a name, in the containers that are a text a person may have written.
MARKDOWN_NAMES = ("private\\_key", "private\\-key", "api\\_key", "client\\_secret\\_key")
PROSE = ("key: value", "key=value", "key: value in a JSON string")


@pytest.mark.parametrize("writing", list(WRITINGS))
@pytest.mark.parametrize("container", list(CONTAINERS))
def test_a_field_hidden_by_its_name_is_hidden_however_it_is_written(monkeypatch, container, writing):
    content_type, whole, cut, places = CONTAINERS[container]
    value, head, tail = WRITINGS[writing]
    excepted, reason = EXCEPTIONS.get((container, writing), ((), ""))
    for name in (tc.SENSITIVE_PARTS + (() if container in ELEMENT_NAMED else SPACED_NAMES)
                 + (MARKDOWN_NAMES if container in PROSE else ())):
        text = (cut if writing == "cut off" else whole)(name, value)
        for place in places:
            read = urllib.parse.unquote if container in ENCODED else str
            with monkeypatch.context() as patch:
                patch.setattr(tc, "sensitive", lambda _name: False)
                unmasked = read(shown_in(place, text, content_type))
                # JSON writes a line break as \n, which leaves both ends of the value readable.
                assert head in unmasked and tail in unmasked, (name, place, unmasked)
            shown = read(shown_in(place, text, content_type))
            if place in excepted:
                assert head in shown or tail in shown, (
                    "now hidden: take %s out of EXCEPTIONS[%r, %r] (%s)" % (place, container, writing, reason))
            else:
                assert head not in shown and tail not in shown, (name, place, text, shown)


def test_every_exception_names_a_case_of_the_table():
    for (container, writing), (places, reason) in EXCEPTIONS.items():
        assert writing in WRITINGS and reason
        assert places and set(places) <= set(CONTAINERS[container][3]), (container, writing)
