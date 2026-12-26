"""Checks on easyadmin's stylesheets: the light and dark palettes.

Each page has two palettes of custom properties. These tests keep them honest:
both define the same names, every colour in the rules comes from a palette,
and the text colours stay readable on their backgrounds in both modes.
"""

import os
import re

import pytest

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "apps", "easyadmin", "appserver", "static")

COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")

# (text, background, minimum ratio). 4.5 is WCAG AA for normal-size text;
# 3.0 for the change outline and the small count badge's shape against the tab.
CONTRAST_PAIRS = [
    ("--ea-fg", "--ea-bg", 4.5),
    ("--ea-fg", "--ea-head", 4.5),
    ("--ea-fg", "--ea-hover", 4.5),
    ("--ea-fg", "--ea-effective", 4.5),
    ("--ea-fg", "--ea-effective-hover", 4.5),
    ("--ea-fg", "--ea-info-bg", 4.5),
    ("--ea-fg", "--ea-error-bg", 4.5),
    ("--ea-fg", "--ea-success-bg", 4.5),
    ("--ea-muted", "--ea-bg", 4.5),
    ("--ea-muted", "--ea-head", 4.5),
    ("--ea-badge-fg", "--ea-badge-bg", 4.5),
    ("--ea-count-fg", "--ea-count-bg", 4.5),
    ("--ea-input-fg", "--ea-input-bg", 4.5),
    ("--ea-changed", "--ea-bg", 3.0),
    # The outline of a changed cell (and a focused user name's ring) under the row and column tint.
    ("--ea-changed", "--ea-hover", 3.0),
]

# Only the role management page highlights a staged added column: text on its tint, and the
# changed-cell outline on it.
ROLES_ONLY_CONTRAST_PAIRS = [
    ("--ea-fg", "--ea-added-bg", 4.5),
    ("--ea-fg", "--ea-added-hover", 4.5),
    ("--ea-changed", "--ea-added-bg", 3.0),
]

# The users page marks a setting value that is too long in --ea-danger (text on the page and on
# a hovered row; the field's border against the field's own background).
USERS_CONTRAST_PAIRS = CONTRAST_PAIRS + [
    ("--ea-danger", "--ea-bg", 4.5),
    ("--ea-danger", "--ea-hover", 4.5),
    ("--ea-danger", "--ea-input-bg", 3.0),
]

# The roles page marks a too-long setting the same way as the users page.
ROLES_ONLY_CONTRAST_PAIRS += [
    ("--ea-danger", "--ea-bg", 4.5),
    ("--ea-danger", "--ea-hover", 4.5),
    ("--ea-danger", "--ea-input-bg", 3.0),
]

# The New role / Clone form is drawn on the info background: its help text and its note.
ROLES_ONLY_CONTRAST_PAIRS += [
    ("--ea-muted", "--ea-info-bg", 4.5),
    ("--ea-danger", "--ea-info-bg", 4.5),
]

# The user count after a role's name is a link on the sticky row header.
ROLES_ONLY_CONTRAST_PAIRS += [
    ("--ea-link", "--ea-head", 4.5),
]

APPS_CONTRAST_PAIRS = [
    ("--ea-fg", "--ea-bg", 4.5),
    ("--ea-fg", "--ea-head", 4.5),
    ("--ea-fg", "--ea-hover", 4.5),
    ("--ea-fg", "--ea-changed-bg", 4.5),
    ("--ea-fg", "--ea-drop-bg", 4.5),
    ("--ea-fg", "--ea-info-bg", 4.5),
    ("--ea-fg", "--ea-error-bg", 4.5),
    ("--ea-fg", "--ea-success-bg", 4.5),
    ("--ea-muted", "--ea-bg", 4.5),
    ("--ea-muted", "--ea-head", 4.5),
    ("--ea-badge-fg", "--ea-badge-bg", 4.5),
    ("--ea-input-fg", "--ea-input-bg", 4.5),
    ("--ea-danger", "--ea-head", 4.5),
    ("--ea-danger", "--ea-bg", 4.5),
    # Outlines and focus rings: 3:1 against what they sit on (WCAG 1.4.11).
    ("--ea-changed", "--ea-changed-bg", 3.0),
    ("--ea-drop", "--ea-drop-bg", 3.0),
    ("--ea-focus", "--ea-bg", 3.0),
    ("--ea-focus", "--ea-head", 3.0),
    # Sharing badges: text on each fill, and each edge against the box behind.
    ("--ea-fg", "--ea-private-bg", 4.5),
    ("--ea-fg", "--ea-app-bg", 4.5),
    ("--ea-fg", "--ea-global-bg", 4.5),
    ("--ea-private-edge", "--ea-bg", 3.0),
    ("--ea-app-edge", "--ea-bg", 3.0),
    ("--ea-global-edge", "--ea-bg", 3.0),
    ("--ea-count-fg", "--ea-count-bg", 4.5),
]

