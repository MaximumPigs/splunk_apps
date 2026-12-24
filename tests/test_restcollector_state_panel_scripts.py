"""The saved state panel of the Inputs page (restcollector_state_panel.js and its route in
restcollector_inputs.js), run in a JavaScript engine against the shared harness.

The endpoint's answers are built by the endpoint's own code (``statecore.handle_request`` over an
in-memory store), so the page is tested against what the server really says, not a copy of it. How
the panel looks, and how it behaves against a real splunkd, stays with ``tests/ui/restcollector`` and
``tests/live/restcollector``.
"""

import json

import pytest

import restcollector_statecore as sc
from test_restcollector_page_scripts import (  # noqa: F401
    COLLECTORS, PROXY, READ_ONLY_INPUTS, collector, collectors_answer, error, failures, node, posts, probe, run_page,
    texts)
from test_restcollector_statecore import Gateway, Runs, collector_info, put

STATE = PROXY + "state"
UNUSED_ITEM = ("Not used by a run: this item's record was kept from when discover_type was set, and without "
               "discover_type a run reads only the collector's own state.")
UNUSED_OWN = ("Not used by a run: this record was kept from before discover_type was set, and with discover_type a "
              "run reads only each discovered item's state.")
UNUSED_DELETE = " Delete it to remove it; the next run is not affected."
OWN_KEY = sc.record_key(sc.stanza_of("orders"))
OLD_KEY = sc.record_key(sc.stanza_of("orders"), '"old"')
OLD2_KEY = sc.record_key(sc.stanza_of("orders"), '"old2"')
UNUSED_ASK = ('Delete the saved state of this item of "orders"? This cannot be undone. Runs do not use it, so deleting '
              'it does not affect the next run.')
OWN_ASK = 'Delete the collector\'s own saved state of "%s"? This cannot be undone. ' % "orders"
NOW = 1_700_000_000
KEEPS = "newest=data.n,cursor=data.c"


def get_url(name="orders", skip=0):
    return STATE + "?collector=" + name + ("&skip=%d" % skip if skip else "")


def served(gateway, name="orders", skip=0, runs=None):
    query = [["collector", name]] + ([["skip", str(skip)]] if skip else [])
    status, payload = sc.handle_request("GET", query, None, gateway, user="alice", now=NOW, runs=runs)
    assert status == 200, payload
    return {"json": payload}


def gateway_with(state=None, **info):
    gateway = Gateway({"orders": collector_info(update=info.pop("update", KEEPS), **info),
                       "multi": collector_info(discover=True, update=KEEPS)})
    if state is not None:
        put(gateway, "orders", "", state)
    return gateway


class Server:
    """The answers a page gets: GETs of the state, and one POST answered by the endpoint's own code."""

    def __init__(self, gateway, runs=None):
        self.gateway, self.runs = gateway, runs

    def answers(self, **extra):
        got = {COLLECTORS: {"json": collectors_answer()}}
        got[get_url()] = served(self.gateway, runs=self.runs)
        got.update(extra)
        return got

    def post(self, body):
        status, payload = sc.handle_request("POST", [], json.dumps(body), self.gateway, user="alice", now=NOW + 5,
                                            runs=self.runs)
        return {"status": status, "json": payload}


def panel(node, tmp_path, answers, hash="#state=orders", steps=None, **overrides):
    page = run_page(node, tmp_path, "inputs", answers, steps=steps or [], hash=hash, **overrides)
    assert page["errors"] == [], failures(page)
    return page


def fill(value, selector=".rc-state-text"):
    return {"fill": selector, "value": value}


SAVE = {"click": ".rc-state-record .rc-save"}
PROBES = [".rc-form-title", ".rc-state-text", ".rc-state-refusal", ".rc-state-record .rc-save", ".rc-state-record .rc-delete", ".rc-state-panel .rc-note", ".rc-state-panel .rc-empty",
          ".rc-state-keys", ".rc-state-written", ".rc-status", ".rc-alert-text", ".rc-list", ".rc-loading",
          ".rc-state-panel .rc-delete-all", ".rc-state-panel .rc-show-more", ".rc-state-item", ".rc-state-unused"]


def is_hidden(entry):
    return "rc-hidden" in entry["attrs"].get("class", "").split()


def sent(page):
    return [json.loads(r["data"]) for r in posts(page)]


# ------------------------------------------------------------------- the list

def test_each_row_of_an_administrators_list_has_a_saved_state_link_after_clone_before_delete(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", probe=[".rc-state-link", ".rc-actions"])
    assert page["errors"] == [], failures(page)
    links = probe(page, ".rc-state-link")
    assert [p["attrs"]["href"] for p in links] == ["#state=alpha-orders", "#state=beta-users", "#state=gamma-events"]
    assert links[0]["attrs"]["aria-label"] == "Saved state of alpha-orders"
    assert links[0]["attrs"]["data-fid"] == "state:alpha-orders" and links[0]["text"] == "Saved state"


def test_a_name_with_awkward_characters_is_quoted_in_the_link(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector("a b/c?d#e")]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=[".rc-state-link"])
    assert probe(page, ".rc-state-link")[0]["attrs"]["href"] == "#state=a%20b%2Fc%3Fd%23e"


