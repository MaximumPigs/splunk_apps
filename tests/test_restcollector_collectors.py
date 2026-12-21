"""Unit tests of the collectors and settings adapters (no Splunk).

The real vendored Splunk SDK runs; only its transport is scripted (as in
test_restcollector_accounts), so the entity parsing, the SDK's own error mapping
and each request's path, namespace and body are asserted.
"""
import io
import os
import sys
import urllib.parse

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(HERE, "apps", "restcollector", "lib")
sys.path.insert(0, LIB)
sys.path.insert(0, os.path.join(HERE, "apps", "restcollector", "bin"))

import restcollector_collectors as store  # noqa: E402
import restcollector_collectorscore as cs  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_settings as settings_store  # noqa: E402

NS = (b'xmlns="http://www.w3.org/2005/Atom" xmlns:s="http://dev.splunk.com/ns/rest" '
      b'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"')
URI = "https://127.0.0.1:8089"


def entry(title, keys, app="search", owner="nobody", path="data/inputs/restcollector"):
    fields = b"".join(b'<s:key name="%s">%s</s:key>' % (k.encode(), v.encode()) for k, v in keys.items())
    acl = (b'<s:key name="eai:acl"><s:dict><s:key name="app">%s</s:key><s:key name="owner">%s</s:key>'
           b'<s:key name="sharing">app</s:key></s:dict></s:key>' % (app.encode(), owner.encode()))
    return (b'<entry><title>%s</title><link href="/servicesNS/%s/%s/%s/%s" rel="alternate"/>'
            b'<content type="text/xml"><s:dict>%s%s</s:dict></content></entry>'
            % (title.encode(), owner.encode(), app.encode(), path.encode(),
               urllib.parse.quote(title, safe="").encode(), fields, acl))


def feed(*entries):
    return b'<feed %s>%s</feed>' % (NS, b"".join(entries))


class Transport:
    """Records every request; answers from ``route(method, url)`` or with a fixed
    status and body."""

    def __init__(self, status=200, body=b"<feed/>", route=None, error=None):
        self.status, self.body, self.route, self.error = status, body, route, error
        self.requests = []

    def __call__(self, url, message, **kwargs):
        self.requests.append((url, message))
        if self.error is not None:
            raise self.error
        status, body = self.route(message["method"], url) if self.route else (self.status, self.body)
        return {"status": status, "reason": "x", "headers": [], "body": io.BytesIO(body)}

    def sent(self, method):
        return [(u, m) for u, m in self.requests if m["method"] == method]


def collectors(transport):
    return store.make_collectors(URI, "sess-key-123", transport)


def form(message):
    body = message.get("body") or b""
    body = body.decode() if isinstance(body, bytes) else body
    return dict(urllib.parse.parse_qsl(body, keep_blank_values=True))


ONE = feed(entry("orders", {"collect_url": "https://api.example.com/x?k=SECRET", "interval": "300",
                            "disabled": "0", "index": "main"}))


# ------------------------------------------------------------- all / read

def test_all_lists_every_collector_of_the_kind_in_every_app_in_one_request():
    transport = Transport(body=feed(entry("a", {"disabled": "1"}, app="search"),
                                    entry("b", {"disabled": "0"}, app="other")))
    found = collectors(transport).all()
    assert [(e["name"], e["app"], e["disabled"]) for e in found] == [("a", "search", True), ("b", "other", False)]
    (url, message), = transport.requests
    assert "/servicesNS/-/-/data/inputs/restcollector" in url and message["method"] == "GET"
    assert dict(message["headers"])["Authorization"] == "Splunk sess-key-123"


@pytest.mark.parametrize("flag,disabled", [("1", True), ("true", True), ("0", False), ("false", False), ("", False)])
def test_disabled_is_read_from_the_content(flag, disabled):
    found = collectors(Transport(body=feed(entry("a", {"disabled": flag})))).all()
    assert found[0]["disabled"] is disabled