# Index management's own list: the pairs its rules draw. It has no shaded "held through an
# import" cell and no count badge, so it is not built on the User management list.
INDEXES_CONTRAST_PAIRS = [
    ("--ea-fg", "--ea-bg", 4.5),
    ("--ea-fg", "--ea-head", 4.5),
    ("--ea-fg", "--ea-hover", 4.5),
    ("--ea-fg", "--ea-info-bg", 4.5),
    ("--ea-fg", "--ea-error-bg", 4.5),
    ("--ea-fg", "--ea-success-bg", 4.5),
    # An unsaved cell or mark.
    ("--ea-fg", "--ea-changed-bg", 4.5),
    ("--ea-muted", "--ea-bg", 4.5),
    ("--ea-muted", "--ea-head", 4.5),
    # A setting's help text in a hovered row and in an unsaved cell, and the New index form's.
    ("--ea-muted", "--ea-hover", 4.5),
    ("--ea-muted", "--ea-changed-bg", 4.5),
    ("--ea-muted", "--ea-info-bg", 4.5),
    # A field's placeholder.
    ("--ea-muted", "--ea-input-bg", 4.5),
    ("--ea-badge-fg", "--ea-badge-bg", 4.5),
    ("--ea-input-fg", "--ea-input-bg", 4.5),
    # The outline of a changed cell, a staged index's name cell and the New index form.
    ("--ea-changed", "--ea-bg", 3.0),
    ("--ea-changed", "--ea-hover", 3.0),
    ("--ea-changed", "--ea-changed-bg", 3.0),
    ("--ea-changed", "--ea-head", 3.0),
    ("--ea-changed", "--ea-info-bg", 3.0),
    # What is wrong with a value or a name, in words, and the field's border.
    ("--ea-danger", "--ea-bg", 4.5),
    ("--ea-danger", "--ea-hover", 4.5),
    ("--ea-danger", "--ea-changed-bg", 4.5),
    ("--ea-danger", "--ea-head", 4.5),
    ("--ea-danger", "--ea-info-bg", 4.5),
    ("--ea-danger", "--ea-input-bg", 3.0),
]

# (stylesheet, light palette selector, contrast pairs) for each page.
SHEETS = [
    ("easyadmin_roles.css", "#easyadmin-roles", CONTRAST_PAIRS + ROLES_ONLY_CONTRAST_PAIRS),
    ("easyadmin_apps.css", "#easyadmin-apps", APPS_CONTRAST_PAIRS),
    ("easyadmin_users.css", "#easyadmin-users", USERS_CONTRAST_PAIRS),
    ("easyadmin_indexes.css", "#easyadmin-indexes", INDEXES_CONTRAST_PAIRS),
]
SHEET_IDS = [sheet[0] for sheet in SHEETS]


def _strip_comments(text):
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _text(css):
    return _strip_comments(open(os.path.join(STATIC, css), encoding="utf-8").read())


def _blocks(css):
    """[(selector, body)] for every rule in the stylesheet."""
    text = _text(css)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)]


def _palette(css, selector):
    """The custom properties a palette block defines, as {name: '#rrggbb'}."""
    found = {}
    for sel, body in _blocks(css):
        if sel == selector:
            for name, value in re.findall(r"(--ea-[\w-]+)\s*:\s*([^;]+);", body):
                found[name] = value.strip()
    return found


def _rgb(hex_colour):
    value = hex_colour.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _luminance(hex_colour):
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in _rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_contrast_helper_matches_known_values():
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_both_palettes_define_the_same_names(css, light_selector, pairs):
    light, dark = _palette(css, light_selector), _palette(css, light_selector + ".ea-dark")
    assert light, "no light palette found"
    assert set(light) == set(dark)


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_every_palette_value_is_a_hex_colour(css, light_selector, pairs):
    for selector in (light_selector, light_selector + ".ea-dark"):
        for name, value in _palette(css, selector).items():
            assert re.match(r"^#[0-9a-fA-F]{6}$", value), (selector, name, value)


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_rules_use_only_palette_colours(css, light_selector, pairs):
    """A literal colour outside the palettes would look wrong in one mode."""
    palette_selectors = {light_selector, light_selector + ".ea-dark"}
    offenders = []
    for sel, body in _blocks(css):
        if sel in palette_selectors:
            continue
        for declaration in body.split(";"):
            if COLOUR_LITERAL.search(declaration):
                offenders.append((sel, declaration.strip()))
    assert offenders == []


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_every_variable_used_is_defined(css, light_selector, pairs):
    used = set(re.findall(r"var\((--ea-[\w-]+)\)", _text(css)))
    assert used <= set(_palette(css, light_selector))


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_every_palette_colour_is_used(css, light_selector, pairs):
    """Item 344: a colour no rule draws, still contrast-checked, suggests the page has a state
    it does not have. A sheet copied from another page brings such colours with it."""
    used = set(re.findall(r"var\((--ea-[\w-]+)\)", _text(css)))
    for selector in (light_selector, light_selector + ".ea-dark"):
        assert not set(_palette(css, selector)) - used


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_contrast_is_checked_only_for_colours_the_sheet_uses(css, light_selector, pairs):
    """Item 344: each page's list holds its own colours, not another page's."""
    used = set(re.findall(r"var\((--ea-[\w-]+)\)", _text(css)))
    assert not {name for text, background, _minimum in pairs for name in (text, background)} - used