def test_a_list_that_may_not_be_edited_has_no_saved_state_link_and_the_note_says_why(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": collectors_answer(can_edit=False)}},
                    probe=[".rc-state-link", ".rc-note"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-state-link") == []
    assert texts(page, ".rc-note") == [READ_ONLY_INPUTS]
    assert "Saved state is shown only to those roles, as it can hold an API cursor or token." in READ_ONLY_INPUTS


def test_a_reader_who_opens_the_address_gets_the_list_not_the_panel(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": collectors_answer(can_edit=False)}},
                    hash="#state=alpha-orders", probe=[".rc-state-panel", ".rc-list"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-state-panel") == [] and not is_hidden(probe(page, ".rc-list")[0])
    assert all(r["url"] != get_url("alpha-orders") for r in page["requests"])


# ---------------------------------------------------------------- opening it

def test_the_address_opens_the_panel_in_place_of_the_list_with_the_record_as_json(node, tmp_path):
    server = Server(gateway_with({"newest": 5, "cursor": "abc"}))
    page = panel(node, tmp_path, server.answers(), probe=PROBES)
    assert texts(page, ".rc-form-title") == ['Saved state of "orders"']
    assert is_hidden(probe(page, ".rc-list")[0])
    area = probe(page, ".rc-state-text")[0]
    assert json.loads(area["value"]) == {"newest": 5, "cursor": "abc"}
    assert area["value"] == json.dumps({"cursor": "abc", "newest": 5}, indent=2)
    assert area["attrs"]["data-fid"] == "state-text:" + sc.record_key(sc.stanza_of("orders"))
    assert "readonly" not in area["attrs"]
    assert texts(page, ".rc-state-keys") == ["Keys this collector keeps: cursor, newest"]
    assert texts(page, ".rc-state-written")[0].startswith("Last written: ")
    assert "title" in probe(page, ".rc-state-written")[0]["attrs"]
    assert page["active"]["classes"] == ["rc-form-title"]
    assert [r["url"] for r in page["requests"] if "state" in r["url"]] == [get_url()]
    assert "${state.<key>}" in page["root_text"] and "updates after it indexes records" in page["root_text"]
    assert texts(page, ".rc-state-record .rc-save") == ["Save"] and texts(page, ".rc-state-record .rc-delete") == ["Delete saved state"]
    assert probe(page, ".rc-state-text")[0]["attrs"]["id"] and "State as JSON" in page["root_text"]


def test_it_says_loading_and_a_failed_read_is_an_alert_with_retry(node, tmp_path):
    server = Server(gateway_with({"newest": 1}))
    pending = server.answers(**{get_url(): {"pending": True}})
    page = panel(node, tmp_path, pending, probe=PROBES)
    assert texts(page, ".rc-loading") == ["Loading saved state..."]
    failed = server.answers(**{get_url(): [error("The KV store did not answer (HTTP 503).", 503), served(server.gateway)]})
    page = panel(node, tmp_path, failed, probe=PROBES + [".rc-retry"])
    page = panel(node, tmp_path, failed, steps=[{"click": ".rc-retry"}], probe=PROBES)
    assert json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 1}
    page = panel(node, tmp_path, server.answers(**{get_url(): error("The KV store did not answer (HTTP 503).", 503)}),
                 probe=PROBES + [".rc-retry"])
    assert texts(page, ".rc-alert-text") == ["The KV store did not answer (HTTP 503)."]
    assert probe(page, ".rc-state-text") == []


def test_an_answer_the_page_cannot_read_is_said_not_drawn(node, tmp_path):
    server = Server(gateway_with())
    page = panel(node, tmp_path, server.answers(**{get_url(): {"json": {"records": "x"}}}), probe=PROBES)
    assert "answered something this page cannot read" in texts(page, ".rc-alert-text")[0]


def test_a_collector_without_state_yet_says_so_and_holds_an_empty_object_to_seed(node, tmp_path):
    page = panel(node, tmp_path, Server(gateway_with()).answers(), probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-empty") == ["No saved state yet: the next run starts as a first run."]
    assert probe(page, ".rc-state-text")[0]["value"] == "{}"
    assert texts(page, ".rc-state-written") == ["Not written yet."]
    assert probe(page, ".rc-state-record .rc-delete") == []   # nothing to delete


def test_the_first_value_can_be_seeded_and_saved_with_no_key_and_a_null_updated(node, tmp_path):
    server = Server(gateway_with())
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 7}'), SAVE],
                 post_answers={STATE: [server.post({"action": "set", "collector": "orders", "state": {"newest": 7},
                                                    "updated": None})]},
                 probe=PROBES)
    assert sent(page) == [{"action": "set", "collector": "orders", "state": {"newest": 7}, "updated": None}]
    assert texts(page, ".rc-status") == ['Saved the state of "orders".']
    assert json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 7}
    assert texts(page, ".rc-state-record .rc-delete") == ["Delete saved state"]
    assert texts(page, ".rc-state-panel .rc-empty") == []   # the "no saved state yet" sentence went with the seed


def test_a_discovered_collector_without_state_has_no_editor(node, tmp_path):
    server = Server(gateway_with())
    answers = server.answers(**{get_url("multi"): served(server.gateway, "multi")})
    page = panel(node, tmp_path, answers, hash="#state=multi", probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-empty") == ["No discovered item has saved state yet."]
    assert probe(page, ".rc-state-text") == [] and probe(page, ".rc-state-record .rc-save") == []


def test_tracking_off_says_so_lists_leftovers_read_only_and_still_lets_them_be_deleted(node, tmp_path):
    server = Server(gateway_with({"newest": 1}, tracking="false", update=""))
    page = panel(node, tmp_path, server.answers(), probe=PROBES + [".rc-state-keys"])
    assert texts(page, ".rc-state-panel .rc-note") == ['Saved state is off for "orders" (state_tracking), so a run would not use it. '
                                       'Turn on state tracking in Edit to keep state.']
    area = probe(page, ".rc-state-text")[0]
    assert area["attrs"]["readonly"] == "readonly" and probe(page, ".rc-state-record .rc-save") == []
    assert texts(page, ".rc-state-record .rc-delete") == ["Delete saved state"]
    empty = Server(gateway_with(tracking="false", update=""))
    page = panel(node, tmp_path, empty.answers(), probe=PROBES)
    assert probe(page, ".rc-state-text") == [] and probe(page, ".rc-state-record .rc-save") == []


def test_settings_that_do_not_parse_are_named_and_nothing_can_be_saved(node, tmp_path):
    server = Server(gateway_with({"newest": 1}, update="oops"))
    page = panel(node, tmp_path, server.answers(), probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-note")[0].startswith('The state settings of "orders" need attention: '
                                                  'state_update_expression: entry 1 must be key=path')
    assert texts(page, ".rc-state-panel .rc-note")[0].endswith("Fix them in Edit, then try again.")
    assert probe(page, ".rc-state-record .rc-save") == []


def test_a_person_who_may_read_but_not_write_the_input_sees_it_read_only(node, tmp_path):
    server = Server(gateway_with({"newest": 1}, can_write=False))
    page = panel(node, tmp_path, server.answers(), probe=PROBES)
    assert sc.READ_ONLY in texts(page, ".rc-state-panel .rc-note")
    assert probe(page, ".rc-state-text")[0]["attrs"]["readonly"] == "readonly"
    assert probe(page, ".rc-state-record .rc-save") == [] and probe(page, ".rc-state-record .rc-delete") == [] and probe(page, ".rc-state-panel .rc-delete-all") == []


def test_a_run_in_progress_is_said_and_save_and_delete_stay_for_the_server_to_refuse(node, tmp_path):
    server = Server(gateway_with({"newest": 1}), runs=Runs("orders"))
    page = panel(node, tmp_path, server.answers(), probe=PROBES)
    assert 'A run of "orders" is in progress. Saving and deleting are refused until it ends; use Refresh to check again.' \
        in texts(page, ".rc-state-panel .rc-note")
    assert probe(page, ".rc-state-record .rc-save")[0].get("disabled") in (None, False)
    page = panel(node, tmp_path, server.answers(), steps=[SAVE],
                 post_answers={STATE: [server.post({"action": "set", "collector": "orders", "state": {"newest": 2},
                                                    "updated": 10})]}, probe=PROBES)
    assert texts(page, ".rc-state-refusal") == ['"orders" is running now, so its saved state was not changed. Try '
                                                'again when the run has ended (Refresh shows when), or disable the '
                                                'collector first.']


def test_a_collector_that_is_not_there_says_so_and_shows_what_state_is_left(node, tmp_path):
    gateway = Gateway({})
    put(gateway, "gone", "", {"a": 1})
    answers = Server(gateway).answers(**{get_url("gone"): served(gateway, "gone")})
    page = panel(node, tmp_path, answers, hash="#state=gone", probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-note") == ['There is no collector named "gone". It may have been deleted: go back to the '
                                       'list and refresh.']
    assert probe(page, ".rc-state-text")[0]["attrs"]["readonly"] == "readonly"
    assert probe(page, ".rc-state-record .rc-save") == [] and probe(page, ".rc-state-record .rc-delete") == []


def test_a_markup_name_and_a_markup_value_are_text(node, tmp_path):
    name = "<img src=x onerror=boom()>"
    gateway = Gateway({name: collector_info(update="newest=n")})
    put(gateway, name, "", {"newest": "<b>x</b>"})
    answers = {COLLECTORS: {"json": collectors_answer()}, get_url(name): served(gateway, name)}
    page = panel(node, tmp_path, answers, hash="#state=" + name, probe=PROBES + ["img", "b"])
    assert texts(page, ".rc-form-title") == ['Saved state of "%s"' % name]
    assert probe(page, "img") == [] and probe(page, "b") == []


# ----------------------------------------------------------------- saving

def test_save_sends_the_text_as_the_new_state_with_the_updated_it_read_and_redraws_from_the_answer(node, tmp_path):
    server = Server(gateway_with({"newest": 5}))
    body = {"action": "set", "collector": "orders", "state": {"newest": 9, "cursor": "z"}, "updated": 10}
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 9,\n  "cursor": "z"}'), SAVE],
                 post_answers={STATE: [server.post(body)]}, probe=PROBES)
    assert sent(page) == [body]
    assert texts(page, ".rc-status") == ['Saved the state of "orders".']
    assert probe(page, ".rc-state-text")[0]["value"] == json.dumps({"cursor": "z", "newest": 9}, indent=2)
    assert texts(page, ".rc-state-refusal") == [""]
    assert page["active"]["classes"] and "rc-save" in page["active"]["classes"]