def test_read_gets_one_input_by_its_quoted_full_name_and_keeps_its_own_app():
    transport = Transport(body=feed(entry("or ders", {"disabled": "0"}, app="other")))
    found = collectors(transport).read("or ders")
    assert found["app"] == "other" and found["name"] == "or ders"
    (url, message), = transport.requests
    assert "/data/inputs/restcollector/or%20ders" in url and "?" not in url.split("restcollector/", 1)[1].split("?")[0]


def test_a_name_cannot_leave_its_path_segment():
    transport = Transport(body=ONE)
    collectors(transport).read("../x?y=1 z/#%")
    url = transport.requests[0][0]
    assert "/data/inputs/restcollector/..%2Fx%3Fy%3D1%20z%2F%23%25" in url


def test_a_missing_collector_is_none_and_other_failures_carry_only_the_status():
    assert collectors(Transport(404, b"<response/>")).read("orders") is None
    for status in (401, 403, 500):
        with pytest.raises(cs.CollectorStoreError) as info:
            collectors(Transport(status, b"<response><msg>with-secret-path</msg></response>")).read("orders")
        assert info.value.status == status and "with-secret-path" not in str(info.value)
        assert info.value.__cause__ is None
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(500, b"<response>x</response>")).all()
    assert info.value.status == 500


def test_two_apps_holding_the_name_are_reported_as_ambiguous():
    transport = Transport(body=feed(entry("orders", {"eai:appName": "a"}, app="a"),
                                    entry("orders", {"eai:appName": "b"}, app="b")))
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(transport).read("orders")
    assert info.value.ambiguous is True and "orders" not in str(info.value)


@pytest.mark.parametrize("body", [b"not xml", b"{}", b"", b"<response><entry/></response>"])
def test_a_malformed_answer_is_a_store_failure_with_no_text(body):
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(200, body)).read("orders")
    assert info.value.status == 0
    with pytest.raises(cs.CollectorStoreError):
        collectors(Transport(200, b"not xml")).all()


def test_a_redirect_a_broken_connection_and_a_bad_server_are_failures():
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(302, ONE)).read("orders")
    assert info.value.status == 302
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(error=OSError("boom with-secret-path"))).all()
    assert "boom" not in str(info.value) and info.value.status == 0
    for uri, key in [("http://127.0.0.1:8089", "k"), ("", "k"), (None, "k"), (URI, ""),
                     ("https://127.0.0.1:0", "k"), ("https://127.0.0.1:notaport", "k")]:
        with pytest.raises(cs.CollectorStoreError):
            store.make_collectors(uri, key, Transport())
        with pytest.raises(cs.CollectorStoreError):
            settings_store.make_settings(uri, key, Transport())


# ------------------------------------------------- enable / disable / delete

def route_for_read(app="other"):
    def route(method, url):
        if method == "GET":
            return 200, feed(entry("orders", {"disabled": "0"}, app=app))
        return 200, b"<response/>"
    return route


@pytest.mark.parametrize("call,suffix", [("enable", "/enable"), ("disable", "/disable")])
def test_enable_and_disable_post_to_the_entitys_own_app_not_the_wildcard(call, suffix):
    transport = Transport(route=route_for_read())
    c = collectors(transport)
    getattr(c, call)(c.read("orders"))
    (url, message), = transport.sent("POST")
    assert url.endswith("/servicesNS/nobody/other/data/inputs/restcollector/orders" + suffix)
    assert "/-/" not in url