@pytest.mark.parametrize("css, light_selector, pairs", SHEETS, ids=SHEET_IDS)
def test_no_rule_is_written_twice(css, light_selector, pairs):
    """Item 344: Index management held the table corner's rule twice, word for word."""
    rules = [(media, " ".join(selector.split()), " ".join(body.split()))
             for media, selector, body in _media_of_rules(css)]
    assert sorted({rule for rule in rules if rules.count(rule) > 1}, key=str) == []


@pytest.mark.parametrize("css, light_selector, text, background, minimum", [
    (css, root + suffix, text, background, minimum)
    for css, root, pairs in SHEETS
    for suffix in ("", ".ea-dark")
    for text, background, minimum in pairs
])
def test_text_is_readable(css, light_selector, text, background, minimum):
    palette = _palette(css, light_selector)
    ratio = contrast(palette[text], palette[background])
    assert ratio >= minimum, "%s on %s in %s %s: %.2f" % (text, background, css, light_selector, ratio)


@pytest.mark.parametrize("selector", [
    "#easyadmin-apps .ea-settings",
    "#easyadmin-apps .ea-setting-label",
    "#easyadmin-apps .ea-settings .ea-code",
    "#easyadmin-apps .ea-setting-input",
])
def test_setting_text_takes_the_page_font_size(selector):
    """Labels, code blocks and the edit box inherit Splunk Web's body size: a pixel size
    below it was flagged by the UX review."""
    bodies = [body for sel, body in _blocks("easyadmin_apps.css") if sel == selector]
    assert bodies, "no rule for " + selector
    for body in bodies:
        sizes = re.findall(r"font-size\s*:\s*([^;]+);", body)
        assert all(size.strip() == "inherit" for size in sizes), (selector, sizes)


def test_a_move_strikes_its_old_row_as_a_deletion_does():
    """The row a staged move leaves in its origin app reads "leaving" by the same strike-through
    as a deletion; a label alone was flagged before (ux-label-meaning-needs-matching-style)."""
    struck = []
    for sel, body in _blocks("easyadmin_apps.css"):
        if re.search(r"text-decoration\s*:\s*line-through", body):
            # A rule can carry a leading comment, so read selectors, not the raw text.
            struck.extend(re.findall(r"#easyadmin-apps[^,]*", sel))
    names = [s.strip() for s in struck]
    assert "#easyadmin-apps .ea-object.ea-deleted .ea-object-name" in names
    assert "#easyadmin-apps .ea-object.ea-moving-out .ea-object-name" in names


def test_an_open_panel_keeps_the_toolbar_clear():
    """The details panel is fixed over the right of the window and used to cover Reload,
    Discard and Apply: while one is open the toolbar reserves at least the panel width.
    Plain px values, not a variable: every --ea-* name in the page block is a palette colour."""
    blocks = _blocks("easyadmin_apps.css")
    panel = [body for sel, body in blocks if sel == "#easyadmin-apps .ea-panel"]
    # The selection bar reserves the same space, so a selector list is split on commas.
    reserve = [body for sel, body in blocks
               if "#easyadmin-apps.ea-panel-open .ea-toolbar" in [s.strip() for s in sel.split(",")]
               and "#easyadmin-apps.ea-panel-open .ea-selection" in [s.strip() for s in sel.split(",")]]
    assert panel and reserve, "no rule keeps the toolbar clear of an open panel"
    width = float(re.search(r"(?<![-\w])width\s*:\s*([\d.]+)px", panel[0]).group(1))
    padding = float(re.search(r"padding-right\s*:\s*([\d.]+)px", reserve[0]).group(1))
    assert padding >= width


def test_an_added_column_keeps_its_highlight_on_hover():
    """A column added by name and not yet saved is tinted like a staged change. The generic
    row-hover rule outranks a plain td rule, so the hovered row needs its own rule or the
    tint would vanish under the pointer."""
    def background(selector):
        found = []
        for sel, body in _blocks("easyadmin_roles.css"):
            if selector in [s.strip() for s in sel.split(",")]:
                found.extend(re.findall(r"background\s*:\s*var\((--ea-[\w-]+)\)", body))
        return found
    assert background("#easyadmin-roles .ea-table td.ea-added") == ["--ea-added-bg"]
    assert background("#easyadmin-roles .ea-table tbody tr:hover td.ea-added") == ["--ea-added-hover"]
    # The header is sticky, so its tint must be opaque: a palette colour, not a transparent one.
    assert background("#easyadmin-roles .ea-table thead th.ea-column-added") == ["--ea-added-bg"]
    # The slanted part of the header (the strip behind the name) follows the tint.
    assert background("#easyadmin-roles .ea-table thead th.ea-column-added::before") == ["--ea-added-bg"]


