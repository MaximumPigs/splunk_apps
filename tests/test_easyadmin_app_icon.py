"""easyadmin ships its own app icon (item 179).

Without static/appIcon*.png Splunk draws its grey "App" placeholder in the app menu, the
launcher and the sidebar. The files come from the MaximumPigs branding set (check-box). Splunk
asks for exact names and sizes (36x36 and 72x72 for the @2x file), and AppInspect checks the
sizes; this catches a missing, mis-sized or corrupt file in the unit stage.
"""
import struct
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "apps" / "easyadmin" / "static"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Colour type 6 is RGBA: the icons sit on a transparent background so they work on both themes.
RGBA = 6

EXPECTED = {
    "appIcon.png": 36,
    "appIconAlt.png": 36,
    "appIcon_2x.png": 72,
    "appIconAlt_2x.png": 72,
}


def png_header(path):
    """Return (width, height, colour_type) from a PNG's IHDR, or raise AssertionError."""
    data = path.read_bytes()
    assert data[:8] == PNG_SIGNATURE, "%s is not a PNG" % path.name
    assert data[12:16] == b"IHDR", "%s has no IHDR chunk first" % path.name
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def test_header_reader_rejects_a_file_that_is_not_a_png(tmp_path):
    fake = tmp_path / "appIcon.png"
    fake.write_bytes(b"GIF89a" + b"\0" * 40)
    with pytest.raises(AssertionError):
        png_header(fake)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_icon_exists_with_the_size_splunk_asks_for(name):
    path = STATIC / name
    assert path.is_file(), "easyadmin has no static/%s, so Splunk draws its placeholder" % name
    width, height, _ = png_header(path)
    assert (width, height) == (EXPECTED[name], EXPECTED[name])


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_icon_is_transparent_rgba(name):
    path = STATIC / name
    assert path.is_file(), "missing static/%s" % name
    assert png_header(path)[2] == RGBA


def test_no_other_files_in_static():
    """appLogo is deliberately absent: a square mark does not fit the 160x40 banner."""
    found = sorted(p.name for p in STATIC.iterdir()) if STATIC.is_dir() else []
    assert found == sorted(EXPECTED)
