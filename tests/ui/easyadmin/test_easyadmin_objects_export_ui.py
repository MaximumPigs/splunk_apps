"""UI tests for exporting the selected knowledge objects as .conf files from App management.

Uses easyadmin's own shipped dashboard (``app_management``, which lives in the
app's default folder only), so nothing on the target is created or changed.
"""

import json
import urllib.parse
import zipfile

APP = "easyadmin"
VIEW = "app_management"
OBJECT = "app_management"
ROOT = "#easyadmin-apps"
READY = ROOT + " .ea-grid"
PANEL = ROOT + " .ea-panel"
PATH = "easyadmin/default/data/ui/views/app_management.xml"


def _open(open_view):
    return open_view(APP, VIEW, ready=READY)


def _row(page):
    return page.locator('%s .ea-app[data-app="%s"] .ea-object:has(.ea-object-name:text-is("%s"))' % (ROOT, APP, OBJECT))


def _select(page):
    page.locator(ROOT + " .ea-filter").fill(OBJECT)
    row = _row(page)
    row.wait_for()
    row.locator(".ea-select").check()


def _open_panel(page):
    page.locator(ROOT + ' button[data-fid="export-selected"]').click()
    return page.locator(PANEL)


def _download(page, panel):
    with page.expect_download() as info:
        panel.locator('button[data-fid="objexport-download"]').click()
    download = info.value
    with zipfile.ZipFile(download.path()) as archive:
        return download.suggested_filename, archive.namelist()


def _edge(locator):
    return locator.evaluate("e => getComputedStyle(e).borderLeftColor")


def test_no_export_button_until_something_is_ticked_then_the_panel_has_the_defaults(open_view, shot):
    page = _open(open_view)
    assert page.locator(ROOT + ' button[data-fid="export-selected"]').count() == 0
    _select(page)
    panel = _open_panel(page)
    assert panel.locator("#ea-panel-title").inner_text() == "Export 1 selected object"
    assert panel.locator('input[data-fid="objexport-local"]').is_checked()
    assert panel.locator('input[data-fid="objexport-bundle"]').is_checked()
    assert not panel.locator('input[data-fid="objexport-perms"]').is_checked()
    shot(page, "app_management_objects_export_panel")


def test_download_is_a_zip_of_the_view_and_the_default_fallback_is_a_warning(open_view, shot):
    page = _open(open_view)
    _select(page)
    panel = _open_panel(page)
    # Item 174: the endpoint sends the zip itself as an attachment (no base64 decoded in the page).
    answers = []
    page.on("response", lambda r: answers.append(r) if r.request.method == "POST" and "/easyadmin/apps" in r.url else None)
    name, names = _download(page, panel)
    assert name == "easyadmin-knowledge-objects.zip"
    assert len(answers) == 1, [a.url for a in answers]
    assert answers[0].headers["content-disposition"] == 'attachment; filename="%s"' % name
    assert names == [PATH]
    status = panel.locator('[data-fid="objexport-status"]')
    status.wait_for()
    assert "Downloaded easyadmin-knowledge-objects.zip (1 object, 1 file" in status.inner_text()
    warning = panel.locator('[data-fid="objexport-warning"]')
    warning.wait_for()
    text = warning.inner_text()
    assert "No local settings were found for 1 object" in text and OBJECT in text
    # The warning must not look like the success message beside it (amber, not green).
    assert _edge(warning) != _edge(status)
    shot(page, "app_management_objects_export_done")


def test_merged_with_permissions_still_downloads_the_view_under_default(open_view):
    page = _open(open_view)
    _select(page)
    panel = _open_panel(page)
    panel.locator('input[data-fid="objexport-merged"]').check()
    panel.locator('input[data-fid="objexport-each"]').check()
    panel.locator('input[data-fid="objexport-perms"]').check()
    _name, names = _download(page, panel)
    assert PATH in names
    # The app-wide "[]" stanza of default.meta is never exported; any entry present is the view's own.
    assert all(n == PATH or n.startswith("easyadmin/metadata/") for n in names)
    assert panel.locator('[data-fid="objexport-warning"]').count() == 0