@pytest.mark.parametrize("css,page", [("easyadmin_roles.css", "roles"), ("easyadmin_users.css", "users")])
def test_column_names_are_drawn_at_an_angle(css, page):
    """Column names rise to the right at 40 degrees. A sticky header cell is its own stacking
    context, so the next column's background would paint over a name that reaches into it: the
    header row (thead) is the sticky element, and the cells are not."""
    def rules(selector):
        return [body for sel, body in _blocks(css)
                if selector in [s.strip() for s in sel.split(",")]]
    root = "#easyadmin-%s .ea-table" % page
    label = " ".join(rules(root + " thead th.ea-column .ea-column-label"))
    assert "rotate(-40deg)" in label
    assert "writing-mode" not in label
    assert "position: sticky" in " ".join(rules(root + " thead"))
    assert "position: sticky" not in " ".join(rules(root + " thead th"))


@pytest.mark.parametrize("css,page", [("easyadmin_roles.css", "roles"), ("easyadmin_users.css", "users")])
def test_the_grid_lines_behind_the_names_lean_at_the_same_angle(css, page):
    """Item 140: the lines either side of a name were vertical, so the name crossed them. A strip
    behind the name is skewed 50 degrees (90 - 40) and drawn in the grid colour; the real
    right-hand border turns transparent above the tick box so only the strip's line shows there."""
    def rules(selector):
        return " ".join(body for sel, body in _blocks(css)
                        if selector in [s.strip() for s in sel.split(",")])
    root = "#easyadmin-%s .ea-table thead th.ea-column" % page
    strip = rules(root + "::before")
    assert "skewX(-50deg)" in strip
    assert re.search(r"border-right\s*:\s*1px solid var\(--ea-grid\)", strip)
    assert "background: var(--ea-head)" in strip, "an opaque strip, or the table's edge shows through"
    assert "border-right-color: transparent" in rules(root)
    # The vertical part below the strip is drawn by ::after, in the same grid colour.
    assert re.search(r"border-right\s*:\s*1px solid var\(--ea-grid\)", rules(root + "::after"))
    # The name starts on the strip's right-hand line.
    assert re.search(r"left\s*:\s*100%", rules(root + " .ea-column-label"))


def _media_of_rules(css):
    """[(media prelude or None, selector, body)] for each rule, tracking @media nesting by brace depth."""
    text = _text(css)
    found, stack, pos = [], [], 0
    for m in re.finditer(r"[{}]", text):
        chunk = text[pos:m.start()].strip()
        if m.group() == "{":
            if chunk.startswith("@media"):
                stack.append(chunk)
            else:
                end = text.index("}", m.end())
                found.append((stack[-1] if stack else None, chunk, text[m.end():end]))
                stack.append(None)
        else:
            if stack:
                stack.pop()
        pos = m.end()
    return found


def test_the_toolbar_reserves_room_only_where_the_window_holds_both():
    """Below a width the toolbar and the 440px panel cannot sit side by side: the reservation is then
    dropped so the panel covers the toolbar as before 1.7.1 (the owner's choice, item 85). The width is
    only sanity-checked here (padding plus room for the buttons); the UI test measures it in a browser."""
    wanted = {"#easyadmin-apps.ea-panel-open .ea-toolbar", "#easyadmin-apps.ea-panel-open .ea-selection"}
    rules = [(media, body) for media, sel, body in _media_of_rules("easyadmin_apps.css")
             if wanted <= {s.strip() for s in sel.split(",")}]
    assert rules, "no rule keeps the toolbar clear of an open panel"
    media, body = rules[0]
    assert media, "the reservation applies in every window width, so a narrow one squeezes the buttons"
    floor = float(re.search(r"\(\s*min-width\s*:\s*([\d.]+)px\s*\)", media).group(1))
    padding = float(re.search(r"padding-right\s*:\s*([\d.]+)px", body).group(1))
    assert floor >= padding + 200


@pytest.mark.parametrize("css", ["easyadmin_roles.css", "easyadmin_users.css"])
def test_the_name_offset_in_css_equals_label_below_in_the_shared_script(css):
    """Item 140: the shared script sizes the header from LABEL_BELOW; the name and the slanted
    strip sit that far above the tick box in the CSS. If one changes alone, names are clipped
    or float away from their lines."""
    with open(os.path.join(STATIC, "easyadmin_common.js"), encoding="utf-8") as handle:
        below = int(re.search(r"var LABEL_BELOW = (\d+);", handle.read()).group(1))
    with open(os.path.join(STATIC, css), encoding="utf-8") as handle:
        offsets = {int(v) for v in re.findall(r"\bbottom:\s*(\d+)px", _strip_comments(handle.read()))}
    assert below in offsets


@pytest.mark.parametrize("page,view", [("roles", "role_management"), ("users", "user_management"),
                                       ("apps", "app_management")])
def test_management_pages_load_the_shared_script_first(page, view):
    """Items 155 and 159: the helpers the pages used to copy live in easyadmin_common.js. The page
    script asks for it by module id, so the dashboard must list it first or the page stays on
    "Loading..."."""
    path = os.path.join(os.path.dirname(STATIC), "..", "default", "data", "ui", "views", view + ".xml")
    with open(path, encoding="utf-8") as handle:
        scripts = re.search(r'<dashboard[^>]*\bscript="([^"]*)"', handle.read()).group(1)
    assert [name.strip() for name in scripts.split(",")] == ["easyadmin_common.js", "easyadmin_%s.js" % page]