@pytest.mark.parametrize("text,fragment", [
    ("{not json", "The JSON could not be read: "),
    ("", "The JSON could not be read: "),
    ("[1]", "The state must be a JSON object"),
    ("null", "The state must be a JSON object"),
    ("5", "The state must be a JSON object"),
    ('"x"', "The state must be a JSON object"),
    ('{"bogus": 1}', "bogus is not a key this collector keeps (state_update_expression keeps: cursor, newest). "
                     "Remove it, or add it to state_update_expression in Edit."),
])
def test_a_text_the_page_can_tell_is_wrong_is_refused_before_anything_is_sent_and_stays_as_typed(
        node, tmp_path, text, fragment):
    server = Server(gateway_with({"newest": 5}))
    page = panel(node, tmp_path, server.answers(), steps=[fill(text), SAVE], probe=PROBES)
    assert posts(page) == []
    assert texts(page, ".rc-state-refusal")[0].startswith(fragment)
    assert probe(page, ".rc-state-refusal")[0]["attrs"]["role"] == "alert"
    assert probe(page, ".rc-state-text")[0]["value"] == text
    assert probe(page, ".rc-state-text")[0]["attrs"]["aria-invalid"] == "true"
    assert page["active"]["classes"] and "rc-state-text" in page["active"]["classes"]


