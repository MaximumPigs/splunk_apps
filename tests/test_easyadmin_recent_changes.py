"""Offline checks on the Recent changes page: the view, the macros and props.conf behind it.

The live tests prove what Splunk makes of them; these keep the pieces consistent
and catch the two ways the page can silently go wrong: a token pasted into the
search, and a new line in easyadmin.log that the page does not know how to read.
"""

import ast
import configparser
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "apps" / "easyadmin"
VIEW = APP / "default" / "data" / "ui" / "views" / "recent_changes.xml"
NAV = APP / "default" / "data" / "ui" / "nav" / "default.xml"
PROPS = APP / "default" / "props.conf"
MACROS = APP / "default" / "macros.conf"
META = APP / "metadata" / "default.meta"
BIN = APP / "bin"

# Reading an action as a "change" is a choice: a precedence read changes nothing.
NOT_CHANGES = {"conf_precedence"}


def view_root():
    return ET.parse(str(VIEW)).getroot()


def table_query():
    return view_root().find(".//table/search/query").text


def props_stanza():
    """props.conf as {key: value}; configparser would mangle `[source::...]` and `%`."""
    stanza, values = None, {}
    for raw in PROPS.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            stanza = line
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return stanza, values


# ---------------------------------------------------------------- the view

def test_the_view_is_a_version_1_1_form_whose_only_script_follows_the_theme():
    text = VIEW.read_text(encoding="utf-8")
    root = view_root()
    assert root.tag == "form"
    assert root.get("version") == "1.1"
    # The shared helpers first (the page script asks for that module by id), then the page's own.
    assert [n.strip() for n in root.get("script").split(",")] == ["easyadmin_common.js", "easyadmin_changes.js"]
    assert root.get("stylesheet") == "easyadmin_changes.css"
    css = (APP / "appserver" / "static" / "easyadmin_changes.css").read_text(encoding="utf-8")
    # The table is Splunk's own and follows the theme: no colour of ours to get wrong in one palette.
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    # No inline <script> element: AppInspect fails it.
    assert root.find(".//script") is None
    assert not text.lstrip().startswith("<?xml")
    # Dark mode breaks on a non-ASCII character in the dashboard XML (pattern follow-user-theme).
    text.encode("ascii")


def test_the_view_comes_after_app_management_in_the_navigation():
    names = [v.get("name") for v in ET.parse(str(NAV)).getroot().iter("view")]
    assert names[-2:] == ["app_management", "recent_changes"]


def test_every_token_in_a_search_is_used_as_a_quoted_string():
    """A token pasted raw into SPL lets a filter value become a command."""
    queries = [q.text for q in view_root().iter("query")]
    assert queries
    for query in queries:
        for token in re.findall(r"\$([^$\s]+)\$", query):
            if token.startswith(("ea_time.",)):
                continue
            assert token.endswith("|s"), "token $%s$ is not used through |s in: %s" % (token, query)
    # The time range belongs in <earliest>/<latest>, never in the search text.
    assert "$ea_time" not in table_query()


def test_no_search_names_an_index():
    """The index comes from a macro, so an administrator who moves the log changes one line."""
    for query in view_root().iter("query"):
        assert not re.search(r"\bindex\s*=", query.text), query.text
        assert "_internal" not in query.text
    assert "`easyadmin_audit`" in table_query()


def test_the_table_is_sorted_by_time_without_a_row_limit():
    """A search job does not return events newest first on its own; a bare `sort` stops at 10,000 rows."""
    sorts = re.findall(r"\|\s*sort\b([^|\n]*)", table_query())
    assert [s.split() for s in sorts] == [["0", "-", "_time"]]


def choices():
    root = view_root()
    for inp in root.iter("input"):
        if inp.get("token") == "ea_action":
            return {c.get("value"): c.text for c in inp.findall("choice") if c.get("value") != "*"}
    raise AssertionError("no Action dropdown")


def test_the_action_dropdown_the_filter_and_the_labels_agree():
    query = table_query()
    allowed = re.search(r'where action IN \(([^)]*)\)', query).group(1)
    allowed = set(re.findall(r'"([^"]+)"', allowed))
    labelled = dict(re.findall(r'action="(\w+)","([^"]+)"', query.split("| eval Action=", 1)[1].split("\n", 1)[0]))
    assert allowed == set(choices())
    assert {k: v for k, v in labelled.items()} == choices()