def test_the_app_management_description_names_every_bulk_action():
    """Item 186: the line under the page title lists what the page does; Disable came in 1.34.0."""
    path = os.path.join(os.path.dirname(STATIC), "..", "default", "data", "ui", "views", "app_management.xml")
    with open(path, encoding="utf-8") as handle:
        description = re.search(r"<description>([^<]*)</description>", handle.read()).group(1)
    for action in ("Move or copy", "permissions", "disable", "delete"):
        assert action in description

def _top_level_functions(source):
    """name -> text of each function declared at four spaces of indentation (the module body)."""
    found = {}
    for match in re.finditer(r"^    function (\w+)\(", source, re.M):
        end = re.compile(r"^    \}$", re.M).search(source, match.start())
        found[match.group(1)] = source[match.start():end.end()]
    return found


@pytest.mark.parametrize("js", ["easyadmin_roles.js", "easyadmin_users.js", "easyadmin_apps.js", "easyadmin_indexes.js"])
def test_shared_helpers_are_not_copied_back(js):
    """Item 155: a helper in easyadmin_common.js must not be defined again, byte for byte, in a
    page script, or a fix made in one place misses the other. A thin wrapper that calls
    common.<name> is fine: its body differs."""
    with open(os.path.join(STATIC, "easyadmin_common.js"), encoding="utf-8") as handle:
        shared = _top_level_functions(handle.read())
    assert len(shared) >= 15, "easyadmin_common.js should hold the shared helpers"
    with open(os.path.join(STATIC, js), encoding="utf-8") as handle:
        page = _top_level_functions(handle.read())
    copied = sorted(name for name, body in shared.items() if page.get(name) == body)
    assert not copied


# A string that ends in a double quote and has a value added to it, or one that starts with a double
# quote and is added to a value.
HAND_QUOTING = re.compile("\"'\\s*\\+|\\+\\s*'\"")
# The places that write the quotes themselves on purpose, by their exact text. Each must still be there.
# Runs when easyadmin_common.js may be the script that did not load.
BOOT_QUOTES = r"""'the script "' + missing.join('", "') + '" did not load. '"""
MANAGEMENT_PAGES = ["easyadmin_apps.js", "easyadmin_indexes.js", "easyadmin_roles.js", "easyadmin_users.js"]
OWN_QUOTES = {js: [BOOT_QUOTES] for js in MANAGEMENT_PAGES}
# Not message wording: in Filter roles the quotes ask for an exact name (exactRoleFilter).
OWN_QUOTES["easyadmin_users.js"].append(r"""'"' + wanted + '"'""")
PAGE_SCRIPTS = sorted(name for name in os.listdir(STATIC)
                      if name.endswith(".js") and name != "easyadmin_common.js")


@pytest.mark.parametrize("js", PAGE_SCRIPTS)
def test_page_scripts_leave_quoting_a_name_to_the_shared_helper(js):
    """Item 333: the quotes round a name in a message come from common.quoted or quotedList, so the
    style is kept in one place."""
    with open(os.path.join(STATIC, js), encoding="utf-8") as handle:
        source = handle.read()
    for allowed in OWN_QUOTES.get(js, []):
        assert source.count(allowed) == 1, "a stale exception: %s" % allowed
        source = source.replace(allowed, "")
    found = ["%s:%d: %s" % (js, number, line.strip())
             for number, line in enumerate(source.split("\n"), 1) if HAND_QUOTING.search(line)]
    assert not found, "use common.quoted or common.quotedList:\n" + "\n".join(found)


