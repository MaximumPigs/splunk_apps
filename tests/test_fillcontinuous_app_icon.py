"""fillcontinuous ships its own app icon (item 282).

Without static/appIcon*.png Splunk has only its grey "App" placeholder for the app. The app
has no pages (is_visible = false), so Splunk Web draws the icon nowhere today (Manage Apps shows
no icons; the Apps menu and home page list only visible apps), but splunkd serves the files
for anything that asks. The files come from the MaximumPigs branding set (clock). Splunk asks
for exact names and sizes (36x36, and 72x72 for the @2x file), and AppInspect checks the sizes;
this catches a missing, mis-sized or corrupt file in the unit stage.
"""
import struct
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "apps" / "fillcontinuous" / "static"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Colour type 2 is RGB: the clock tiles are opaque, so they carry no alpha channel. An RGB
# PNG can still mark one colour transparent with a tRNS chunk, so opaque also means no tRNS.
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


def chunk_types(path):
    """Return the type of every chunk in a PNG, in file order."""
    data = path.read_bytes()
    types, offset = [], len(PNG_SIGNATURE)
    while offset + 8 <= len(data):
        (length,) = struct.unpack(">I", data[offset:offset + 4])
        types.append(data[offset + 4:offset + 8].decode("latin-1"))
        offset += 12 + length  # length, type, data, CRC
    return types


def is_opaque_rgb(path):
    return png_header(path)[2] == RGB and "tRNS" not in chunk_types(path)


def test_opacity_check_rejects_an_rgb_tile_with_a_transparent_colour(tmp_path):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + b"\0\0\0\0"  # CRC is not read
    ihdr = struct.pack(">IIBBBBB", 36, 36, 8, RGB, 0, 0, 0)
    tile = tmp_path / "appIcon.png"
    tile.write_bytes(PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"IEND", b""))
    assert is_opaque_rgb(tile)
    tile.write_bytes(PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"tRNS", b"\0" * 6)
                     + chunk(b"IEND", b""))
    assert not is_opaque_rgb(tile)


def test_header_reader_rejects_a_file_that_is_not_a_png(tmp_path):
    fake = tmp_path / "appIcon.png"
    fake.write_bytes(b"GIF89a" + b"\0" * 40)
    with pytest.raises(AssertionError):
        png_header(fake)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_icon_exists_with_the_size_splunk_asks_for(name):
    path = STATIC / name
    assert path.is_file(), "fillcontinuous has no static/%s, so Splunk draws its placeholder" % name
    width, height, _ = png_header(path)
    assert (width, height) == (EXPECTED[name], EXPECTED[name])


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_icon_is_an_opaque_rgb_tile(name):
    path = STATIC / name
    assert path.is_file(), "missing static/%s" % name
    assert png_header(path)[2] == RGB, "static/%s is not an RGB PNG" % name
    assert "tRNS" not in chunk_types(path), "static/%s marks a colour transparent" % name


def test_no_other_files_in_static():
    """appLogo is deliberately absent: a square tile does not fit the 160x40 banner."""
    found = sorted(p.name for p in STATIC.iterdir()) if STATIC.is_dir() else []
    assert found == sorted(EXPECTED)