def test_cancel_returns_focus_to_the_export_button(open_view):
    page = _open(open_view)
    _select(page)
    panel = _open_panel(page)
    panel.locator('button[data-fid="objexport-cancel"]').click()
    assert page.locator(PANEL).count() == 0
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "export-selected"


def test_an_export_over_the_request_cap_is_refused_in_the_panel_and_nothing_is_sent(web, page, shot):
    # The page's own 16 MB cap cannot be reached through the UI; ?ea_max_request_bytes lowers it.
    # The body for one object is about 150 bytes, so a cap of 100 refuses it.
    web.open(page, "/app/%s/%s?ea_max_request_bytes=100" % (APP, VIEW), READY)
    posts = []
    downloads = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/easyadmin/apps" in r.url else None)
    page.on("download", lambda d: downloads.append(d))
    _select(page)
    panel = _open_panel(page)
    panel.locator('input[data-fid="objexport-merged"]').check()
    panel.locator('button[data-fid="objexport-download"]').click()

    status = panel.locator('[data-fid="objexport-status"]')
    status.wait_for()
    text = status.inner_text()
    assert text.startswith("Nothing was exported. This export is ")
    assert text.endswith(" bytes, and one export can send at most 100 bytes. Export fewer objects at a time.")
    assert status.get_attribute("role") == "alert"
    # Nothing was uploaded or downloaded, and the person's work is as they left it: the panel is
    # open, their choice kept, the selection kept, and Download can be pressed again.
    page.wait_for_timeout(500)
    assert posts == [] and downloads == []
    assert panel.locator('input[data-fid="objexport-merged"]').is_checked()
    assert panel.locator('button[data-fid="objexport-download"]').is_enabled()
    assert panel.locator('button[data-fid="objexport-download"]').inner_text() == "Download"
    assert panel.locator("#ea-panel-title").inner_text() == "Export 1 selected object"
    assert page.locator(ROOT + " .ea-selection strong").inner_text() == "1 object selected"
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "objexport-download"
    shot(page, "app_management_objects_export_refused")

    # The refusal states the size of this selection: clearing the selection beside the open panel
    # takes it away rather than leave a size that is no longer true.
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()
    assert panel.locator("#ea-panel-title").inner_text() == "Export 0 selected objects"
    assert panel.locator('[data-fid="objexport-status"]').count() == 0
    assert posts == [] and downloads == []


def test_an_export_within_the_request_cap_still_downloads(web, page):
    web.open(page, "/app/%s/%s?ea_max_request_bytes=1000" % (APP, VIEW), READY)
    _select(page)
    panel = _open_panel(page)
    _name, names = _download(page, panel)
    assert names == [PATH]
    assert not panel.locator('[data-fid="objexport-status"]').inner_text().startswith("Nothing was exported")


CAP_APP = "eaexportcap"
CAP_OBJECTS = 2001   # one more than one export holds
LIMIT = "One export can hold at most 2000 objects: %d are selected. Export fewer objects at a time."
# The limit message's background in each palette (--ea-error-bg in easyadmin_apps.css).
ERROR_BG = {"light": "rgb(253, 236, 234)", "dark": "rgb(74, 31, 28)"}


def _draw_palette(page, theme):
    """Draw the page's own content in ``theme`` by setting the class the page sets itself.

    ?theme= alone does not do it: the page follows the signed-in user's saved theme, so on a box
    whose user prefers dark the first "light" shot of this limit came out dark (item 171's review)."""
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])


def _background(locator):
    return locator.evaluate("node => getComputedStyle(node).backgroundColor")


