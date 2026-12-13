"""The shipped easyadmin code must not decode base64 into bytes for a download (item 174).

Browsers' heuristic malware scanning flags base64 text -> atob -> Uint8Array ->
Blob -> click() as the signature of HTML smuggling. The exports are sent as the
file itself, so none of that is needed in the page, and the server no longer
base64-encodes the archives into JSON.
"""

import os
import re

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apps", "easyadmin")
STATIC = os.path.join(APP, "appserver", "static")
BIN = os.path.join(APP, "bin")

FORBIDDEN_IN_PAGES = re.compile(r"\batob\b|\bbtoa\b|\bUint8Array\b|saveBase64|fromCharCode")


def _read(folder, name):
    with open(os.path.join(folder, name), encoding="utf-8") as handle:
        return handle.read()


def test_no_page_script_decodes_base64_into_bytes():
    for name in sorted(os.listdir(STATIC)):
        if name.endswith(".js"):
            assert not FORBIDDEN_IN_PAGES.search(_read(STATIC, name)), name


def test_the_page_that_downloads_has_no_byte_copy_loop():
    # easyadmin_common.js counts code points with charCodeAt, which decodes nothing; the page that
    # saves the exports must not have the byte-by-byte copy the detection looks for.
    assert "charCodeAt" not in _read(STATIC, "easyadmin_apps.js")


def test_the_export_cores_do_not_base64_encode_the_archive():
    for name in ("easyadmin_export_core.py", "easyadmin_objects_export_core.py", "easyadmin_apps_core.py"):
        assert not re.search(r"^\s*import base64|b64encode", _read(BIN, name), re.M), name
