"""The theme helpers in restcollector_common.js, called directly in Node (#393).

``preferredTheme`` turns the saved preference into the theme the pages want, and ``themedHref``
says which links may carry it. The pages as a whole are run by
``test_restcollector_page_scripts``; here each helper is held to a table, through
``tests/js/restcollector_helpers_runner.js``.
"""

import json
import os
import xml.etree.ElementTree as ET

import pytest

from test_restcollector_page_scripts import APP_DIR, STATIC_DIR, node, run_node  # noqa: F401

COMMON = os.path.join(STATIC_DIR, "restcollector_common.js")
RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js", "restcollector_helpers_runner.js")


def call(node, tmp_path, cases):
    """Run each ``(fn, args[, search[, media]])`` in the page script; returns the values, in order.

    ``media`` defines the browser's matchMedia for that case (see the runner); without it there is none.
    """
    config = tmp_path / "helpers.config.json"
    result = tmp_path / "helpers.result.json"
    # ensure_ascii (the default) writes a lone surrogate as an escape, so the file stays valid.
    config.write_text(json.dumps({"cases": [
        dict({"fn": c[0], "args": c[1], "search": c[2] if len(c) > 2 else ""},
             **({"media": c[3]} if len(c) > 3 else {})) for c in cases]}))
    done = run_node(node, [RUNNER, COMMON, str(config), str(result)])
    assert done.returncode == 0, "the runner itself failed:\n%s%s" % (done.stdout, done.stderr)
    results = json.loads(result.read_text())["results"]
    errors = [r["error"] for r in results if "error" in r]
    assert not errors, "\n".join(errors)
    return [r["value"] for r in results]


# ---------------------------------------------------------------- the theme a user wants

NO_MATCH_MEDIA = object()

PREFERRED = [
    # (saved theme, what the browser's matchMedia answers, the theme wanted)
    # A saved choice wins, whatever the operating system says or if it cannot say.
    ("light", True, "light"),
    ("dark", False, "dark"),
    ("light", NO_MATCH_MEDIA, "light"),
    ("dark", "throws", "dark"),
    ("default_system_theme", True, "dark"),
    ("default_system_theme", False, "light"),
    # Nothing usable from the browser: no preference, as before the operating system was asked.
    ("default_system_theme", NO_MATCH_MEDIA, None),
    ("default_system_theme", "throws", None),
    ("default_system_theme", None, None),
    ("default_system_theme", "true", None),
    ("default_system_theme", 1, None),
    # Only Splunk's own "system default" value follows the operating system.
    ("default", True, None),
    ("", True, None),
    (None, True, None),
    (7, True, None),
    ({"theme": "dark"}, True, None),
    (["dark"], True, None),
    ("Dark", True, None),
    (" default_system_theme", True, None),
    ("<script>", True, None),
    ("\ud800", True, None),
]


@pytest.mark.parametrize("saved, media, wanted", PREFERRED)
def test_preferredTheme_follows_the_operating_system_only_for_system_default(node, tmp_path, saved, media, wanted):
    case = ("preferredTheme", [saved], "")
    if media is not NO_MATCH_MEDIA:
        case += (media,)
    assert call(node, tmp_path, [case]) == [wanted]


# ---------------------------------------------------------------- carrying the theme on links

APP = "/en-US/app/restcollector"
# The page the link is on: the helper's third argument.
PAGE = "http://h" + APP + "/inputs?theme=dark"