@pytest.mark.parametrize("pad,sends", [(0, True), (1, False)])
def test_the_64_kb_limit_is_counted_in_bytes_of_the_compact_text(node, tmp_path, pad, sends):
    # Multi-byte text, pretty-printed by the panel: the limit is the server's, the compact UTF-8 size.
    letters = "abcdefghijklmnop"
    server = Server(gateway_with(update=",".join("%s=%s" % (k, k) for k in letters)))
    limit = sc.MAX_RECORD_BYTES + pad
    state = {k: "\u00e9" * 1900 for k in letters}

    def size():
        return len(json.dumps(state, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    state["a"] += "x" * (limit - size())
    assert size() == limit
    text = json.dumps(state, indent=2, ensure_ascii=False)
    page = panel(node, tmp_path, server.answers(), steps=[fill(text), SAVE], probe=PROBES)
    if sends:
        assert len(posts(page)) == 1   # exactly 64 KB goes to the server, which decides the rest
    else:
        assert posts(page) == []
        assert texts(page, ".rc-state-refusal")[0] == (
            "The state is 65,537 bytes; at most 64 KB are kept. Remove keys or shorten values.")


def test_a_refusal_from_the_server_is_shown_in_the_panel_keeps_the_text_and_clears_on_the_next_save(node, tmp_path):
    server = Server(gateway_with({"newest": 5}))
    stale = {"action": "set", "collector": "orders", "state": {"newest": 6}, "updated": 3}
    answer = server.post(stale)
    assert answer["status"] == 409
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 6}'), SAVE],
                 post_answers={STATE: [answer, {"status": 200, "json": {"record": {
                     "key": sc.record_key(sc.stanza_of("orders")), "item": "", "state": {"newest": 6}, "updated": 20}}}]},
                 probe=PROBES)
    # (the first POST sent updated 10, so the stand-in answers are what the page shows)
    assert texts(page, ".rc-state-refusal") == [answer["json"]["messages"][0]["text"]]
    assert probe(page, ".rc-state-text")[0]["value"] == '{"newest": 6}'
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 6}'), SAVE, SAVE],
                 post_answers={STATE: [answer, {"status": 200, "json": {"record": {
                     "key": sc.record_key(sc.stanza_of("orders")), "item": "", "state": {"newest": 6}, "updated": 20}}}]},
                 probe=PROBES)
    assert texts(page, ".rc-state-refusal") == [""] and texts(page, ".rc-status") == ['Saved the state of "orders".']
    assert [b["updated"] for b in sent(page)] == [10, 10]


def test_a_forbidden_save_shows_the_servers_words(node, tmp_path):
    gateway = gateway_with({"newest": 5})
    server = Server(gateway)
    gateway.collectors["orders"] = collector_info(update=KEEPS, can_write=False)
    refused = server.post({"action": "set", "collector": "orders", "state": {"newest": 6}})
    assert refused["status"] == 403
    page = panel(node, tmp_path, server.answers(**{get_url(): served(gateway_with({"newest": 5}))}), steps=[SAVE],
                 post_answers={STATE: refused}, probe=PROBES)
    assert texts(page, ".rc-state-refusal") == [sc.READ_ONLY]


# ---------------------------------------------------------------- deleting

def test_delete_asks_first_and_cancel_sends_nothing(node, tmp_path):
    server = Server(gateway_with({"newest": 5}))
    page = panel(node, tmp_path, server.answers(), steps=[{"click": ".rc-state-record .rc-delete"}], confirm_result=False, probe=PROBES)
    assert posts(page) == []
    assert page["confirms"] == ['Delete all saved state of "orders"? This cannot be undone. Its next run starts as a '
                                'first run: every ${state.<key>} is empty (or its |default), so it may collect again '
                                'data it already indexed.']
    assert json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 5}


def test_confirmed_delete_posts_and_shows_the_empty_state(node, tmp_path):
    server = Server(gateway_with({"newest": 5}))
    page = panel(node, tmp_path, server.answers(), steps=[{"click": ".rc-state-record .rc-delete"}],
                 post_answers={STATE: [{"json": {"deleted": 1}}]}, probe=PROBES)
    assert sent(page) == [{"action": "delete", "collector": "orders"}]
    assert texts(page, ".rc-status") == ['Deleted the saved state of "orders".']
    assert texts(page, ".rc-state-panel .rc-empty") == ["No saved state yet: the next run starts as a first run."]
    assert probe(page, ".rc-state-text")[0]["value"] == "{}"
    assert page["active"]["classes"] == ["rc-form-title"]


