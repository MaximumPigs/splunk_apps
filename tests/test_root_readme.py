"""The repository's front page keeps up with Easy Admin's pages and with the page-script tests.

Both had fallen behind: two pages added after the Apps table was written were never put in it,
and the testing section did not mention restcollector's page tests (item 371).
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import test_easyadmin_page_scripts as easyadmin_pages
import test_restcollector_page_scripts as restcollector_pages

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
UI = ROOT / "apps" / "easyadmin" / "default" / "data" / "ui"


def test_the_easyadmin_row_names_every_page_in_its_menu():
    rows = [line for line in README.splitlines() if line.startswith("| [`easyadmin`]")]
    assert len(rows) == 1
    views = [view.get("name") for view in ET.parse(UI / "nav" / "default.xml").iter("view")]
    assert views
    for view in views:
        label = ET.parse(UI / "views" / (view + ".xml")).findtext("label")
        assert label in rows[0], label


def section(heading):
    """The text under a heading, up to the next one, on one line so a re-wrap changes nothing."""
    found = re.search(r"^%s\n(.*?)(?=^##)" % re.escape(heading), README, flags=re.M | re.S)
    return " ".join(found.group(1).split())


def test_the_page_script_section_names_both_apps_tests_and_harnesses():
    text = section("### Page-script tests")
    for path in ("tests/test_easyadmin_page_scripts.py", "tests/js/easyadmin_page_harness.js",
                 "tests/test_easyadmin_recent_changes.py",
                 "tests/test_restcollector_page_scripts.py", "tests/js/restcollector_page_harness.js"):
        assert (ROOT / path).is_file(), path
        assert path in text, path


def test_the_page_script_section_lists_the_pages_the_tests_load():
    """Taken from the tests' own tables: Index management was loaded before the README said so."""
    text = section("### Page-script tests")
    easyadmin = [view.replace("_management", "").capitalize() for view in easyadmin_pages.PAGES]
    assert "loads the %s and %s management pages" % (", ".join(easyadmin[:-1]), easyadmin[-1]) in text
    restcollector = [view.capitalize() for view in restcollector_pages.PAGES]
    assert "loads the %s pages" % " and ".join(restcollector) in text


def test_the_ci_section_says_both_apps_page_script_tests_need_node():
    assert "the Easy Admin and restcollector page-script tests, which use the Node.js" in section("## CI")
