"""Every Splunkbase listing fits the submission form, and Easy Admin's names every page it has.

The limits were checked for restcollector's listing only, so Easy Admin's summary grew past the
form's cap unnoticed, and a page added to its menu never reached the listing (item 394).
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import easyadmin_apps_core
import pytest

ROOT = Path(__file__).resolve().parents[1]
LISTINGS = sorted((ROOT / "splunkbase").glob("*/listing.md"))
UI = ROOT / "apps" / "easyadmin" / "default" / "data" / "ui"


def listing_field(path, title):
    """A field's text as it is pasted: under its banner, without the guidance above the dashed rule."""
    text = path.read_text(encoding="ascii")
    match = re.search(r"^%s  \([^)]*\)\n=+\n(.*?)(?=^={20,}\n[A-Z ]+  \(|\Z)" % re.escape(title), text,
                      flags=re.M | re.S)
    assert match, "no %s field" % title
    body = match.group(1)
    if "\n" + "-" * 79 + "\n" in body:
        body = body.split("\n" + "-" * 79 + "\n", 1)[1]
    return body.strip()


def test_there_is_a_listing_for_every_app():
    # A glob that finds nothing would leave the limit test with no cases, which passes.
    apps = sorted(path.name for path in (ROOT / "apps").iterdir() if (path / "default" / "app.conf").is_file())
    assert apps
    assert [path.parent.name for path in LISTINGS] == apps


@pytest.mark.parametrize("field, limit", [("SUMMARY", 3000), ("SHORT DESCRIPTION", 380)])
@pytest.mark.parametrize("path", LISTINGS, ids=lambda path: path.parent.name)
def test_the_listing_fits_the_form(path, field, limit):
    text = listing_field(path, field)
    assert text
    assert len(text) <= limit, "%s is %d characters, the form takes %d" % (field, len(text), limit)


@pytest.mark.parametrize("field", ["SUMMARY", "DETAILS"])
def test_easyadmins_listing_names_every_page_in_its_menu(field):
    # On one line, so a re-wrap that splits a page's name changes nothing.
    text = " ".join(listing_field(ROOT / "splunkbase" / "easyadmin" / "listing.md", field).split())
    views = [view.get("name") for view in ET.parse(UI / "nav" / "default.xml").iter("view")]
    assert views
    for view in views:
        label = ET.parse(UI / "views" / (view + ".xml")).findtext("label")
        assert label in text, label


@pytest.mark.parametrize("field", ["SUMMARY", "DETAILS"])
def test_easyadmins_listing_covers_configuration_precedence(field):
    # A tab of App management, so the menu does not name it.
    text = " ".join(listing_field(ROOT / "splunkbase" / "easyadmin" / "listing.md", field).split())
    assert "Configuration precedence" in text


def test_easyadmins_listing_names_every_type_that_cannot_be_disabled():
    # The types come from the app's own table: the listing offers Disable and Enable without
    # saying in the same place that some objects have neither.
    text = " ".join(listing_field(ROOT / "splunkbase" / "easyadmin" / "listing.md", "DETAILS").split())
    bullets = [bullet for bullet in text.split(" - ") if "cannot be disabled or enabled here" in bullet]
    assert len(bullets) == 1, bullets
    fixed = [entry["label"].lower() for entry in easyadmin_apps_core.TYPES.values() if not entry["toggle"]]
    assert fixed
    assert [label for label in fixed if label not in bullets[0].lower()] == []