def test_every_action_the_app_logs_is_on_the_page_or_deliberately_left_off():
    logged = set()
    for path in BIN.glob("*.py"):
        for text in logger_formats(path):
            logged.update(re.findall(r"\baction=([a-z_]+)\b", text))
    assert logged, "found no action= in the log lines"
    assert logged <= set(choices()) | NOT_CHANGES, sorted(logged - set(choices()) - NOT_CHANGES)


def test_the_page_says_what_each_state_means():
    html = " ".join(ET.tostring(h, encoding="unicode") for h in view_root().iter("html"))
    # No access: what the page needs and who can grant it.
    assert "_internal" in html and "administrator" in html
    # Nothing matched: names the filters and the range.
    assert "No changes made through Easy Admin match these filters in this time range" in html


# ---------------------------------------------------------------- macros and props

def macros():
    parser = configparser.RawConfigParser(interpolation=None)
    parser.read(str(MACROS), encoding="utf-8")
    return {name: dict(parser.items(name)) for name in parser.sections()}


def test_the_macros_define_the_index_and_the_log():
    found = macros()
    assert found["easyadmin_audit_index"]["definition"] == "index=_internal"
    assert found["easyadmin_audit"]["definition"] == "`easyadmin_audit_index` source=*easyadmin.log"
    for name, body in found.items():
        assert body["iseval"] == "0", name


def test_props_are_search_time_only_and_scoped_to_the_source():
    stanza, values = props_stanza()
    assert stanza == "[source::...easyadmin.log]"
    assert set(values) == {"EVAL-user", "EVAL-action", "EVAL-object", "EVAL-result"}


def test_only_props_are_exported_and_nothing_else():
    exports = []
    stanza = None
    for raw in META.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            stanza = line
        elif line.replace(" ", "").startswith("export="):
            exports.append((stanza, line.split("=", 1)[1].strip()))
    assert exports == [("[props]", "system")]


def action_patterns():
    """The regexes EVAL-action tests a line against, as Python regexes (taken from props.conf itself)."""
    _stanza, values = props_stanza()
    return [p.replace('\\"', '"') for p in re.findall(r'match\(_raw, "((?:[^"\\]|\\.)*)"\)', values["EVAL-action"])]


def logger_formats(path):
    """Every format string passed to logger.info/warning/error in a module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("info", "warning", "error")
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"
                and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            yield node.args[0].value


def audit_formats():
    """The log lines that say who did something: they start with `user=%s` or `User %s exported`."""
    for path in sorted(BIN.glob("*.py")):
        for text in logger_formats(path):
            if text.startswith(("user=%s", "User %s exported")):
                yield path.name, text


def test_every_audit_line_has_a_shape_props_conf_reads():
    """A new `logger.info("user=%s ...")` fails here until props.conf and the view learn it."""
    patterns = [re.compile(p) for p in action_patterns()]
    assert patterns
    seen = 0
    for name, text in audit_formats():
        sample = "2026-12-13 10:00:00,000 INFO " + re.sub(r"%[-+ #0-9.]*[sdr]", "X", text)
        seen += 1
        assert any(p.search(sample) for p in patterns), "%s logs a line props.conf cannot classify: %s" % (name, text)
    assert seen >= 20, "the scan found only %d audit lines; has the logger changed?" % seen


def test_the_scan_notices_a_new_kind_of_line():
    patterns = [re.compile(p) for p in action_patterns()]
    sample = "2026-12-13 10:00:00,000 INFO user=X frobbed the widget"
    assert not any(p.search(sample) for p in patterns)


def test_a_written_value_cannot_change_the_action():
    """A role whose search filter holds `action=delete` is still an edit_role line."""
    patterns = action_patterns()
    line = '2026-12-13 10:00:00,000 INFO user=admin role=r1 updated {"srchFilter": "user=evil action=delete"}'
    assert not re.search(patterns[0], line)
    assert any(re.search(p, line) for p in patterns[1:])


def spl_string(literal):
    """The value of an SPL string literal's body: \\" is a quote, \\\\ a backslash, other escapes stay."""
    return re.sub(r'\\(["\\])', r"\1", literal)


def case_arguments(expression):
    """The top-level arguments of ``case(...)``, split on commas outside strings and brackets."""
    assert expression.startswith("case("), expression
    args, depth, current, i = [], 0, "", len("case(")
    while i < len(expression):
        ch = expression[i]
        if ch == '"':
            end = i + 1
            while expression[end] != '"':
                end += 2 if expression[end] == "\\" else 1
            current += expression[i:end + 1]
            i = end + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                args.append(current.strip())
                return args
            depth -= 1
        if ch == "," and depth == 0:
            args.append(current.strip())
            current = ""
        else:
            current += ch
        i += 1
    raise AssertionError("unbalanced case(): %s" % expression)


