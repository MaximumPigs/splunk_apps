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
