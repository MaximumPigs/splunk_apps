"""The target serves easyadmin's own app icon (item 179).

Splunk Web draws an app's icon from splunkd's ``static`` route for the app. When the app has no
``static/appIcon.png`` that route answers with Splunk's own placeholder image, so the sidebar, the app menu and the
launcher draw the grey "App" placeholder. These tests fetch each file from the target the way Splunk Web
does and compare the bytes with the files in the package, so a package that lost them, or a
deploy that served something else, fails here.
"""

from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[3] / "apps" / "easyadmin" / "static"
NAMES = ["appIcon.png", "appIcon_2x.png", "appIconAlt.png", "appIconAlt_2x.png"]


@pytest.mark.parametrize("name", NAMES)
def test_target_serves_the_icon_unchanged(splunk, name):
    status, _, body = splunk.request_raw(
        "GET", "/servicesNS/nobody/easyadmin/static/%s" % name)
    assert status == 200
    assert body == (STATIC / name).read_bytes()


def test_an_app_without_icons_is_served_splunks_placeholder(splunk):
    """Control: splunkd answers 200 for an app with no icon too, with its own placeholder image.
    So a status check alone proves nothing; this shows the byte comparison above can tell
    easyadmin's mark from the placeholder fillcontinuous (which ships no icon) is served."""
    status, _, body = splunk.request_raw(
        "GET", "/servicesNS/nobody/fillcontinuous/static/appIcon.png")
    assert status == 200
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    assert body != (STATIC / "appIcon.png").read_bytes()
