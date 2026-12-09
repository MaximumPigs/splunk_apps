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