def test_delete_goes_to_the_entitys_own_app_and_a_404_means_already_gone():
    transport = Transport(route=route_for_read())
    c = collectors(transport)
    c.delete(c.read("orders"))
    (url, message), = transport.sent("DELETE")
    assert url.endswith("/servicesNS/nobody/other/data/inputs/restcollector/orders")

    def route(method, url):
        return (404, b"<response/>") if method == "DELETE" else (200, feed(entry("orders", {})))
    c = collectors(Transport(route=route))
    c.delete(c.read("orders"))
    def route(method, url):
        return (500, b"<response>secret-path</response>") if method == "DELETE" else (200, feed(entry("orders", {})))
    c = collectors(Transport(route=route))
    with pytest.raises(cs.CollectorStoreError) as info:
        c.delete(c.read("orders"))
    assert info.value.status == 500


def test_a_failed_enable_carries_only_the_status():
    def route(method, url):
        return (403, b"<response>x</response>") if method == "POST" else (200, feed(entry("orders", {})))
    c = collectors(Transport(route=route))
    with pytest.raises(cs.CollectorStoreError) as info:
        c.enable(c.read("orders"))
    assert info.value.status == 403


# ------------------------------------------------------------------ clone

def test_a_clone_is_one_conf_write_in_the_source_app_owned_by_nobody_and_disabled():
    transport = Transport(body=b"<response/>")
    source = {"name": "orders", "app": "other", "disabled": False, "content": {}}
    made = collectors(transport).clone(source, "orders-CLONE",
                                       {"collect_url": "https://api.example.com/x", "interval": "300"})
    (url, message), = transport.requests
    assert message["method"] == "POST"
    assert url.split("?")[0].endswith("/servicesNS/nobody/other/configs/conf-inputs")
    sent = form(message)
    assert sent["name"] == "restcollector://orders-CLONE" and sent["disabled"] == "1"
    assert sent["collect_url"] == "https://api.example.com/x" and sent["interval"] == "300"
    assert made["name"] == "orders-CLONE" and made["app"] == "other" and made["disabled"] is True


def test_a_clone_falls_back_to_create_then_disable_only_when_the_conf_write_is_refused():
    calls = []

    def route(method, url):
        calls.append((method, url.split("?")[0]))
        if "configs/conf-inputs" in url:
            return 400, b"<response>no</response>"
        return 200, feed(entry("orders-CLONE", {"disabled": "0"}))
    transport = Transport(route=route)
    collectors(transport).clone({"name": "orders", "app": "other", "disabled": False, "content": {}},
                                "orders-CLONE", {"collect_url": "https://api.example.com/x"})
    posts = [url for method, url in calls if method == "POST"]
    assert posts[0].endswith("configs/conf-inputs")
    assert posts[1].endswith("/servicesNS/nobody/other/data/inputs/restcollector")
    assert posts[2].endswith("/data/inputs/restcollector/orders-CLONE/disable")

    # The copy is created but cannot be disabled: it would run as an enabled duplicate, so it is
    # deleted again and the clone fails with the disable's status.
    calls[:] = []

    def refuse_disable(method, url):
        calls.append((method, url.split("?")[0]))
        if "configs/conf-inputs" in url:
            return 405, b"<response>no</response>"
        if url.split("?")[0].endswith("/disable"):
            return 500, b"<response>no</response>"
        return 200, feed(entry("orders-CLONE", {"disabled": "0"}, app="other"))
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(route=refuse_disable)).clone(
            {"name": "orders", "app": "other", "disabled": False, "content": {}},
            "orders-CLONE", {"collect_url": "https://api.example.com/x"})
    assert info.value.status == 500
    deletes = [url for method, url in calls if method == "DELETE"]
    assert len(deletes) == 1 and deletes[0].rstrip("/").endswith("/servicesNS/nobody/other/data/inputs/restcollector/orders-CLONE")

    for status in (403, 409, 500):
        with pytest.raises(cs.CollectorStoreError) as info:
            collectors(Transport(status, b"<response/>")).clone(
                {"name": "o", "app": "a", "disabled": False, "content": {}}, "o-CLONE", {})
        assert info.value.status == status


# ---------------------------------------------------------------- last runs

