"""restcollector.css: how the app's placeholders are drawn, in each of its two palettes.

A placeholder here often shows a setting's default ("Authorization", "Bearer ${token}"), so it must
not be mistaken for a typed value, and it must still be readable: the UX audit's axe scan does not
check the contrast of placeholder text, so it is worked out here.
"""

import os
import re

import pytest

CSS_PATH = os.path.join(os.path.dirname(__file__), "..", "apps", "restcollector", "appserver", "static",
                        "restcollector.css")
ROOTS = ("#restcollector-inputs", "#restcollector-configuration")
PALETTES = {"light": ", ".join(ROOTS), "dark": ", ".join(root + ".rc-dark" for root in ROOTS)}


def rules():
    """[(selectors, {property: value})] of every rule, comments dropped (no rule here nests braces
    but @media, whose inner rules are matched on their own)."""
    with open(CSS_PATH, encoding="utf-8") as handle:
        css = re.sub(r"/\*.*?\*/", "", handle.read(), flags=re.S)
    found = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        declarations = dict((name.strip(), value.strip()) for name, _, value in
                            (line.partition(":") for line in body.split(";") if line.strip()))
        found.append(([part.strip() for part in selectors.split(",")], declarations))
    return found


def palette(theme):
    wanted = [part.strip() for part in PALETTES[theme].split(",")]
    for selectors, declarations in rules():
        if selectors == wanted and "--rc-muted" in declarations:
            return declarations
    raise AssertionError("no %s palette" % theme)


def contrast(one, other):
    """The WCAG 2 contrast ratio of two #rrggbb colours."""
    def luminance(colour):
        channels = [int(colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    high, low = sorted((luminance(one), luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_every_placeholder_of_both_pages_is_drawn_in_the_muted_colour_at_full_opacity():
    found = dict((selector, declarations) for selectors, declarations in rules() for selector in selectors
                 if "placeholder" in selector)
    assert sorted(found) == sorted(root + " ::placeholder" for root in ROOTS)
    for declarations in found.values():
        # Opacity 1: Firefox otherwise fades a placeholder further, below the contrast checked here.
        assert declarations == {"color": "var(--rc-muted)", "opacity": "1"}


@pytest.mark.parametrize("theme", sorted(PALETTES))
def test_a_placeholder_is_readable_and_fainter_than_typed_text(theme):
    colours = palette(theme)
    background = colours["--rc-input-bg"]
    placeholder = contrast(colours["--rc-muted"], background)
    typed = contrast(colours["--rc-input-fg"], background)
    assert placeholder >= 4.5, placeholder
    assert typed >= 1.5 * placeholder, (typed, placeholder)


def _rule(selector):
    found = [declarations for selectors, declarations in rules() if selector in selectors]
    assert len(found) == 1, (selector, found)
    return found[0]


@pytest.mark.parametrize("root", ROOTS)
def test_the_name_column_keeps_a_minimum_width_and_breaks_a_word_only_as_a_last_resort(root):
    # `word-break: break-word` let the column shrink to one character: `example_mock_records` on five lines.
    declarations = _rule(root + " .rc-table th.rc-name")
    assert declarations["min-width"] == "14em"
    assert declarations["overflow-wrap"] == "anywhere"
    assert "word-break" not in declarations


def test_a_failed_result_keeps_a_minimum_width_and_its_cap():
    declarations = _rule("#restcollector-inputs .rc-result-failed")
    assert declarations["min-width"] == "12em"
    assert declarations["overflow-wrap"] == "anywhere"
    assert declarations["max-width"] == "36ch"
    assert "word-break" not in declarations


def test_an_incomplete_result_keeps_a_minimum_width_and_its_cap():
    declarations = _rule("#restcollector-inputs .rc-result-incomplete")
    assert declarations["min-width"] == "12em"
    assert declarations["overflow-wrap"] == "anywhere"
    assert declarations["max-width"] == "36ch"
    assert "word-break" not in declarations
    # The counts stay in the normal text colour; only the warning has its own.
    assert "color" not in declarations


@pytest.mark.parametrize("theme", sorted(PALETTES))
def test_the_warning_of_an_incomplete_run_is_readable_and_not_in_the_failed_colour(theme):
    colours = palette(theme)
    warning = _rule("#restcollector-inputs .rc-result-warning")
    assert warning == {"color": "var(--rc-warn-fg)", "font-weight": "600"}
    for background in ("--rc-bg", "--rc-hover"):
        ratio = contrast(colours["--rc-warn-fg"], colours[background])
        assert ratio >= 4.5, (background, ratio)
    assert colours["--rc-warn-fg"] not in (colours["--rc-danger"], colours["--rc-fg"])


def test_no_table_cell_is_allowed_to_shrink_to_a_letter_a_line():
    cells = re.compile(r"(^|[\s.])(th|td|rc-name|rc-result[\w-]*|rc-host|rc-account|rc-app)\b")
    for selectors, declarations in rules():
        if any(cells.search(selector) for selector in selectors):
            assert declarations.get("word-break") != "break-word", selectors


def test_the_name_stays_in_view_when_the_inputs_list_scrolls_sideways():
    # UX Y1: a list wider than the page scrolls in .rc-table-wrap with its first column kept in view.
    wrap = "#restcollector-inputs .rc-table-wrap .rc-table "
    for selector in (wrap + "th.rc-name", wrap + "thead th:first-child"):
        declarations = _rule(selector)
        assert declarations["position"] == "sticky", selector
        assert declarations["left"] == "0", selector
    # An opaque background, in the row's own colour and its hover colour, so nothing shows through.
    assert _rule(wrap + "tbody th.rc-name")["background"] == "var(--rc-bg)"
    assert _rule(wrap + "tbody tr:hover th.rc-name")["background"] == "var(--rc-hover)"