def _with_a_large_app(model):
    """The real model plus one synthetic app of CAP_OBJECTS objects cloned from a real common-type
    object, as the filter perf probe does. The synthetic objects exist only in this page."""
    common = {t["id"] for t in model["types"] if t.get("common")}
    template = next(o for o in model["objects"] if o["type"] in common)
    app_template = next(a for a in model["apps"] if a.get("target") and not a.get("builtin"))
    app = dict(app_template, name=CAP_APP, label="Export cap", builtin=False, target=True)
    objects = []
    for i in range(CAP_OBJECTS):
        obj = json.loads(json.dumps(template))
        obj.update(name="cap_obj_%04d" % i, app=CAP_APP, key="%s|cap|%s|cap_obj_%04d" % (obj["type"], CAP_APP, i))
        if isinstance(obj.get("acl"), dict):
            obj["acl"]["app"] = CAP_APP
        objects.append(obj)
    return dict(model, apps=model["apps"] + [app], objects=model["objects"] + objects)


def _stub_a_large_app(page):
    def handle(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        response = route.fetch()
        route.fulfill(response=response, body=json.dumps(_with_a_large_app(response.json())),
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/apps?**", handle)


def test_an_export_of_more_than_2000_objects_is_refused_in_the_panel_as_it_is_selected(open_view, page, shot):
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/easyadmin/apps" in r.url else None)
    _stub_a_large_app(page)
    page.set_default_timeout(60000)
    open_view(APP, VIEW, theme="light", ready=READY)
    # The premise: the synthetic app is on the page with every one of its objects.
    box = page.locator('%s .ea-app[data-app="%s"]' % (ROOT, CAP_APP))
    box.wait_for()
    assert box.locator(".ea-object").count() == CAP_OBJECTS
    box.locator(".ea-select-app").check()

    panel = _open_panel(page)
    assert panel.locator("#ea-panel-title").inner_text() == "Export 2001 selected objects"
    limit = panel.locator('[data-fid="objexport-limit"]')
    assert limit.inner_text() == LIMIT % 2001
    assert limit.get_attribute("role") == "alert"
    download = panel.locator('button[data-fid="objexport-download"]')
    assert download.is_disabled()
    assert download.get_attribute("aria-describedby") == limit.get_attribute("id") == "ea-objexport-limit"
    assert panel.locator('button[data-fid="objexport-cancel"]').is_enabled()
    _draw_palette(page, "light")
    assert _background(limit) == ERROR_BG["light"]
    shot(page, "app_management_objects_export_over_limit")

    # Unticking one object beside the open panel brings the selection to the limit: the message
    # goes and Download works again, with no need to close and reopen the panel.
    box.locator(".ea-object .ea-select").first.uncheck()
    assert panel.locator("#ea-panel-title").inner_text() == "Export 2000 selected objects"
    assert panel.locator('[data-fid="objexport-limit"]').count() == 0
    assert download.is_enabled()
    assert download.get_attribute("aria-describedby") is None

    # And ticking it again brings the message back.
    box.locator(".ea-object .ea-select").first.check()
    assert panel.locator('[data-fid="objexport-limit"]').inner_text() == LIMIT % 2001
    assert page.locator(PANEL + ' button[data-fid="objexport-download"]').is_disabled()
    # Download is never pressed for the synthetic objects, and nothing was sent.
    page.wait_for_timeout(300)
    assert posts == []


def test_the_export_limit_message_reads_in_the_dark_theme(open_view, page, shot):
    _stub_a_large_app(page)
    page.set_default_timeout(60000)
    open_view(APP, VIEW, theme="dark", ready=READY)
    box = page.locator('%s .ea-app[data-app="%s"]' % (ROOT, CAP_APP))
    box.wait_for()
    box.locator(".ea-select-app").check()
    panel = _open_panel(page)
    limit = panel.locator('[data-fid="objexport-limit"]')
    assert limit.inner_text() == LIMIT % 2001
    assert panel.locator('button[data-fid="objexport-download"]').is_disabled()
    _draw_palette(page, "dark")
    assert _background(limit) == ERROR_BG["dark"]
    shot(page, "app_management_objects_export_over_limit_dark")