def test_a_last_run_record_is_read_by_a_hash_never_a_name(tmp_path):
    runs = store.LastRuns(str(tmp_path))
    assert runs.read("orders") is None
    (tmp_path / core.status_name("restcollector://orders")).write_text(core.encode_last_run(5, True, 7))
    assert core.decode_last_run(runs.read("orders"))["records"] == 7
    for name in ("../orders", "/etc/passwd", "a/../orders", "\ud800", "x" * 5000):
        assert runs.read(name) is None
        runs.forget(name)  # never raises, never leaves the directory
    assert [p.name for p in tmp_path.iterdir()] == [core.status_name("restcollector://orders")]


def test_a_record_over_the_cap_a_directory_or_garbage_bytes_reads_as_none(tmp_path):
    runs = store.LastRuns(str(tmp_path))
    path = tmp_path / core.status_name("restcollector://orders")
    path.write_text("x" * (core.MAX_LAST_RUN_BYTES + 1))
    assert runs.read("orders") is None
    path.write_bytes(b"\xff\xfe\x00")
    assert runs.read("orders") is None
    path.unlink()
    path.mkdir()
    assert runs.read("orders") is None
    assert store.LastRuns(str(tmp_path / "missing")).read("orders") is None


def _files(directory, name):
    stanza = "restcollector://" + name
    return (directory / core.checkpoint_name(stanza), directory / core.status_name(stanza),
            directory / core.running_name(stanza))


def test_forget_removes_the_time_range_and_the_last_run_of_that_name_only(tmp_path):
    runs = store.LastRuns(str(tmp_path))
    checkpoint, record, marker = _files(tmp_path, "orders")
    other = _files(tmp_path, "other")
    for path in (checkpoint, record, marker) + other:
        path.write_text("{}")
    runs.forget("orders")
    assert not checkpoint.exists() and not record.exists()
    # The marker belongs to a process that may still run; another collector's files are its own.
    assert marker.exists() and all(path.exists() for path in other)


def test_forget_of_files_that_are_not_there_is_fine(tmp_path):
    runs = store.LastRuns(str(tmp_path))
    runs.forget("orders")
    runs.forget("orders")
    store.LastRuns(str(tmp_path / "missing")).forget("orders")
    assert list(tmp_path.iterdir()) == []


def test_forget_tries_both_files_and_then_says_one_could_not_be_removed(tmp_path):
    runs = store.LastRuns(str(tmp_path))
    checkpoint, record, _ = _files(tmp_path, "orders")
    checkpoint.mkdir()  # a directory where the file should be: os.remove refuses it
    record.write_text("{}")
    with pytest.raises(OSError):
        runs.forget("orders")
    assert not record.exists()


# ----------------------------------------------------------------- settings

LOGGING = feed(entry("logging", {"loglevel": "DEBUG", "disabled": "0"}, owner="nobody",
                     path="configs/conf-restcollector_settings"))


def test_the_level_is_read_from_one_stanza_and_a_missing_one_is_none():
    transport = Transport(body=LOGGING)
    assert settings_store.make_settings(URI, "k", transport).read_level() == "DEBUG"
    url = transport.requests[0][0]
    assert "configs/conf-restcollector_settings/logging" in url
    assert settings_store.make_settings(URI, "k", Transport(404, b"<response/>")).read_level() is None
    assert settings_store.make_level_reader(URI, "k", Transport(body=LOGGING))() == "DEBUG"
    assert settings_store.make_settings(URI, "k", Transport(body=feed(entry("logging", {"x": "1"})))).read_level() is None