def test_a_refused_delete_says_why_and_keeps_the_record(node, tmp_path):
    server = Server(gateway_with({"newest": 5}), runs=Runs("orders"))
    refused = server.post({"action": "delete", "collector": "orders"})
    page = panel(node, tmp_path, server.answers(), steps=[{"click": ".rc-state-record .rc-delete"}],
                 post_answers={STATE: refused}, probe=PROBES)
    assert refused["status"] == 409
    assert "is running now, so its saved state was not changed" in texts(page, ".rc-state-refusal")[0]
    assert json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 5}


# ------------------------------------------------------- discovered items

def discovered(count, first=0):
    gateway = gateway_with()
    for number in range(first, first + count):
        put(gateway, "multi", '"item%03d"' % number, {"newest": number})
    return gateway


def test_a_discovered_collector_has_one_block_per_item_each_with_its_own_save_and_delete(node, tmp_path):
    gateway = discovered(3)
    answers = Server(gateway).answers(**{get_url("multi"): served(gateway, "multi")})
    page = panel(node, tmp_path, answers, hash="#state=multi", probe=PROBES)
    assert texts(page, ".rc-state-item") == ['Item "item000"', 'Item "item001"', 'Item "item002"']
    assert len(probe(page, ".rc-state-text")) == 3 and texts(page, ".rc-state-record .rc-delete") == ["Delete"] * 3
    assert "State of item" in page["root_text"] and len(texts(page, ".rc-state-panel .rc-delete-all")) == 1
    assert not probe(page, ".rc-state-panel .rc-delete-all")[0]["attrs"].get("hidden")


def test_saving_one_item_sends_its_key_and_leaves_what_was_typed_in_the_others(node, tmp_path):
    gateway = discovered(2)
    server = Server(gateway)
    answers = server.answers(**{get_url("multi"): served(gateway, "multi")})
    key = sc.record_key(sc.stanza_of("multi"), '"item000"')
    body = {"action": "set", "collector": "multi", "key": key, "state": {"newest": 50}, "updated": 10}
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[
        {"fill": ".rc-state-text", "value": '{"newest": 50}', "nth": 0}, {"fill": ".rc-state-text", "value": "{}", "nth": 1},
        {"click": ".rc-state-record .rc-save", "nth": 0}], post_answers={STATE: [server.post(body)]}, probe=PROBES)
    assert sent(page) == [body]
    values = [p["value"] for p in probe(page, ".rc-state-text")]
    assert json.loads(values[0]) == {"newest": 50} and values[1] == "{}"


def test_more_than_a_page_of_items_shows_more_and_it_appends_from_the_next_skip(node, tmp_path):
    gateway = discovered(101)
    answers = Server(gateway).answers(**{get_url("multi"): served(gateway, "multi"),
                                         get_url("multi", 100): served(gateway, "multi", 100)})
    page = panel(node, tmp_path, answers, hash="#state=multi", probe=PROBES)
    assert len(probe(page, ".rc-state-text")) == 100 and texts(page, ".rc-state-panel .rc-show-more") == ["Show more"]
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[{"click": ".rc-state-panel .rc-show-more"}], probe=PROBES)
    assert len(probe(page, ".rc-state-text")) == 101 and probe(page, ".rc-state-panel .rc-show-more") == []
    assert get_url("multi", 100) in [r["url"] for r in page["requests"]]


def test_a_failed_show_more_keeps_the_records_shown_and_what_was_typed_and_its_retry_shows_more(node, tmp_path):
    gateway = discovered(101)
    failed = error("The KV store did not answer (HTTP 503).", 503)
    answers = Server(gateway).answers(**{get_url("multi"): served(gateway, "multi"),
                                         get_url("multi", 100): [failed, served(gateway, "multi", 100)]})
    typed = {"fill": ".rc-state-text", "value": '{"newest": 77}', "nth": 3}
    more = {"click": ".rc-state-panel .rc-show-more"}
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[typed, more], probe=PROBES + [".rc-retry"])
    assert texts(page, ".rc-alert-text") == ["The KV store did not answer (HTTP 503)."]
    assert len(probe(page, ".rc-state-text")) == 100
    assert probe(page, ".rc-state-text")[3]["value"] == '{"newest": 77}'
    assert texts(page, ".rc-state-panel .rc-show-more") == ["Show more"]
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[typed, more, {"click": ".rc-retry"}],
                 probe=PROBES)
    assert len(probe(page, ".rc-state-text")) == 101 and probe(page, ".rc-state-panel .rc-show-more") == []
    assert probe(page, ".rc-state-text")[3]["value"] == '{"newest": 77}'


def test_an_item_record_left_from_discover_is_named_and_saved_by_its_own_key(node, tmp_path):
    # discover_type was switched off after a run kept state per item: the list holds both kinds.
    gateway = gateway_with({"newest": 1})
    put(gateway, "orders", '"old"', {"newest": 2})
    server = Server(gateway)
    key = sc.record_key(sc.stanza_of("orders"), '"old"')
    body = {"action": "set", "collector": "orders", "key": key, "state": {"newest": 3}, "updated": 10}
    answer = server.post(body)
    assert answer["status"] == 200 and answer["json"]["record"]["item"] == '"old"'
    # The page reads the state as it was before that save.
    gateway = gateway_with({"newest": 1})
    put(gateway, "orders", '"old"', {"newest": 2})
    page = panel(node, tmp_path, Server(gateway).answers(),
                 steps=[{"fill": ".rc-state-text", "value": '{"newest": 3}', "nth": 1},
                        {"click": ".rc-state-record .rc-save", "nth": 1}],
                 post_answers={STATE: [answer]}, probe=PROBES + ["label.rc-label"])
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old"']
    assert texts(page, "label.rc-label") == ["State of the collector as JSON", 'State of item "old" as JSON']
    assert texts(page, ".rc-state-unused") == [UNUSED_ITEM + UNUSED_DELETE]
    assert sent(page) == [body]
    assert texts(page, ".rc-state-refusal") == ["", ""] and texts(page, ".rc-status") == ['Saved the state of "orders".']


