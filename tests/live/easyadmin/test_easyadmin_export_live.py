"""Live tests for exporting an app as <app>-<version>.spl (GET /services/easyadmin/apps?export=).

The archive is read from the real app folder on the Splunk host, so these
tests check what is in it against what splunkd wrote. A throwaway macro is
created in ``launcher`` (which writes launcher/local/macros.conf) and deleted
afterwards; no app is created or deleted, which would need a restart. A
second macro is private to a sandbox user: it lives in etc/users, so it must
never be in the package.
"""

import io
import json
import tarfile
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

import easyadmin_live_support as support

ENDPOINT = "/services/easyadmin/apps"
APP = "launcher"


def q(name):
    return urllib.parse.quote(name, safe="")


def export(splunk, params, **kw):
    """One export, sent as the file itself (item 174): the summary dict, with the archive as ``.data``."""
    return support.export_file(splunk, "GET", ENDPOINT, params, **kw)


def files_of(result):
    with tarfile.open(fileobj=io.BytesIO(result.data), mode="r:gz") as tar:
        return {m.name: tar.extractfile(m).read().decode("utf-8", "replace") for m in tar.getmembers() if m.isfile()}


@pytest.fixture
def macros(splunk, sandbox):
    """A shared macro in launcher/local, and one private to a sandbox user."""
    stamp = int(time.time() * 1000)
    shared, private = "easyadmin_live_export_%d" % stamp, "easyadmin_live_export_private_%d" % stamp
    user, _password = sandbox.create_user(roles=["user"], label="easyadmin_export_owner")
    made = []
    try:
        splunk.request("POST", "/servicesNS/nobody/%s/admin/macros" % APP,
                       {"name": shared, "definition": "index=easyadmin_live_export_shared"})
        made.append("/servicesNS/nobody/%s/admin/macros/%s" % (APP, q(shared)))
        splunk.request("POST", "/servicesNS/%s/%s/admin/macros" % (q(user), APP),
                       {"name": private, "definition": "index=easyadmin_live_export_private"})
        made.append("/servicesNS/%s/%s/admin/macros/%s" % (q(user), APP, q(private)))
        yield shared, private
    finally:
        for path in made:
            try:
                splunk.request("DELETE", path)
            except SplunkError:
                pass


def test_merged_export_folds_local_into_default(splunk, macros):
    shared, private = macros
    body = export(splunk, {"export": APP, "merge": "1"})
    # launcher's app.conf sets no version on 10.6.1, so its package is named for the app alone.
    version = splunk.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["content"].get("version")
    assert body["filename"] == ("%s-%s.spl" % (APP, version) if version else "%s.spl" % APP)
    assert body["merged"] is True
    files = files_of(body)
    assert "[%s]" % shared in files["%s/default/macros.conf" % APP]
    assert not [n for n in files if n.startswith("%s/local/" % APP) or n.endswith("local.meta")]
    assert not any(private in text for text in files.values())
    assert not [n for n in files if n.endswith("passwords.conf") or "__pycache__" in n]


def test_unmerged_export_keeps_local_as_its_own_folder(splunk, macros):
    shared, private = macros
    body = export(splunk, {"export": APP, "merge": "0"})
    files = files_of(body)
    assert body["merged"] is False
    assert "[%s]" % shared in files["%s/local/macros.conf" % APP]
    assert "%s/default/app.conf" % APP in files
    assert not any(private in text for text in files.values())


def test_the_package_is_named_for_the_version_splunkd_reports(splunk):
    version = splunk.request("GET", "/services/apps/local/easyadmin")["entry"][0]["content"]["version"]
    body = export(splunk, {"export": "easyadmin", "merge": "1"})
    assert body["filename"] == "easyadmin-%s.spl" % version
    files = files_of(body)
    assert "easyadmin/default/app.conf" in files and "easyadmin/bin/easyadmin_export_core.py" in files
    assert not [n for n in files if n.startswith("easyadmin/local/")]


def test_the_export_is_the_archive_itself_with_download_headers_and_errors_stay_json(splunk):
    """Item 174: not base64 in JSON (what a browser's malware heuristics flag), the file with its headers."""
    status, headers, body = support.request_file(splunk, "GET", ENDPOINT, {"export": "easyadmin", "merge": "1"})
    assert status == 200 and body[:2] == b"\x1f\x8b", body[:40]
    version = splunk.request("GET", "/services/apps/local/easyadmin")["entry"][0]["content"]["version"]
    assert headers["content-type"].split(";")[0] == "application/gzip"
    assert headers["content-disposition"] == 'attachment; filename="easyadmin-%s.spl"' % version
    assert "no-store" in headers["cache-control"].split(", ") and headers["x-content-type-options"] == "nosniff"
    summary = json.loads(headers["x-easyadmin-export"])
    assert summary["bytes"] == len(body) and "data" not in summary and summary["excluded_compiled"] >= 0
    # A refusal is still JSON, with no download headers (SplunkError carries the answer's headers).
    with pytest.raises(SplunkError) as caught:
        support.request_file(splunk, "GET", ENDPOINT, {"export": "easyadmin_no_such_app"})
    assert caught.value.status == 404
    # The headers really arrived (an empty mapping would make the absence checks pass vacuously).
    assert caught.value.headers.get("content-type", "").split(";")[0] == "application/json"
    assert caught.value.headers.get("content-disposition") is None
    assert caught.value.headers.get("x-easyadmin-export") is None
    assert json.loads(caught.value.body)["messages"][0]["text"].startswith("No app named")