def test_the_level_is_written_to_that_stanza_only_and_failures_carry_only_the_status():
    transport = Transport(body=LOGGING)
    settings_store.make_settings(URI, "k", transport).write_level("WARNING")
    (url, message), = transport.requests
    assert message["method"] == "POST" and "configs/conf-restcollector_settings/logging" in url
    assert form(message) == {"loglevel": "WARNING"}
    with pytest.raises(cs.CollectorStoreError) as info:
        settings_store.make_settings(URI, "k", Transport(403, b"<response>with-secret</response>")).write_level("INFO")
    assert info.value.status == 403 and "with-secret" not in str(info.value)
    with pytest.raises(cs.CollectorStoreError) as info:
        settings_store.make_settings(URI, "k", Transport(error=OSError("boom"))).read_level()
    assert info.value.status == 0


def test_the_caller_is_read_with_their_own_session():
    body = (b'{"entry": [{"content": {"roles": ["admin"], "capabilities": ["x"], "email": "private"}}]}')
    transport = Transport(body=body)
    assert collectors(transport).caller() == {"roles": ["admin"], "capabilities": ["x"]}
    assert "authentication/current-context" in transport.requests[0][0]
    assert settings_store.make_settings(URI, "k", Transport(body=b'{"entry": []}')).caller() == {
        "roles": [], "capabilities": []}
    with pytest.raises(cs.CollectorStoreError):
        collectors(Transport(500, b"x")).caller()


# ------------------------------------------------- create / update / indexes (the form)

def test_create_posts_one_input_to_this_app_owner_nobody_enabled_and_returns_it():
    transport = Transport(body=feed(entry("fresh", {"disabled": "0"}, app="restcollector")))
    made = collectors(transport).create("fresh", {"collect_url": "https://a.example/x", "interval": "60"})
    (url, message), = transport.requests
    assert "/servicesNS/nobody/restcollector/data/inputs/restcollector" in url and message["method"] == "POST"
    assert form(message) == {"name": "fresh", "collect_url": "https://a.example/x", "interval": "60"}
    assert "disabled" not in form(message)
    assert made["name"] == "fresh" and made["app"] == "restcollector" and made["disabled"] is False


def test_update_posts_every_setting_to_the_entry_in_its_own_app_and_a_blank_clears_one():
    transport = Transport(body=b"<response/>")
    entry_ = {"name": "or ders", "app": "other", "disabled": False, "content": {}}
    collectors(transport).update(entry_, {"collect_url": "https://a.example/x", "page_limit": ""})
    (url, message), = transport.requests
    assert "/servicesNS/nobody/other/data/inputs/restcollector/or%20ders" in url and message["method"] == "POST"
    assert form(message) == {"collect_url": "https://a.example/x", "page_limit": ""}


def test_a_refused_write_keeps_splunkds_words_for_a_400_only_and_never_its_path():
    body = b'<response><messages><msg type="ERROR">In handler &apos;x&apos;: collect_url: must name a host ' \
           b'after https:// \xc3\xa9\x07</msg></messages></response>'
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(400, body)).create("n", {"collect_url": "https://a.example"})
    assert info.value.status == 400
    assert info.value.message == "In handler 'x': collect_url: must name a host after https:// ??"
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(500, body)).create("n", {"collect_url": "https://a.example"})
    assert not getattr(info.value, "message", "")
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(400, b"no xml here")).create("n", {})
    assert info.value.message == ""
    long = b"<response><msg>" + b"x" * 5000 + b"</msg></response>"
    with pytest.raises(cs.CollectorStoreError) as info:
        collectors(Transport(400, long)).create("n", {})
    assert len(info.value.message) == 500


def test_indexes_lists_event_indexes_only_with_the_callers_session():
    transport = Transport(body=feed(entry("main", {"datatype": "event"}, path="data/indexes"),
                                    entry("metrics1", {"datatype": "metric"}, path="data/indexes"),
                                    entry("_audit", {}, path="data/indexes")))
    assert collectors(transport).indexes() == ["main", "_audit"]
    (url, message), = transport.requests
    assert "/data/indexes" in url and dict(message["headers"])["Authorization"] == "Splunk sess-key-123"
    with pytest.raises(cs.CollectorStoreError):
        collectors(Transport(500, b"<response/>")).indexes()