THEMED = [
    # (href, theme, what the helper answers); None means the link stays as it is
    (APP + "/configuration", "dark", APP + "/configuration?theme=dark"),
    (APP + "/configuration", "light", APP + "/configuration?theme=light"),
    ("configuration?x=a%20b", "dark", APP + "/configuration?x=a%20b&theme=dark"),
    (APP + "/inputs?x=a%26b%3Dc%23d%E2%82%AC", "dark", APP + "/inputs?x=a%26b%3Dc%23d%E2%82%AC&theme=dark"),
    ("http://h" + APP + "/inputs", "dark", APP + "/inputs?theme=dark"),
    # The bare app address answers 303 to the default view without the query, so it points there.
    (APP, "dark", APP + "/inputs?theme=dark"),
    (APP + "/", "dark", APP + "/inputs?theme=dark"),
    (APP + "/?x=1", "light", APP + "/inputs?x=1&theme=light"),
    # ...also when it already names the theme.
    (APP + "?theme=dark", "dark", APP + "/inputs?theme=dark"),
    (APP + "/configuration?theme=light", "dark", APP + "/configuration?theme=dark"),
    (APP + "/configuration?theme=dark&theme=light", "dark", APP + "/configuration?theme=dark"),
    (APP + "/configuration?theme=dark", "dark", None),
    (APP + "/configuration?x=1#accounts", "dark", APP + "/configuration?x=1&theme=dark#accounts"),
    (APP + "/configuration#accounts", "dark", APP + "/configuration?theme=dark#accounts"),
    # Never changed:
    ("#accounts", "dark", None),
    ("#add", "dark", None),
    ("#edit=alpha", "light", None),
    ("", "dark", None),
    # An empty href is the page itself, whose address may name the other theme: still not rewritten.
    ("", "light", None),
    ("/en-US/app/search/search", "dark", None),
    ("/en-US/manager/restcollector/x", "dark", None),
    ("/en-US/app/restcollectorx/inputs", "dark", None),
    # Another app whose name only begins like this one, so that what follows looks like a view.
    ("/en-US/app/restcollector_inputs", "dark", None),
    (APP + "/a/b", "dark", None),
    (APP + "/bad-name", "dark", None),
    (APP + "/..%2Fsearch", "dark", None),
    ("http://other" + APP + "/inputs", "dark", None),
    ("https://h" + APP + "/inputs", "dark", None),
    ("javascript:alert(1)", "dark", None),
    ("mailto:x@example.com", "dark", None),
    ("blob:http://h/1234", "dark", None),
    ("data:text/html,x", "dark", None),
    ("http://[", "dark", None),
    ("\ud83d" + APP + "/x", "dark", None),
    # The URL parser drops a trailing control character, as the browser does for the same href: the answer
    # is the clean path, and nothing raises.
    (APP + "/inputs\u0000", "dark", APP + "/inputs?theme=dark"),
    (APP + "/configuration", "default_system_theme", None),
    (APP + "/configuration", "", None),
    (APP + "/configuration", None, None),
    (APP + "/configuration", "DARK", None),
    # A link without an href to read.
    (None, "dark", None),
    (7, "dark", None),
]


@pytest.mark.parametrize("href, theme, expected", THEMED)
def test_themedHref_carries_the_theme_on_this_apps_own_links_only(node, tmp_path, href, theme, expected):
    assert call(node, tmp_path, [("themedHref", [href, theme, PAGE])]) == [expected]


def test_themedHref_never_answers_a_value_that_was_not_asked_for(node, tmp_path):
    # Whatever the page URL or the href holds, the only theme value that can come out is the one passed in.
    got = call(node, tmp_path, [("themedHref", [APP + "/configuration?theme=%3Cscript%3E", "dark", PAGE])])
    assert got == [APP + "/configuration?theme=dark"]


def test_themedHref_keeps_a_non_http_page_untouched(node, tmp_path):
    got = call(node, tmp_path, [("themedHref", [APP + "/configuration", "dark", "about:blank"])])
    assert got == [None]


def test_themedHref_leaves_a_same_origin_link_that_is_not_http_untouched(node, tmp_path):
    # Two file: addresses share the origin "null", so only the scheme tells them from the app's pages.
    got = call(node, tmp_path, [("themedHref", ["file://" + APP + "/configuration", "dark", "file://" + APP + "/inputs"])])
    assert got == [None]


def test_the_default_view_is_the_one_the_navigation_defaults_to(node, tmp_path):
    nav = ET.parse(os.path.join(APP_DIR, "default", "data", "ui", "nav", "default.xml")).getroot()
    defaults = [view.get("name") for view in nav.iter("view") if view.get("default") == "true"]
    assert len(defaults) == 1, "default/data/ui/nav/default.xml has no single default view"
    assert call(node, tmp_path, [("DEFAULT_VIEW", [])]) == defaults