def test_an_app_that_is_not_listed_or_a_bad_request_is_refused(splunk):
    for params, status in (({"export": "easyadmin_no_such_app"}, 404), ({"export": ".."}, 400),
                           ({"export": "a/b"}, 400), ({"export": APP, "merge": "2"}, 400),
                           ({"export": APP, "contents": "x"}, 400), ({"export": APP, "format": "zip"}, 400)):
        with pytest.raises(SplunkError) as caught:
            splunk.request("GET", ENDPOINT, params)
        assert caught.value.status == status, params


def test_a_user_without_admin_all_objects_is_refused_and_the_model_says_so(splunk, sandbox):
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_export_ro")
    client = splunk.as_user(user, password)
    with pytest.raises(SplunkError) as caught:
        client.request("GET", ENDPOINT, {"export": APP})
    assert caught.value.status == 403
    assert client.request("GET", ENDPOINT)["can_export"] is False
    assert splunk.request("GET", ENDPOINT)["can_export"] is True


def test_the_search_app_exports_or_is_refused_cleanly_by_size(splunk):
    """The largest built-in app: either a valid package or a clean 413, never a crash."""
    started = time.time()
    try:
        body = export(splunk, {"export": "search", "merge": "1"}, timeout=300)
    except SplunkError as error:
        assert error.status == 413
        print("search export refused: %s" % error)
        return
    files = files_of(body)
    assert "search/default/app.conf" in files
    print("search export: %d files, %d bytes, %.1fs" % (body["files"], body["bytes"], time.time() - started))


CONFIG_FOLDERS = ("default", "local", "metadata", "lookups")


def test_config_only_export_holds_only_configuration_folders(splunk):
    """The search app has lookups/ (CSV and .kmz): they come along, bin/ and appserver/ do not."""
    params = {"export": "search", "merge": "0"}
    try:
        full = files_of(export(splunk, dict(params, contents="all"), timeout=300))
    except SplunkError as error:
        assert error.status == 413
        full = None
    body = export(splunk, dict(params, contents="config"), timeout=300)
    assert body["contents"] == "config" and body["format"] == "spl"
    config = files_of(body)
    assert "search/lookups/geo_attr_us_states.csv" in config and "search/default/app.conf" in config
    assert not [n for n in config if n.split("/")[1] not in CONFIG_FOLDERS]
    assert not [n for n in config if n.startswith(("search/appserver/", "search/bin/"))]
    if full is not None:
        assert set(config) == {n for n in full if n.split("/")[1] in CONFIG_FOLDERS}
        assert any(n.startswith("search/appserver/") for n in full), "precondition: the full export has appserver/"


def test_config_only_export_of_easyadmin_has_no_scripts(splunk):
    body = export(splunk, {"export": "easyadmin", "merge": "1", "contents": "config"})
    assert body["contents"] == "config"
    files = files_of(body)
    assert "easyadmin/default/app.conf" in files and "easyadmin/metadata/default.meta" in files
    for gone in ("bin/", "appserver/", "README.md", "app.manifest"):
        assert not [n for n in files if n.startswith("easyadmin/" + gone)], gone
    assert not [n for n in files if n.startswith("easyadmin/local/")]


def test_tgz_format_is_the_same_package_named_tgz(splunk):
    version = splunk.request("GET", "/services/apps/local/easyadmin")["entry"][0]["content"]["version"]
    tgz = export(splunk, {"export": "easyadmin", "merge": "1", "format": "tgz"})
    spl = export(splunk, {"export": "easyadmin", "merge": "1", "format": "spl"})
    assert tgz["filename"] == "easyadmin-%s.tgz" % version and tgz["format"] == "tgz"
    assert spl["filename"] == "easyadmin-%s.spl" % version
    assert tgz.data == spl.data
    assert "easyadmin/default/app.conf" in files_of(tgz)


INSTALL_STATE_KEYS = ("is_configured", "state", "install_source_checksum", "install_source_local_checksum")


def install_section(text):
    """The [install] settings of conf text, read the way the export reads them."""
    from easyadmin_conf_core import parse_conf
    return dict(parse_conf(text)).get("install", {})


@pytest.fixture
def configured_app(splunk):
    """easyadmin marked as set up: splunkd writes [install] is_configured = 1 to its local/app.conf.

    Marking an app configured needs no restart. Resetting it leaves is_configured = 0 in local/app.conf,
    which changes nothing for the app. The app's default/app.conf sets is_configured = false.
    """
    splunk.request("POST", "/services/apps/local/easyadmin", {"configured": "1"})
    try:
        yield
    finally:
        splunk.request("POST", "/services/apps/local/easyadmin", {"configured": "0"})


def test_merged_export_drops_the_install_state_of_this_instance(splunk, configured_app):
    # A local is_configured = true merged into default would fail AppInspect's check_that_setup_has_not_been_performed.
    unmerged = files_of(export(splunk, {"export": "easyadmin", "merge": "0"}))
    merged = files_of(export(splunk, {"export": "easyadmin", "merge": "1"}))
    assert install_section(unmerged["easyadmin/local/app.conf"]).get("is_configured") == "1", "precondition"
    shipped = install_section(unmerged["easyadmin/default/app.conf"])
    packaged = install_section(merged["easyadmin/default/app.conf"])
    for key in INSTALL_STATE_KEYS:
        assert packaged.get(key) == shipped.get(key), key
    assert not [n for n in merged if n.startswith("easyadmin/local/")]