STRING = r'"((?:[^"\\]|\\.)*)"'


def read_action(line):
    """What props.conf's EVAL-action gives ``line``: its case() evaluated branch by branch, as Splunk does."""
    _stanza, values = props_stanza()
    args = case_arguments(values["EVAL-action"])
    assert len(args) % 2 == 0, args
    for condition, value in zip(args[::2], args[1::2]):
        pattern = spl_string(re.fullmatch(r"match\(_raw, %s\)" % STRING, condition).group(1))
        if not re.search(pattern, line):
            continue
        literal = re.fullmatch(STRING, value)
        if literal:
            return spl_string(literal.group(1))
        found = re.fullmatch(r"replace\(_raw, %s, %s\)" % (STRING, STRING), value)
        assert found, value
        return re.sub(spl_string(found.group(1)), spl_string(found.group(2)), line)
    return None


@pytest.mark.parametrize("line, action", [
    ('INFO user=admin role=r1 created {"capabilities": ["search"]}', "create_role"),
    ("WARNING user=admin role=r1 create refused: status=403 x", "create_role"),
    ("INFO user=admin role=r1 deleted", "delete_role"),
    ("INFO user=admin role=r1 deleted (splunkd said: x, but the role is gone)", "delete_role"),
    ('INFO user=admin role=r1 deleted (default app "launcher" removed from user preferences)', "delete_role"),
    ('INFO user=admin role=r1 deleted (default app "refused" left in user preferences: no write permission)',
     "delete_role"),
    ('INFO user=admin role=r1 deleted (default app "a" left in user preferences: status=403 x)', "delete_role"),
    ("INFO user=admin role=r1 deleted (default app not checked in user preferences: status=503 x)", "delete_role"),
    ("WARNING user=admin role=r1 delete refused: status=403 x", "delete_role"),
    ("WARNING user=admin role=r1 delete refused: 1 user(s) hold only this role", "delete_role"),
    ('INFO user=admin role=r1 updated {"srchFilter": "user=evil action=delete"}', "edit_role"),
    ('INFO user=admin role=r1 updated {"defaultApp": ""} (default app "launcher" kept in user preferences from an '
     'earlier role of this name, cleared)', "edit_role"),
    ("WARNING user=admin role=r1 update refused: status=400 x", "edit_role"),
    ('INFO user=admin target=u1 updated {"roles": ["user"]}', "edit_user"),
    ("WARNING user=admin target=u1 failed: status=403 x", "edit_user"),
    ('INFO user=admin action=move type=macro app=search to=launcher owner_ns=nobody name="m" ', "move"),
    ("WARNING user=admin action=save refused: request is 2 bytes, over the 1 byte limit", "save"),
    ("INFO User admin exported app search: merged=True contents=all", "export_app"),
    ("INFO User admin exported knowledge objects: objects=3 mode=local", "export_objects"),
    ('WARNING user=admin object="macro\\u0000nobody\\u0000search\\u0000m" change refused: status=400 x', "change"),
    ('WARNING user=admin copy of "m" as "m" in launcher: permissions refused: x', "copy"),
    ('WARNING user=admin copy of "m" as "m" in launcher left behind: x', "copy"),
    # A clone logs these two lines with its own noun: once read as a copy (review of item 188).
    ('WARNING user=admin clone of "m" as "m_clone1" in search: permissions refused: x', "clone"),
    ('WARNING user=admin clone of "m" as "m_clone1" in search left behind: x', "clone"),
])
def test_each_kind_of_line_reads_as_its_action(line, action):
    assert read_action("2026-12-13 10:00:00,000 " + line) == action


def test_every_audit_line_reads_as_an_action_the_page_lists():
    """Not only classified, but classified as something on the page (or deliberately left off)."""
    listed = set(choices()) | NOT_CHANGES
    for name, text in audit_formats():
        for noun in ("copy", "clone") if text.startswith("user=%s %s of ") else ("X",):
            sample = "2026-12-13 10:00:00,000 INFO " + re.sub(r"%[-+ #0-9.]*[sdr]", "X", text.replace("%s of", noun + " of", 1))
            action = read_action(sample)
            # action=%s lines name their action at run time; the dropdown test covers those.
            if action != "X":
                assert action in listed, "%s: %r reads as %r" % (name, text, action)