def test_delete_all_asks_with_the_all_wording_and_empties_the_panel(node, tmp_path):
    gateway = discovered(2)
    server = Server(gateway)
    answers = server.answers(**{get_url("multi"): served(gateway, "multi")})
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[{"click": ".rc-state-panel .rc-delete-all"}],
                 post_answers={STATE: [{"json": {"deleted": 2}}]}, probe=PROBES)
    assert sent(page) == [{"action": "delete", "collector": "multi"}]
    assert page["confirms"][0].startswith('Delete all saved state of "multi"? This cannot be undone.')
    assert texts(page, ".rc-state-panel .rc-empty") == ["No discovered item has saved state yet."]


def test_deleting_one_item_names_the_item_wording_and_sends_its_key(node, tmp_path):
    gateway = discovered(2)
    answers = Server(gateway).answers(**{get_url("multi"): served(gateway, "multi")})
    page = panel(node, tmp_path, answers, hash="#state=multi", steps=[{"click": ".rc-state-record .rc-delete", "nth": 1}],
                 post_answers={STATE: [{"json": {"deleted": 1}}]}, probe=PROBES)
    assert page["confirms"] == ['Delete the saved state of this item of "multi"? This cannot be undone. Its next collect '
                                'of this item starts as a first run: every ${state.<key>} is empty (or its |default), '
                                'so it may collect again data it already indexed.']
    assert sent(page) == [{"action": "delete", "collector": "multi",
                           "key": sc.record_key(sc.stanza_of("multi"), '"item001"')}]
    assert texts(page, ".rc-state-item") == ['Item "item000"']


# -------------------------------------------------- leaving and refreshing

def test_back_returns_to_the_list_with_focus_on_the_rows_saved_state_link(node, tmp_path):
    server = Server(gateway_with({"newest": 1}))
    answers = server.answers(**{get_url("alpha-orders"): served(gateway_with({"newest": 1}), "alpha-orders")})
    page = panel(node, tmp_path, answers, hash="#state=alpha-orders", steps=[{"click": ".rc-state-panel .rc-cancel"}],
                 probe=PROBES + [".rc-state-panel"])
    assert not is_hidden(probe(page, ".rc-list")[0]) and probe(page, ".rc-state-panel") == []
    assert page["active"]["attrs"]["data-fid"] == "state:alpha-orders"


def test_back_with_unsaved_edits_asks_and_stays_when_declined(node, tmp_path):
    server = Server(gateway_with({"newest": 1}))
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 2}'), {"click": ".rc-state-panel .rc-cancel"}],
                 confirm_result=False, probe=PROBES + [".rc-state-panel"])
    assert page["confirms"] == ["Discard your changes to the saved state? They have not been saved."]
    assert len(probe(page, ".rc-state-panel")) == 1 and is_hidden(probe(page, ".rc-list")[0])
    assert probe(page, ".rc-state-text")[0]["value"] == '{"newest": 2}'


def test_back_without_edits_asks_nothing(node, tmp_path):
    server = Server(gateway_with({"newest": 1}))
    page = panel(node, tmp_path, server.answers(), steps=[{"click": ".rc-state-panel .rc-cancel"}], confirm_result=False,
                 probe=PROBES + [".rc-state-panel"])
    assert page["confirms"] == [] and probe(page, ".rc-state-panel") == []


def test_refresh_reads_again_and_asks_first_when_there_are_unsaved_edits(node, tmp_path):
    gateway = gateway_with({"newest": 1})
    server = Server(gateway)
    newer = served(gateway_with({"newest": 8}))
    answers = server.answers(**{get_url(): [served(gateway), newer]})
    page = panel(node, tmp_path, answers, steps=[{"click": ".rc-state-panel .rc-refresh"}], probe=PROBES)
    assert page["confirms"] == [] and json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 8}
    page = panel(node, tmp_path, answers, steps=[fill('{"newest": 2}'), {"click": ".rc-state-panel .rc-refresh"}], confirm_result=False,
                 probe=PROBES)
    assert page["confirms"] == ["Discard your changes to the saved state? They have not been saved."]
    assert probe(page, ".rc-state-text")[0]["value"] == '{"newest": 2}'


# -------------------------------------------- records no run reads (item 342)

def leftovers(own=True, **info):
    """`orders` (no discover) holding item records from when discover_type was set, and maybe its own record."""
    gateway = gateway_with({"newest": 1} if own else None, **info)
    put(gateway, "orders", '"old"', {"newest": 2})
    put(gateway, "orders", '"old2"', {"newest": 3})
    return gateway


def own_left_on_discover():
    gateway = gateway_with()
    put(gateway, "multi", "", {"newest": 1})
    put(gateway, "multi", '"a"', {"newest": 2})
    return gateway, {get_url("multi"): served(gateway, "multi")}


