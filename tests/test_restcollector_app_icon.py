"""restcollector ships its own app icon (item 217).

Without static/appIcon*.png Splunk draws its grey "App" placeholder in the app menu, the
launcher and the sidebar. The files come from the MaximumPigs branding set (exchange). Splunk
asks for exact names and sizes (36x36 and 72x72 for the @2x file), and AppInspect checks the
sizes; this catches a missing, mis-sized or corrupt file in the unit stage.
"""
import struct
import zlib
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "apps" / "restcollector" / "static"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Colour type 2 is RGB. The brand set's tiles are opaque: a rounded tile is drawn on a solid
# ground, light for appIcon and dark for appIconAlt, so each reads on whatever menu draws it.
RGB = 2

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
    assert path.is_file(), "restcollector has no static/%s, so Splunk draws its placeholder" % name
    width, height, _ = png_header(path)
    assert (width, height) == (EXPECTED[name], EXPECTED[name])


def corner_luminance(path):
    """Relative luminance (0..1, sRGB without gamma) of the top-left pixel of an 8-bit RGB PNG.

    The corner is the tile's ground colour, which is what the Apps menu shows the icon against.
    Only the first scanline is needed, and its filter byte is 0 (None) or 1 (Sub), which the
    first pixel does not depend on.
    """
    data = path.read_bytes()
    width, height, colour_type = png_header(path)
    assert colour_type == RGB and data[24] == 8, "%s is not 8-bit RGB" % path.name
    idat = b""
    pos = 8
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if kind == b"IDAT":
            idat += data[pos + 8:pos + 8 + length]
        pos += 12 + length
    first = zlib.decompress(idat)[:1 + 3 * width]
    assert first[0] in (0, 1), "unexpected filter %d on the first scanline" % first[0]
    r, g, b = first[1:4]
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_icon_is_an_opaque_rgb_tile(name):
    path = STATIC / name
    assert path.is_file(), "missing static/%s" % name
    assert png_header(path)[2] == RGB


@pytest.mark.parametrize("name", ["appIcon.png", "appIcon_2x.png"])
def test_appicon_is_a_light_tile(name):
    """The sidebar and launcher draw appIcon on the page's own ground in both themes."""
    assert corner_luminance(STATIC / name) > 0.8


@pytest.mark.parametrize("name", ["appIconAlt.png", "appIconAlt_2x.png"])
def test_appiconalt_is_a_dark_tile(name):
    """Splunk draws appIconAlt in the Apps menu, which is white in the light theme. A light mark
    on a transparent ground (the earlier set) vanished there; a dark tile reads on white, and
    its light mark reads on the tile in the near-black dark menu."""
    assert corner_luminance(STATIC / name) < 0.2


def test_no_other_files_in_static():
    """appLogo is deliberately absent: a square mark does not fit the 160x40 banner."""
    found = sorted(p.name for p in STATIC.iterdir()) if STATIC.is_dir() else []
    assert found == sorted(EXPECTED)
