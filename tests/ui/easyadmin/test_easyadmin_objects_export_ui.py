"""UI tests for exporting the selected knowledge objects as .conf files from App management.

Uses easyadmin's own shipped dashboard (``app_management``, which lives in the
app's default folder only), so nothing on the target is created or changed.
"""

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
    name, names = _download(page, panel)
    assert name == "easyadmin-knowledge-objects.zip"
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