def test_item_records_left_on_a_collector_without_discover_say_a_run_ignores_them(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers()).answers(), probe=PROBES + ["label.rc-label"])
    assert texts(page, ".rc-state-unused") == [UNUSED_ITEM + UNUSED_DELETE] * 2
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old"', 'Item "old2"']
    assert texts(page, "label.rc-label") == ["State of the collector as JSON", 'State of item "old" as JSON',
                                             'State of item "old2" as JSON']
    assert texts(page, ".rc-state-record .rc-delete") == ["Delete"] * 3
    assert texts(page, ".rc-state-panel .rc-delete-all") == ["Delete all saved state"]
    # the own record is not marked, and the hint is tied to its textarea
    ids = [p["attrs"]["id"] for p in probe(page, ".rc-state-unused")]
    assert len(set(ids)) == 2 and all(ids)
    described = [p["attrs"].get("aria-describedby") for p in probe(page, ".rc-state-text")]
    assert described[0] is None and described[1:] == ids


def test_a_reader_sees_the_hint_without_the_delete_sentence_and_no_buttons(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers(can_write=False)).answers(), probe=PROBES)
    assert texts(page, ".rc-state-unused") == [UNUSED_ITEM] * 2
    assert probe(page, ".rc-state-record .rc-delete") == [] and probe(page, ".rc-state-panel .rc-delete-all") == []


def test_deleting_one_unused_record_asks_the_unused_wording_sends_its_key_and_keeps_the_rest(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers()).answers(),
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 1}],
                 post_answers={STATE: [{"json": {"deleted": 1}}]}, probe=PROBES)
    assert page["confirms"] == [UNUSED_ASK]
    assert sent(page) == [{"action": "delete", "collector": "orders", "key": OLD_KEY}]
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old2"']
    assert texts(page, ".rc-state-unused") == [UNUSED_ITEM + UNUSED_DELETE]


def test_cancelling_the_delete_of_an_unused_record_sends_nothing(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers()).answers(),
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 2}], confirm_result=False, probe=PROBES)
    assert posts(page) == [] and len(page["confirms"]) == 1
    assert len(texts(page, ".rc-state-item")) == 3


def test_the_own_record_beside_leftovers_has_its_own_delete_with_the_first_run_warning(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers()).answers(),
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 0}],
                 post_answers={STATE: [{"json": {"deleted": 1}}]}, probe=PROBES)
    assert page["confirms"] == [OWN_ASK + sc_consequence()]
    assert sent(page) == [{"action": "delete", "collector": "orders", "key": OWN_KEY}]
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old"', 'Item "old2"']
    # no own record is left: the box to seed it is back above the leftovers
    assert texts(page, ".rc-state-panel .rc-empty") == [NO_OWN]


def sc_consequence():
    return ("Its next run starts as a first run: every ${state.<key>} is empty (or its |default), so it may collect "
            "again data it already indexed.")


NO_OWN = "This collector has no saved state of its own yet: the next run starts as a first run."


def test_delete_all_beside_leftovers_sends_no_key_and_uses_the_all_wording(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers()).answers(),
                 steps=[{"click": ".rc-state-panel .rc-delete-all"}],
                 post_answers={STATE: [{"json": {"deleted": 3}}]}, probe=PROBES)
    assert sent(page) == [{"action": "delete", "collector": "orders"}]
    assert page["confirms"][0].startswith('Delete all saved state of "orders"? This cannot be undone. Its next run')
    assert texts(page, ".rc-state-panel .rc-empty") == ["No saved state yet: the next run starts as a first run."]


def test_the_last_leftover_deleted_returns_the_own_record_to_the_plain_panel(node, tmp_path):
    gateway = gateway_with({"newest": 1})
    put(gateway, "orders", '"old"', {"newest": 2})
    page = panel(node, tmp_path, Server(gateway).answers(), steps=[{"click": ".rc-state-record .rc-delete", "nth": 1}],
                 post_answers={STATE: [{"json": {"deleted": 1}}]}, probe=PROBES + ["label.rc-label"])
    assert texts(page, ".rc-state-item") == [] and texts(page, ".rc-state-unused") == []
    assert texts(page, "label.rc-label") == ["State as JSON"]
    assert texts(page, ".rc-state-record .rc-delete") == ["Delete saved state"]
    assert probe(page, ".rc-state-panel .rc-delete-all") == []


def test_only_leftover_items_say_the_collector_has_no_state_of_its_own_and_offer_a_seed(node, tmp_path):
    server = Server(leftovers(own=False))
    page = panel(node, tmp_path, server.answers(), probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-empty") == [NO_OWN]
    assert [json.loads(p["value"]) for p in probe(page, ".rc-state-text")] == [{}, {"newest": 2}, {"newest": 3}]
    seed = Server(leftovers(own=False)).post({"action": "set", "collector": "orders", "state": {"newest": 9}, "updated": None})
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 9}', ".rc-state-text"), SAVE],
                 post_answers={STATE: [seed]}, probe=PROBES)
    assert sent(page) == [{"action": "set", "collector": "orders", "state": {"newest": 9}, "updated": None}]
    assert texts(page, ".rc-state-panel .rc-empty") == []
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old"', 'Item "old2"']
    assert texts(page, ".rc-state-unused") == [UNUSED_ITEM + UNUSED_DELETE] * 2
    assert texts(page, ".rc-state-record .rc-delete") == ["Delete"] * 3