def test_the_page_script_only_hands_the_theme_to_the_shared_helper():
    """Nothing from the server or the user is written into the page by this script."""
    source = (APP / "appserver" / "static" / "easyadmin_changes.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    assert "common.start(" in code
    assert not re.search(r"\.html\(|innerHTML|\.append\(|\.text\(|document\.write|eval\(", code)


# ---------------------------------------------------------------- the page a refusal came from (item 197)

def page_rex():
    """The view's rex that reads the log-only ``page=`` key of a refusal, as a Python regex."""
    found = [line for line in table_query().splitlines() if line.startswith("| rex ") and "ea_page" in line]
    assert len(found) == 1, found
    return re.compile(re.search(STRING, found[0]).group(1).replace("(?<", "(?P<"))


def test_every_size_refusal_in_the_app_names_its_page():
    """A new endpoint that calls check_request_size without page= would read as 'Role or User management'."""
    calls = 0
    for path in sorted(BIN.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "check_request_size"):
                calls += 1
                keys = {keyword.arg: keyword.value for keyword in node.keywords}
                assert "page" in keys and isinstance(keys["page"], ast.Constant), "%s:%d" % (path.name, node.lineno)
    assert calls >= 4, "the scan found %d calls; has the helper been renamed?" % calls


@pytest.mark.parametrize("line, page", [
    ("WARNING user=admin action=save page=roles refused: request is 2 bytes, over the 1 byte limit", "roles"),
    ("WARNING user=admin action=save page=users refused: request is 2 bytes, over the 1 byte limit", "users"),
    ("WARNING user=admin action=apply page=apps refused: request is 2 bytes, over the 1 byte limit", "apps"),
    # Lines written before the key existed carry no page, and say so.
    ("WARNING user=admin action=save refused: request is 2 bytes, over the 1 byte limit", None),
    # A written value cannot pose as the key: only the fixed place after action= counts.
    ('INFO user=admin role=r1 updated {"srchFilter": "action=save page=users"}', None),
])
def test_the_view_reads_the_page_from_the_fixed_place_in_the_line(line, page):
    found = page_rex().search("2026-12-13 10:00:00,000 " + line)
    assert (found.group("ea_page") if found else None) == page


def test_a_refused_save_reads_as_the_page_it_came_from_and_older_lines_keep_the_shared_name():
    query = table_query()
    page = next(line for line in query.splitlines() if line.startswith("| eval Page="))
    assert 'ea_page="roles","Role management"' in page
    assert 'ea_page="users","User management"' in page
    assert '"Role or User management"' in page  # lines written before the key existed
    # The key is not part of what Details says: it has its own column.
    assert '"^action=\\S+ page=[a-z]+ "' in query


def test_a_created_index_reads_as_create_index_on_index_management_and_names_the_index():
    """Item 200: Create index is on the page (filter, list, Page and Action labels)."""
    query = table_query()
    assert "create_index" in choices() and choices()["create_index"] == "Create index"
    assert 'action IN ("edit_index","create_index"),"Index management"' in query
    line = ('2026-12-16 10:00:00,000 INFO user=admin action=create_index app=search name="splktest_x" '
            'datatype=event clone_of=null values={"maxHotBuckets": "5"}')
    assert read_action(line) == "create_index"
    _stanza, values = props_stanza()
    pattern = re.search(r'match\(_raw, "[^"]*action=\\S\+ \[\^\\"\]\*\? name=\\""\), replace\(_raw, "((?:[^"\\]|\\.)*)", "\\1"\)',
                        values["EVAL-object"])
    assert pattern, "props.conf no longer extracts name=\"...\" for action lines"
    assert re.sub(spl_string(pattern.group(1)), "x", line, flags=re.S) != line
    extracted = re.sub(spl_string(pattern.group(1)), r"\1", line, flags=re.S)
    assert extracted == "splktest_x"


def test_the_line_that_a_change_was_not_checked_is_not_listed():
    """Item 364: the change has its own Applied line. The warning must not add a row, whatever the
    user or object is called."""
    formats = [text for name in ("easyadmin_users_core.py", "easyadmin_apps_core.py")
               for text in logger_formats(BIN / name) if "could not be read back" in text]
    assert len(formats) == 3, formats   # a user save, a disable or enable, a settings edit
    hostile = '"a exported knowledge objects user=x action=delete"'
    for text in formats:
        if text.startswith("%s %s "):
            text = text.replace("%s", "macro", 1)   # the first is a type id from the app's own list
        line = "2026-12-13 10:00:00,000 WARNING " + text.replace("%s", hostile)
        assert read_action(line) is None, line
