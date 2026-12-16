"""UI tests for exporting an app as a .spl package from the App management page.

Exports easyadmin itself: it is installed everywhere these tests run, and its
own version is on the page. Nothing on the target changes.
"""

import io
import re
import tarfile

APP = "easyadmin"
VIEW = "app_management"
ROOT = "#easyadmin-apps"
READY = ROOT + " .ea-grid"
BOX = ROOT + ' .ea-app[data-app="%s"]' % APP
PANEL = ROOT + " .ea-panel"


def _open(open_view):
    return open_view(APP, VIEW, ready=READY)


def _download(page, merge, contents="all", fmt="spl"):
    page.locator(BOX + " .ea-export").click()
    panel = page.locator(PANEL)
    panel.locator('input[data-fid="export-%s"]' % ("merge" if merge else "keep")).check()
    panel.locator('input[data-fid="export-%s"]' % contents).check()
    panel.locator('input[data-fid="export-%s"]' % fmt).check()
    with page.expect_download() as info:
        panel.locator('button[data-fid="export-download"]').click()
    download = info.value
    with tarfile.open(fileobj=io.BytesIO(open(download.path(), "rb").read()), mode="r:gz") as tar:
        names = [m.name for m in tar.getmembers()]
    return download.suggested_filename, names


def test_merged_download_is_named_for_the_version_and_has_no_local_folder(open_view, shot):
    page = _open(open_view)
    page.locator(BOX + " .ea-export").click()
    panel = page.locator(PANEL)
    assert panel.locator("#ea-panel-title").inner_text().startswith("Export ")
    assert panel.locator('input[data-fid="export-merge"]').is_checked()
    assert panel.locator('input[data-fid="export-all"]').is_checked()
    assert panel.locator('input[data-fid="export-spl"]').is_checked()
    shot(page, "app_management_export_panel")
    # Item 174: the endpoint sends the file itself as an attachment (no base64 decoded in the page).
    answers = []
    page.on("response", lambda r: answers.append(r) if "export=" in r.url else None)
    name, names = _download(page, merge=True)
    assert re.fullmatch(r"easyadmin-\d+\.\d+\.\d+\.spl", name)
    assert len(answers) == 1, [a.url for a in answers]
    assert answers[0].headers["content-disposition"] == 'attachment; filename="%s"' % name
    assert "no-store" in answers[0].headers["cache-control"]
    assert "easyadmin/default/app.conf" in names
    assert not [n for n in names if n.startswith("easyadmin/local")]
    status = page.locator(PANEL + ' [data-fid="export-status"]')
    status.wait_for()
    message = status.inner_text()
    assert "Downloaded %s" % name in message
    # An installed app holds compiled Python: counted in one phrase, never listed file by file.
    assert "__pycache__" not in message
    shot(page, "app_management_export_done")


def test_keeping_local_downloads_the_same_name_with_the_folder_as_it_is(open_view):
    page = _open(open_view)
    name, names = _download(page, merge=False)
    assert re.fullmatch(r"easyadmin-\d+\.\d+\.\d+\.spl", name)
    assert "easyadmin/default/app.conf" in names
    assert not [n for n in names if "__pycache__" in n or n.endswith("passwords.conf")]


def test_configuration_only_tgz_download(open_view, shot):
    page = _open(open_view)
    page.locator(BOX + " .ea-export").click()
    shot(page, "app_management_export_panel_choices")
    name, names = _download(page, merge=True, contents="config", fmt="tgz")
    assert re.fullmatch(r"easyadmin-\d+\.\d+\.\d+\.tgz", name)
    assert "easyadmin/default/app.conf" in names and "easyadmin/metadata/default.meta" in names
    assert not [n for n in names if n.startswith(("easyadmin/bin", "easyadmin/appserver"))]
    status = page.locator(PANEL + ' [data-fid="export-status"]')
    status.wait_for()
    assert "Configuration only" in status.inner_text()


def test_no_export_button_on_a_staged_new_app_or_the_system_box(open_view):
    page = _open(open_view)
    assert page.locator(ROOT + ' .ea-app[data-app="system"] .ea-export').count() == 0
    page.locator(ROOT + ' button[data-fid="new-app"]').click()
    page.locator(PANEL + ' input[data-fid="newapp-name"]').fill("easyadmin_ui_export_new")
    page.locator(PANEL + ' input[data-fid="newapp-label"]').fill("UI Export New App")
    page.locator(PANEL + ' button[data-fid="newapp-stage"]').click()
    staged = page.locator(ROOT + ' .ea-app[data-app="easyadmin_ui_export_new"]')
    staged.wait_for()
    assert staged.locator(".ea-export").count() == 0
    assert page.locator(BOX + " .ea-export").count() == 1


def test_cancel_returns_focus_to_the_export_button(open_view):
    page = _open(open_view)
    button = page.locator(BOX + " .ea-export")
    button.click()
    page.locator(PANEL + ' button[data-fid="export-cancel"]').click()
    assert page.locator(PANEL).count() == 0
    assert page.evaluate("document.activeElement.getAttribute('data-fid')") == "export:" + APP