def test_a_seed_saved_beside_leftovers_stays_when_a_leftover_is_deleted(node, tmp_path):
    # The model keeps the seed's record in front of the leftovers: a redraw (here, after a delete) shows it.
    server = Server(leftovers(own=False))
    seed = Server(leftovers(own=False)).post({"action": "set", "collector": "orders", "state": {"newest": 9},
                                              "updated": None})
    page = panel(node, tmp_path, server.answers(), steps=[fill('{"newest": 9}'), SAVE,
                                                         {"click": ".rc-state-record .rc-delete", "nth": 1}],
                 post_answers={STATE: [seed, {"json": {"deleted": 1}}]}, probe=PROBES)
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "old2"']
    assert json.loads(probe(page, ".rc-state-text")[0]["value"]) == {"newest": 9}


def test_only_leftover_items_read_only_say_it_without_the_box(node, tmp_path):
    page = panel(node, tmp_path, Server(leftovers(own=False, can_write=False)).answers(), probe=PROBES)
    assert texts(page, ".rc-state-panel .rc-empty") == [NO_OWN]
    assert [json.loads(p["value"]) for p in probe(page, ".rc-state-text")] == [{"newest": 2}, {"newest": 3}]


def test_the_own_record_left_on_a_collector_with_discover_says_a_run_ignores_it(node, tmp_path):
    gateway, answers = own_left_on_discover()
    page = panel(node, tmp_path, Server(gateway).answers(**answers), hash="#state=multi",
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 0}], post_answers={STATE: [{"json": {"deleted": 1}}]},
                 probe=PROBES + ["label.rc-label"])
    assert texts(page, ".rc-state-unused") == []   # (after the delete; the first draw is checked below)
    page = panel(node, tmp_path, Server(gateway).answers(**answers), hash="#state=multi", probe=PROBES + ["label.rc-label"])
    assert texts(page, ".rc-state-item") == ["The collector's own state", 'Item "a"']
    assert texts(page, "label.rc-label") == ["State of the collector as JSON", 'State of item "a" as JSON']
    assert texts(page, ".rc-state-unused") == [UNUSED_OWN + UNUSED_DELETE]
    page = panel(node, tmp_path, Server(gateway).answers(**answers), hash="#state=multi",
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 0}], post_answers={STATE: [{"json": {"deleted": 1}}]},
                 probe=PROBES)
    own = sc.record_key(sc.stanza_of("multi"))
    assert page["confirms"] == ['Delete the collector\'s own saved state of "multi"? This cannot be undone. Runs do not '
                                'use it while discover_type is set, so deleting it does not affect the next run.']
    assert sent(page) == [{"action": "delete", "collector": "multi", "key": own}]


@pytest.mark.parametrize("what", ["tracking off", "settings do not parse", "no such collector"])
def test_nothing_is_marked_unused_when_the_panels_own_note_already_explains_the_records(node, tmp_path, what):
    if what == "tracking off":
        gateway = leftovers(tracking="false", update="")
    elif what == "settings do not parse":
        gateway = leftovers(update="oops")
    else:
        gateway = Gateway({})
        put(gateway, "orders", "", {"a": 1})
        put(gateway, "orders", '"old"', {"a": 2})
    page = panel(node, tmp_path, Server(gateway).answers(**{get_url(): served(gateway)}), probe=PROBES)
    assert texts(page, ".rc-state-unused") == []
    assert len(texts(page, ".rc-state-panel .rc-note")) >= 1


def test_an_item_name_with_markup_in_the_hint_block_is_text(node, tmp_path):
    gateway = gateway_with({"newest": 1})
    put(gateway, "orders", '"<b>x</b>"', {"newest": 2})
    page = panel(node, tmp_path, Server(gateway).answers(), probe=PROBES + ["b"])
    assert probe(page, "b") == [] and texts(page, ".rc-state-item")[1] == 'Item "<b>x</b>"'


@pytest.mark.parametrize("what", ["tracking off", "settings do not parse"])
def test_deleting_a_record_no_run_reads_never_promises_a_first_run_while_the_settings_are_off(node, tmp_path, what):
    # The hint waits for valid settings, but which record a run reads depends only on discover_type: the
    # question must not say an item's next collect, or the next run, starts as a first run.
    info = {"tracking": "false", "update": ""} if what == "tracking off" else {"update": "oops"}
    page = panel(node, tmp_path, Server(leftovers(**info)).answers(),
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 1}], confirm_result=False, probe=PROBES)
    assert texts(page, ".rc-state-unused") == []
    assert page["confirms"] == [UNUSED_ASK]
    gateway = Gateway({"multi": collector_info(discover=True, **info)})
    put(gateway, "multi", "", {"newest": 1})
    put(gateway, "multi", '"a"', {"newest": 2})
    page = panel(node, tmp_path, Server(gateway).answers(**{get_url("multi"): served(gateway, "multi")}),
                 hash="#state=multi", steps=[{"click": ".rc-state-record .rc-delete", "nth": 0}], confirm_result=False,
                 probe=PROBES)
    assert page["confirms"] == ['Delete the collector\'s own saved state of "multi"? This cannot be undone. Runs do not '
                                'use it while discover_type is set, so deleting it does not affect the next run.']
    # a record a run does read keeps its first-run warning
    page = panel(node, tmp_path, Server(leftovers(**info)).answers(),
                 steps=[{"click": ".rc-state-record .rc-delete", "nth": 0}], confirm_result=False, probe=PROBES)
    assert page["confirms"] == [OWN_ASK + sc_consequence()]