def test_the_shared_script_holds_the_request_cap_and_its_test_hook():
    """Item 153: the User management page refuses an oversized save before sending it, using the
    cap kept in easyadmin_common.js. It must equal the server's 16 MiB and keep the hook name the
    UI tests use."""
    with open(os.path.join(STATIC, "easyadmin_common.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert "var MAX_REQUEST_BYTES = 16 * 1024 * 1024;" in source
    assert "ea_max_request_bytes" in source


def test_the_shared_script_mirrors_the_value_length_limit():
    """Item 163: the User management page refuses a setting value over the server's limit as it
    is typed. The page keeps its own copy of the number; this keeps it equal to the server's."""
    import easyadmin_core
    with open(os.path.join(STATIC, "easyadmin_common.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert easyadmin_core.MAX_VALUE_LENGTH == 4096
    assert "var MAX_VALUE_LENGTH = 4096;" in source
    assert easyadmin_core.MAX_LIST_VALUES == 1000
    assert "var MAX_LIST_VALUES = 1000;" in source


def test_the_role_page_checks_a_setting_with_the_shared_helpers():
    """Item 165: the role page uses the shared length check and list parser, and keeps no
    private (slower, quadratic) copy of parseList."""
    with open(os.path.join(STATIC, "easyadmin_roles.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert "common.settingProblem(" in source
    assert "common.parseList" in source
    assert "function parseList" not in source


def test_the_role_page_gives_a_whole_number_field_its_range_from_the_model():
    """Item 173: the page keeps no copy of the whole-number limits: each field is drawn with the
    minimum and maximum the endpoint's model sends, and the check is the shared one."""
    with open(os.path.join(STATIC, "easyadmin_roles.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert "'data-minimum': field.minimum" in source
    assert "'data-maximum': field.maximum" in source
    assert "markLength" not in source and "function markProblem(" in source
    assert "9007199254740991" not in source


@pytest.mark.parametrize("js", ["easyadmin_roles.js", "easyadmin_users.js", "easyadmin_indexes.js"])
def test_the_role_and_user_pages_check_the_request_cap_before_they_send(js):
    """Item 162: both pages refuse an oversized save themselves, with the shared helpers and the
    shared sentence, before the review opens (item 175). What Apply sends is built again from what is
    still staged, so it can only be smaller than what was measured; it is never an inline
    JSON.stringify in the request."""
    with open(os.path.join(STATIC, js), encoding="utf-8") as handle:
        source = handle.read()
    assert "common.requestBytes(JSON.stringify(" in source
    assert source.index("common.requestBytes(") < source.index("function drawReview")
    assert "common.requestLimit()" in source
    assert "common.sizeRefusal(" in source
    assert "data: body," in source
    assert "data: JSON.stringify" not in source


def test_the_apps_page_mirrors_the_object_export_limit():
    """Item 171: App management refuses an export of more objects than one holds before sending it.
    The page keeps its own copy of the number; this keeps it equal to the server's."""
    import easyadmin_objects_export_core as objects_export_core
    with open(os.path.join(STATIC, "easyadmin_apps.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert objects_export_core.MAX_EXPORT_OBJECTS == 2000
    assert "var MAX_CHANGES = %d;" % objects_export_core.MAX_EXPORT_OBJECTS in source
    assert "var MAX_EXPORT_OBJECTS = MAX_CHANGES;" in source


def test_the_role_page_mirrors_the_new_role_rules():
    """Item 181: the page checks a new role's name as it is typed, with its own copy of the
    server's rule. This keeps the copies equal."""
    import easyadmin_core
    with open(os.path.join(STATIC, "easyadmin_roles.js"), encoding="utf-8") as handle:
        source = handle.read()
    # Python's \Z and JavaScript's $ both mean "end of text" here: the page tests one line.
    assert easyadmin_core.ROLE_NAME_RE.pattern.replace("\\Z", "$") == \
        re.search(r"var ROLE_NAME_RE = /(.*)/;", source).group(1)
    assert easyadmin_core.MAX_ROLE_NAME == 100
    assert "var ROLE_NAME_MAX = 100;" in source
    assert easyadmin_core.MAX_NEW_ROLES == 100
    assert "var MAX_NEW_ROLES = 100;" in source


def test_the_index_page_mirrors_the_new_index_rules():
    """Item 200: the page checks a new index's name as it is typed, with its own copy of the
    server's rule. This keeps the copies equal (a new test: it cannot fail before the change)."""
    import easyadmin_indexes_core as indexes_core
    with open(os.path.join(STATIC, "easyadmin_indexes.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert indexes_core.INDEX_NAME_RE.pattern.replace("\\Z", "$") == \
        re.search(r"var INDEX_NAME_RE = /(.*)/;", source).group(1)
    assert "var INDEX_NAME_MAX = %d;" % indexes_core.MAX_INDEX_NAME in source
    assert "var MAX_NEW_INDEXES = %d;" % indexes_core.MAX_NEW_INDEXES in source
    reserved = re.search(r"var RESERVED = \[(.*?)\];", source).group(1)
    assert re.findall(r"'([^']+)'", reserved) == list(indexes_core.RESERVED_INDEX_NAMES)


def test_the_role_page_puts_names_in_the_page_as_text_only():
    """Item 181: the form and the new row take a typed name; none of it goes in as markup."""
    with open(os.path.join(STATIC, "easyadmin_roles.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert ".html(" not in source and "innerHTML" not in source


@pytest.mark.parametrize("script", ["easyadmin_common.js", "easyadmin_users.js", "easyadmin_indexes.js"])
def test_the_review_is_drawn_as_text_only(script):
    """Item 175: the review lists role and user names and setting values an admin typed; none of it
    goes in as markup (the roles page is covered by the test above)."""
    with open(os.path.join(STATIC, script), encoding="utf-8") as handle:
        source = handle.read()
    assert ".html(" not in source and "innerHTML" not in source


def test_save_no_longer_asks_with_a_browser_confirm_box():
    """Item 175: the confirmation is the review panel. Only the new-role x keeps a native confirm
    (it asks whether to take staged imports of that role with it)."""
    for script, confirms in (("easyadmin_roles.js", 1), ("easyadmin_users.js", 0), ("easyadmin_indexes.js", 0)):
        with open(os.path.join(STATIC, script), encoding="utf-8") as handle:
            source = handle.read()
        assert source.count("window.confirm(") == confirms, script
        assert "confirm(prompt" not in source
    with open(os.path.join(STATIC, "easyadmin_roles.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert source.index("window.confirm(") > source.index("function dropNewRoleConfirmed")
    assert source.index("window.confirm(") < source.index("$root.on('click', '.ea-discard-role'")


# ---------------------------------------------------------------- the legend (item 176)

@pytest.mark.parametrize("css, page, states", [
    ("easyadmin_roles.css", "#easyadmin-roles", ["ea-effective", "ea-changed", "ea-added"]),
    ("easyadmin_users.css", "#easyadmin-users", ["ea-effective", "ea-changed"]),
])
def test_legend_samples_share_the_grid_cell_rules(css, page, states):
    """A sample is the grid's own look: the rule that colours a cell lists the sample in its
    selector, so a copy cannot drift when the cell's look is changed."""
    for state in states:
        cell = "%s .ea-table td.%s" % (page, state)
        sample = "%s .ea-key-sample.%s" % (page, state)
        shared = [sel for sel, _ in _blocks(css) if cell in [s.strip() for s in sel.split(",")]]
        assert shared, "no rule colours " + cell
        assert all(sample in [s.strip() for s in sel.split(",")] for sel in shared), (cell, shared)


@pytest.mark.parametrize("css, page", [
    ("easyadmin_roles.css", "#easyadmin-roles"),
    ("easyadmin_users.css", "#easyadmin-users"),
    ("easyadmin_apps.css", "#easyadmin-apps"),
    ("easyadmin_indexes.css", "#easyadmin-indexes"),
])
def test_the_legend_is_not_small_grey_text(css, page):
    """The legend used to be 12px in the muted colour, the smallest and palest text on the page."""
    for sel, body in _blocks(css):
        names = [s.strip() for s in sel.split(",")]
        if any(re.match(re.escape(page) + r" \.ea-(legend|key|help)\b(?!-types)", name) for name in names):
            assert not re.search(r"font-size\s*:\s*1[0-3]px", body), (sel, body)
            assert "var(--ea-muted)" not in body or ".ea-key-text" in sel, (sel, body)


def test_the_user_column_has_a_floor_and_a_ceiling():
    """Item 350: without a minimum the setting columns squeeze the names to a few letters a line."""
    cell = "#easyadmin-users .ea-table th.ea-user"
    assert _declared("easyadmin_users.css", cell, "min-width") == ["180px"]
    assert _declared("easyadmin_users.css", cell, "max-width") == ["280px"]


@pytest.mark.parametrize("css", SHEET_IDS)
def test_the_help_summary_has_a_visible_focus_ring(css):
    focus = [body for sel, body in _blocks(css) if ".ea-help summary:focus-visible" in sel or
             "summary:focus-visible" in sel]
    assert focus and any("outline" in body for body in focus)


def _background(css, selector):
    """The palette names a selector's rules paint with (every rule that lists that selector)."""
    found = []
    for sel, body in _blocks(css):
        if selector in [s.strip() for s in sel.split(",")]:
            found.extend(re.findall(r"background\s*:\s*([^;]+);", body))
    return [value.strip() for value in found]


def _declared(css, selector, prop):
    return [value.strip() for sel, body in _blocks(css) if selector in [s.strip() for s in sel.split(",")]
            for value in re.findall(r"(?<![-\w)])%s\s*:\s*([^;]+);" % re.escape(prop), body)]


@pytest.mark.parametrize("css,page", [("easyadmin_roles.css", "roles"), ("easyadmin_users.css", "users")])
def test_the_column_under_the_pointer_is_tinted_like_the_row(css, page):
    """Item 177: the column of the box under the pointer or focus takes the row-hover colour.
    A plain cell shows it through its (transparent) <col>; a shaded or amber cell has its own
    hover shade; the header and its slanted strip match."""
    root = "#easyadmin-%s .ea-table" % page
    assert _background(css, root + " col.ea-col-hover") == ["var(--ea-hover)"]
    assert _background(css, root + " tbody td.ea-effective.ea-col-hover") == ["var(--ea-effective-hover)"]
    assert _background(css, root + " thead th.ea-column.ea-col-hover") == ["var(--ea-hover)"]
    assert _background(css, root + " thead th.ea-column.ea-col-hover::before") == ["var(--ea-hover)"]
    # Not the colour alone: forced-colours mode drops backgrounds and the header barely differs.
    assert _declared(css, root + " thead th.ea-col-hover .ea-column-name", "text-decoration") == ["underline"]
    # A cell must let its column's colour through; the headers stay opaque (sticky) and so does the wrap.
    assert _background(css, root + " td") == ["transparent"]
    assert _background(css, root + " th") == ["var(--ea-bg)"]
    assert _background(css, "#easyadmin-%s .ea-table-wrap" % page) == ["var(--ea-bg)"]


@pytest.mark.parametrize("page", ["roles", "users"])
def test_the_hidden_reasons_of_a_grid_stay_inside_its_scroll_box(page):
    """Item 311: every shaded cell holds an absolutely positioned reason. Without a containing block on
    the scroll box, those of far rows and columns stretch the whole page."""
    css = "easyadmin_%s.css" % page
    root = "#easyadmin-%s" % page
    assert _declared(css, root + " .ea-sr-only", "position") == ["absolute"]
    assert _declared(css, root + " .ea-table-wrap", "position") == ["relative"]


@pytest.mark.parametrize("page", ["roles", "users", "indexes", "apps", "changes"])
def test_column_highlight_styles_exist_only_where_the_page_script_calls_it(page):
    """Item 259: Index management carried a `col.ea-col-hover` rule and a comment naming
    columnHighlight, though its script never calls it. A stylesheet styles the highlight if and
    only if its page script calls it, and no comment claims a call that is not made."""
    calls = "common.columnHighlight(" in open(os.path.join(STATIC, "easyadmin_%s.js" % page),
                                             encoding="utf-8").read()
    css = "easyadmin_%s.css" % page
    styled = "ea-col-hover" in _text(css)
    assert styled == calls, "%s %s the column highlight but its script %s it" % (
        css, "styles" if styled else "does not style", "calls" if calls else "does not call")
    if not calls:
        raw = open(os.path.join(STATIC, css), encoding="utf-8").read()
        assert "columnHighlight" not in raw and "column under the pointer" not in raw


@pytest.mark.parametrize("page", ["roles", "users", "indexes", "apps", "changes"])
def test_a_stylesheet_names_angled_headers_only_where_it_angles_them(page):
    """Item 259's review: Index management's stylesheet, copied from Role management, explained
    its sticky header by "an angled name", though no header on that page is angled."""
    css = "easyadmin_%s.css" % page
    raw = open(os.path.join(STATIC, css), encoding="utf-8").read()
    if "angled" in raw:
        assert re.search(r"transform\s*:\s*rotate\(", _text(css)), css + " names angled headers it never draws"


def test_an_added_column_keeps_its_amber_under_the_column_highlight():
    root = "#easyadmin-roles .ea-table"
    assert _background("easyadmin_roles.css", root + " tbody td.ea-added.ea-col-hover") == ["var(--ea-added-hover)"]
    assert _background("easyadmin_roles.css", root + " thead th.ea-column-added.ea-col-hover") \
        == ["var(--ea-added-hover)"]
    assert _background("easyadmin_roles.css", root + " thead th.ea-column-added.ea-col-hover::before") \
        == ["var(--ea-added-hover)"]


@pytest.mark.parametrize("css,root", [("easyadmin_roles.css", "#easyadmin-roles"),
                                      ("easyadmin_users.css", "#easyadmin-users")])
def test_the_light_hover_tint_shows_on_a_plain_cell(css, root):
    """Item 201: on the white grid the row and column under the pointer must be visible, so the
    light --ea-hover is clearly darker than the page and than the header (the lit column header
    differs from an unlit one only by this), yet stays a neutral grey: the blue of --ea-effective
    (a shaded cell) and the amber of an added column must not be mistaken for it."""
    light = _palette(css, root)
    hover = light["--ea-hover"]
    assert contrast(hover, light["--ea-bg"]) >= 1.15
    assert contrast(hover, light["--ea-head"]) >= 1.06
    red, _green, blue = _rgb(hover)
    eff_red, _g, eff_blue = _rgb(light["--ea-effective"])
    assert blue - red < (eff_blue - eff_red) / 2, "the hover tint must stay grey, not blue like a shaded cell"
    # Hovering a shaded or amber cell still shows: its own hover shade is darker than its resting one.
    assert contrast(light["--ea-effective-hover"], light["--ea-bg"]) > contrast(light["--ea-effective"], light["--ea-bg"])


@pytest.mark.parametrize("css,root", [("easyadmin_apps.css", "#easyadmin-apps"),
                                      ("easyadmin_indexes.css", "#easyadmin-indexes")])
def test_the_light_hover_tint_matches_roles_and_users(css, root):
    """Item 258: App management and Index management had the faint #f7f9fa (contrast 1.06 on
    white) that item 201 replaced on Role and User management. Their row hover, and the hover of
    their discard buttons, now use the same visible grey as those two pages."""
    light = _palette(css, root)
    hover = light["--ea-hover"]
    assert hover == _palette("easyadmin_roles.css", "#easyadmin-roles")["--ea-hover"]
    assert contrast(hover, light["--ea-bg"]) >= 1.15
    assert contrast(hover, light["--ea-head"]) >= 1.06
    red, _green, blue = _rgb(hover)
    assert blue - red < 0.05, "the hover tint must stay a neutral grey"


@pytest.mark.parametrize("css,page", [("easyadmin_roles.css", "roles"), ("easyadmin_users.css", "users")])
def test_the_reason_line_never_changes_height_and_a_disabled_box_passes_a_tap_to_its_cell(css, page):
    """Item 373: a box takes focus as the mouse goes down on it, so a line that grew when it filled would
    move the grid from under the pointer. And a browser sends no click from a disabled box."""
    root = "#easyadmin-%s " % page
    rules = [(media, selector.split("*/")[-1].strip(), body) for media, selector, body in _media_of_rules(css)]
    line = [(media, body) for media, selector, body in rules if selector == root + ".ea-cell-reason"]
    assert [media for media, _body in line] == [None, "@media (max-width: 900px)"]
    for _media, body in line:
        assert re.search(r"(^|;|\s)height\s*:\s*(20|40)px", body), body
    boxes = [body for media, selector, body in rules
             if selector == root + '.ea-table[role="grid"] .ea-cell input:disabled']
    assert boxes and re.search(r"pointer-events\s*:\s*none", boxes[0])
