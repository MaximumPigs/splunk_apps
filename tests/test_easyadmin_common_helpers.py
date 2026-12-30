"""The shared page helpers in easyadmin_common.js, called directly and held to their Python twins.

The script's comments say its helpers mirror server code ("a unit test keeps the two equal"), but
``tests/test_easyadmin_assets.py`` only compares the constants, by regex over the source. These tests
run the functions themselves in Node (``tests/js/easyadmin_helpers_runner.js``) and compare what
they return with what ``easyadmin_core`` answers for the same input: how long a value is, how a
size reads, what the 413 sentence says. Where the server has no twin (the CSV file is written by
the page alone) the helper is held to the rules the README gives, and to Python's own ``csv``
module reading the file back.

Node is found, and a machine without it skips (CI fails), as in ``test_easyadmin_page_scripts``.
"""

import csv
import io
import json
import os

import pytest

import easyadmin_core as core
from test_easyadmin_page_scripts import node, run_node  # noqa: F401  (``node`` is a fixture)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMON = os.path.join(REPO_ROOT, "apps", "easyadmin", "appserver", "static", "easyadmin_common.js")
RUNNER = os.path.join(REPO_ROOT, "tests", "js", "easyadmin_helpers_runner.js")
MIB = 1024 * 1024


def call(node, tmp_path, cases, common=COMMON):
    """Run each ``(fn, args[, search[, media]])`` in the page script; returns the values, in order.

    ``media`` defines the browser's matchMedia for that case (see the runner); without it there is none.
    """
    config = tmp_path / "helpers.config.json"
    result = tmp_path / "helpers.result.json"
    # ensure_ascii (the default) writes a lone surrogate as an escape, so the file stays valid.
    config.write_text(json.dumps({"cases": [
        dict({"fn": c[0], "args": c[1], "search": c[2] if len(c) > 2 else ""},
             **({"media": c[3]} if len(c) > 3 else {})) for c in cases]}))
    done = run_node(node, [RUNNER, common, str(config), str(result)])
    assert done.returncode == 0, "the runner itself failed:\n%s%s" % (done.stdout, done.stderr)
    results = json.loads(result.read_text())["results"]
    errors = [r["error"] for r in results if "error" in r]
    assert not errors, "\n".join(errors)
    return [r["value"] for r in results]


def one(node, tmp_path, fn, *args, **kwargs):
    return call(node, tmp_path, [(fn, list(args), kwargs.get("search", ""))])[0]


def server_length(text):
    """What the endpoint's ``len(value)`` sees: the text as ``json.loads`` builds it.

    The page sends JSON, in which a lone surrogate is an escape and an astral character a pair
    of them; json.loads joins a pair into one character and keeps a lone one as it is.
    """
    return len(json.loads(json.dumps(text)))


# One entry per way a string's UTF-16 length and its character count can differ.
EMOJI = "\U0001F600"
HIGH, LOW = "\ud83d", "\ude00"
LENGTH_CASES = [
    "", "a", "plain ascii text", "café", "日本語", EMOJI, EMOJI * 3, "a" + EMOJI + "b",
    HIGH, LOW, HIGH * 3, LOW * 3, LOW + HIGH, HIGH + HIGH + LOW, "x" + HIGH, LOW + "x",
    HIGH + "x" + LOW, EMOJI + HIGH, LOW + EMOJI, EMOJI * 2 + HIGH + LOW + "z", "\u0000", "�",
]


def test_the_server_counts_a_surrogate_pair_as_one_character_and_a_lone_one_as_one():
    # The premise of everything below, so a change in how Python reads JSON fails here.
    assert server_length(EMOJI) == 1
    assert server_length(HIGH) == 1 and server_length(LOW) == 1
    assert server_length(HIGH + LOW) == 1
    assert server_length(LOW + HIGH) == 2
    assert len(EMOJI.encode("utf-16-le")) // 2 == 2   # what the page's .length says


def test_valueLength_equals_python_len_on_the_value_the_server_reads(node, tmp_path):
    got = call(node, tmp_path, [("valueLength", [text]) for text in LENGTH_CASES])
    assert got == [server_length(text) for text in LENGTH_CASES]


def test_valueLength_differs_from_the_utf16_length_where_it_must(node, tmp_path):
    # Without this the test above would pass for a valueLength that returned text.length.
    assert one(node, tmp_path, "valueLength", EMOJI * 10) == 10
    assert len(json.loads(json.dumps(EMOJI * 10)).encode("utf-16-le")) // 2 == 20


@pytest.mark.parametrize("limit", [None, 1, 5, 64, core.MAX_VALUE_LENGTH])
def test_tooLong_agrees_with_python_len_at_the_limit(node, tmp_path, limit):
    most = limit or core.MAX_VALUE_LENGTH
    texts = []
    for unit in ("a", EMOJI, HIGH, LOW, "é"):
        for count in (most - 1, most, most + 1, 2 * most - 1, 2 * most, 2 * most + 1):
            if count >= 0:
                texts.append(unit * count)
    # A pair near the end of a string that is just over the limit in units but not in characters.
    texts.append("a" * (most - 1) + EMOJI)
    texts.append("a" * (most - 1) + HIGH + LOW)
    texts.append("a" * most + EMOJI)
    got = call(node, tmp_path, [("tooLong", [text] + ([limit] if limit else [])) for text in texts])
    assert got == [server_length(text) > most for text in texts]


def test_tooLong_uses_the_servers_default_limit_when_none_is_given(node, tmp_path):
    over = "a" * (core.MAX_VALUE_LENGTH + 1)
    at = "a" * core.MAX_VALUE_LENGTH
    assert call(node, tmp_path, [("tooLong", [over]), ("tooLong", [at]), ("tooLong", [over, 0])]) == \
        [True, False, True]


def test_the_shared_script_holds_the_servers_limits(node, tmp_path):
    # The value the script really carries, not the text of its source.
    assert one(node, tmp_path, "MAX_VALUE_LENGTH") == core.MAX_VALUE_LENGTH
    assert one(node, tmp_path, "MAX_REQUEST_BYTES") == core.MAX_REQUEST_BYTES


# ---------------------------------------------------------------- setting length (item 165)

def sent(text, kind):
    """The value the role page would send for what was typed: a list is split, trimmed and
    de-duplicated (the page's own parseList, in Python), anything else is trimmed."""
    if kind != "list":
        return text.strip()
    items = []
    for part in text.split(","):
        part = part.strip()
        if part and part not in items:
            items.append(part)
    return items


def server_refuses(text, kind, field="field"):
    try:
        core._clean_setting(sent(text, kind), kind, field, 1)
    except core.EasyAdminError as err:
        assert any(words in str(err) for words in (
            "longer than", "at most", "at least", "0 or more", "whole number", "non-empty")), str(err)
        return True
    return False


def range_of(field):
    """The range the page is given for a whole-number field: what the model sends."""
    minimum, maximum = core.whole_number_range(field)
    return {"minimum": minimum, "maximum": maximum}


def distinct(count):
    return ",".join("v%d" % n for n in range(count))


LIST_PARSE_CASES = [
    "", " , ,", "a, b, a", " a ,b,,c ", EMOJI + "," + EMOJI + ", x", "a", ",,,", "b,a,b,a,c",
    distinct(40000),
]


def test_the_shared_script_holds_the_servers_list_limit(node, tmp_path):
    assert one(node, tmp_path, "MAX_LIST_VALUES") == core.MAX_LIST_VALUES


def test_parseList_keeps_first_seen_order_trimmed_without_repeats_or_empties(node, tmp_path):
    got = call(node, tmp_path, [("parseList", [text]) for text in LIST_PARSE_CASES])
    assert got == [sent(text, "list") for text in LIST_PARSE_CASES]


def test_parseList_treats_a_key_called_constructor_as_a_value(node, tmp_path):
    assert one(node, tmp_path, "parseList", "constructor, __proto__, constructor") == \
        ["constructor", "__proto__"]


def test_parseList_gives_what_the_server_accepts_unchanged(node, tmp_path):
    text = " a ,b,,c , a"
    (got,) = call(node, tmp_path, [("parseList", [text])])
    assert core._clean_setting(got, "list", "field", 1) == got == ["a", "b", "c"]


SETTING_CASES = [
    ("text", "a" * (core.MAX_VALUE_LENGTH - 1)),
    ("text", "a" * core.MAX_VALUE_LENGTH),
    ("text", "a" * (core.MAX_VALUE_LENGTH + 1)),
    ("text", EMOJI * core.MAX_VALUE_LENGTH),
    ("text", EMOJI * (core.MAX_VALUE_LENGTH + 1)),
    ("text", "  " + "a" * core.MAX_VALUE_LENGTH + "  "),
    ("text", ""),
    ("int", "1" * 5000),
    ("list", distinct(core.MAX_LIST_VALUES)),
    ("list", distinct(core.MAX_LIST_VALUES + 1)),
    ("list", distinct(core.MAX_LIST_VALUES) + ",v0"),
    ("list", distinct(core.MAX_LIST_VALUES) + ",v0,v1,v2"),
    ("list", ",".join(["", "a"] * 1000)),
    ("list", ",".join(["", "a"] * 3000)),
    ("list", "a" * core.MAX_VALUE_LENGTH),
    ("list", "ok, " + "a" * (core.MAX_VALUE_LENGTH + 1)),
    ("list", EMOJI * core.MAX_VALUE_LENGTH),
    ("list", EMOJI * (core.MAX_VALUE_LENGTH + 1)),
    # The edge of the fast path: at most 1,999 characters cannot hold 1,001 values.
    ("list", ",".join(["a"] * 1000)),
    ("list", ",".join(["a"] * 1001)),
    ("list", "a," * 999 + "a"),
    ("list", "a," * 1000 + "a"),
    ("list", ""),
]


@pytest.mark.parametrize("kind", ["text", "list"])
def test_settingProblem_is_set_exactly_when_the_server_refuses_what_would_be_sent(node, tmp_path, kind):
    cases = [text for k, text in SETTING_CASES if k == kind]
    got = call(node, tmp_path, [("settingProblem", [text, kind]) for text in cases])
    assert [bool(problem) for problem in got] == [server_refuses(text, kind) for text in cases]


INT_CASES = [
    "", " ", "-", "-0", "-1", "0", "007", " 5 ", "+5", "1.5", "1e3", "abc", "10 20", "- 1",
    "9007199254740991", "9007199254740992", "-9007199254740991", "-9007199254740992",
    "9" * 400, "0" * 4000 + "7", "1" * core.MAX_VALUE_LENGTH, "1" * (core.MAX_VALUE_LENGTH + 1),
    "\u0663",   # an Arabic-Indic digit: Python's int() would read it, the server's regex does not
]


@pytest.mark.parametrize("field", ["srchJobsQuota", "srchTimeWin"])
def test_settingProblem_for_a_whole_number_is_set_exactly_when_the_server_refuses(
        node, tmp_path, field):
    # The range is the one the endpoint's model sends for the field, not a copy.
    call_args = [[text, "int", range_of(field)] for text in INT_CASES]
    got = call(node, tmp_path, [("settingProblem", args) for args in call_args])
    assert [bool(problem) for problem in got] == \
        [server_refuses(text, "int", field) for text in INT_CASES]


def test_settingProblem_says_which_whole_number_rule_is_broken(node, tmp_path):
    limit = range_of("srchJobsQuota")
    time = range_of("srchTimeWin")

    def say(text, rng):
        return one(node, tmp_path, "settingProblem", text, "int", rng)

    assert say("-1", limit) == "Cannot be negative. Enter 0 or more."
    assert say("-0", limit) == "Cannot be negative. Enter 0 or more."
    for text in ("abc", "1.5", "1e3", "+5", "10 20", ""):
        assert say(text, limit) == "Not a whole number. Enter digits only, such as 10."
        assert say(text, time) == ("Not a whole number. Enter digits, with a minus sign if "
                                   "negative, such as 3600 or -1.")
    assert say("9007199254740992", limit) == \
        "Too large to save. Easy Admin saves at most 9,007,199,254,740,991."
    assert say("-9007199254740992", time) == \
        "Too small to save. Easy Admin saves at least -9,007,199,254,740,991."
    assert say("9007199254740991", limit) == ""
    assert say("-1", time) == "" and say(" -3600 ", time) == "" and say("007", limit) == ""
    # Length is checked first, as the server does.
    assert say("1" * 5000, limit) == \
        "Too long to save: 5,000 characters. Easy Admin saves at most 4,096."


def test_settingProblem_for_a_whole_number_without_a_range_checks_the_format_only(node, tmp_path):
    assert one(node, tmp_path, "settingProblem", "-1", "int") == ""
    assert one(node, tmp_path, "settingProblem", "9" * 400, "int") == ""
    assert one(node, tmp_path, "settingProblem", "abc", "int").startswith("Not a whole number")


def test_settingProblem_says_how_long_the_value_is_and_what_the_limit_is(node, tmp_path):
    assert one(node, tmp_path, "settingProblem", "a" * 5000, "text") == \
        "Too long to save: 5,000 characters. Easy Admin saves at most 4,096."
    # Characters, not UTF-16 units: 4,097 emoji are 8,194 units.
    assert one(node, tmp_path, "settingProblem", EMOJI * 4097, "text") == \
        "Too long to save: 4,097 characters. Easy Admin saves at most 4,096."
    assert one(node, tmp_path, "settingProblem", "1" * 5000, "int", range_of("srchJobsQuota")) == \
        "Too long to save: 5,000 characters. Easy Admin saves at most 4,096."


def test_settingProblem_names_the_count_of_a_long_list_and_the_longest_value_of_a_wide_one(node, tmp_path):
    assert one(node, tmp_path, "settingProblem", distinct(1001), "list") == \
        "Too many values to save: 1,001. Easy Admin saves at most 1,000."
    assert one(node, tmp_path, "settingProblem", "ok, " + "a" * 5000, "list") == \
        "Too long to save: one value is 5,000 characters. Easy Admin saves at most 4,096 per value."
    # The longest of several is named.
    assert one(node, tmp_path, "settingProblem",
               "a" * 4100 + "," + "b" * 6000 + "," + "c" * 4200, "list") == \
        "Too long to save: one value is 6,000 characters. Easy Admin saves at most 4,096 per value."
    # Both rules fail: the count wins, as the server checks it first.
    both = distinct(1001) + "," + "z" * 5000
    assert one(node, tmp_path, "settingProblem", both, "list") == \
        "Too many values to save: 1,002. Easy Admin saves at most 1,000."


def test_settingProblem_of_a_huge_paste_is_quick(node, tmp_path):
    began = time.time()
    assert one(node, tmp_path, "settingProblem", distinct(400000), "list").startswith("Too many")
    # Room for a busy host, node's start included; a quadratic de-duplication takes minutes.
    assert time.time() - began < 30


# ---------------------------------------------------------------- sizes

SIZES = sorted(set([
    0, 1, 1023, 1024, 52428, 52429, 104857, 104858, MIB // 2, MIB - 1, MIB, MIB + 1,
    5 * MIB, 10 * MIB + 524288, 16 * MIB - 1, core.MAX_REQUEST_BYTES, core.MAX_REQUEST_BYTES + 1,
    17 * MIB, 17 * MIB + 262144, 17 * MIB + 786432, 17 * MIB + 3 * 262144 // 2, 20 * MIB, 64 * MIB,
    # Every size that sits exactly half-way between two tenths of a MB (x.25 and x.75), where a
    # rounding rule shows: Python's round() takes the even tenth, Math.round the upper one.
] + [k * 262144 for k in range(0, 80)]))


def test_megabytes_equals_the_servers_wording(node, tmp_path):
    got = call(node, tmp_path, [("megabytes", [count]) for count in SIZES])
    assert got == [core.megabytes(count) for count in SIZES]


def test_megabytes_breaks_a_tie_between_two_tenths_as_the_server_does(node, tmp_path):
    # 0.25 MB is exactly half-way between 0.2 and 0.3: the server says 0.2, and so must the page.
    quarter = MIB // 4
    assert core.megabytes(quarter) == "0.2 MB"
    assert one(node, tmp_path, "megabytes", quarter) == "0.2 MB"
    assert core.megabytes(17 * MIB + quarter) == "17.2 MB"
    assert one(node, tmp_path, "megabytes", 17 * MIB + quarter) == "17.2 MB"


ACTIONS = ["save", "Apply", "export", "request"]


@pytest.mark.parametrize("action", ACTIONS)
def test_sizeRefusal_is_the_sentence_the_server_answers_413_with(node, tmp_path, action):
    sizes = [core.MAX_REQUEST_BYTES + 1, 17 * MIB, 17 * MIB + MIB // 4, 20 * MIB, 64 * MIB + 5]
    got = call(node, tmp_path, [("sizeRefusal", [n, core.MAX_REQUEST_BYTES, action]) for n in sizes])
    for size, text in zip(sizes, got):
        with pytest.raises(core.EasyAdminError) as caught:
            core.check_request_size("x" * size, action=action)
        assert caught.value.status == 413
        assert text == str(caught.value), size


def test_sizeRefusal_names_bytes_under_a_lowered_limit(node, tmp_path):
    # The test hook lowers the cap under 0.1 MB, where a megabyte figure would read "0 MB".
    text = one(node, tmp_path, "sizeRefusal", 120, 100, "save")
    assert text == ("This save is 120 bytes, and one save can send at most 100 bytes. "
                    "Save the changes in smaller batches.")


def test_requestBytes_equals_the_servers_count_of_the_body_it_would_receive(node, tmp_path):
    # The page measures the JSON text it is about to send, in which a lone surrogate is an escape.
    bodies = [json.dumps({"changes": [{"value": text}]}) for text in
              LENGTH_CASES + ["é" * 10, "日" * 10, EMOJI * 10, "tab\there"]]
    bodies += ["", "a" * 1000, json.dumps(["é"], ensure_ascii=False),
               json.dumps([EMOJI], ensure_ascii=False)]
    got = call(node, tmp_path, [("requestBytes", [body]) for body in bodies])
    assert got == [core.request_size(body) for body in bodies]


def test_requestLimit_can_only_lower_the_cap(node, tmp_path):
    cap = core.MAX_REQUEST_BYTES
    cases = [
        ("", cap), ("?x=1", cap), ("?ea_max_request_bytes=1000", 1000),
        ("?a=1&ea_max_request_bytes=5", 5), ("?ea_max_request_bytes=%d" % (cap - 1), cap - 1),
        ("?ea_max_request_bytes=%d" % cap, cap), ("?ea_max_request_bytes=%d" % (cap + 1), cap),
        ("?ea_max_request_bytes=999999999999999", cap), ("?ea_max_request_bytes=0", cap),
        ("?ea_max_request_bytes=-5", cap), ("?ea_max_request_bytes=1.5", cap),
        ("?ea_max_request_bytes=abc", cap), ("?ea_max_request_bytes=", cap),
        ("?ea_max_request_bytes=1e3", cap), ("?ea_max_request_bytes=%2B5", cap),
        ("?ea_max_request_bytes=9999999999999999", cap),
    ]
    got = call(node, tmp_path, [("requestLimit", [], search) for search, _ in cases])
    assert got == [want for _, want in cases]


# ---------------------------------------------------------------- the CSV export

GUARDED_START = ["=", "+", "-", "@", "\t", "\r"]
CSV_VALUES = (
    ["", "plain", "two words", "a,b", 'say "hi"', "line\nbreak", "cr\rhere", "-1", "-0", "42", "-",
     "--1", "-1.5", "-1a", "+1", "=1+1", '=HYPERLINK("http://x")', "@SUM(A1)", "\tindented",
     "'already", "x=y", "a-b", "a+b", "100%", "é日", EMOJI, " =lead space"]
    + [c + "x" for c in GUARDED_START] + [c * 2 for c in GUARDED_START])


def python_reads(cell_text):
    """One cell, as Python's csv module reads it back."""
    if cell_text == "":
        return ""   # csv.reader gives no row for no text; the cell is still one empty field
    rows = list(csv.reader(io.StringIO(cell_text, newline="")))
    assert len(rows) == 1 and len(rows[0]) == 1, cell_text
    return rows[0][0]


def formula_guarded(value):
    """What the README promises: a cell a spreadsheet would run as a formula gets an apostrophe,
    but a plain whole number (-1 is a real value here) does not."""
    whole_number = value[:1] == "-" and value[1:].isdigit() or value.isdigit()
    return "'" + value if value[:1] in GUARDED_START and not whole_number else value


def test_csvCell_guards_what_a_spreadsheet_would_run_and_leaves_the_rest(node, tmp_path):
    got = call(node, tmp_path, [("csvCell", [value]) for value in CSV_VALUES])
    for value, cell in zip(CSV_VALUES, got):
        assert python_reads(cell) == formula_guarded(value), (value, cell)


@pytest.mark.parametrize("value, expected", [
    ("=1+1", "'=1+1"), ("+1", "'+1"), ("-x", "'-x"), ("@a", "'@a"), ("\tx", "'\tx"),
    ("-1", "-1"), ("-250", "-250"), ("-", "'-"), ("-1.5", "'-1.5"), ("--1", "'--1"),
    ("plain", "plain"), ("", ""), ("a,b", '"a,b"'), ('a"b', '"a""b"'), ("a\nb", '"a\nb"'),
    ("=a,b", '"\'=a,b"'), ('="x"', '"\'=""x"""'), ("\rx", "\"'\rx\""),
])
def test_csvCell_matches_the_documented_examples(node, tmp_path, value, expected):
    assert one(node, tmp_path, "csvCell", value) == expected


def test_csvCell_writes_nothing_for_a_missing_value_and_text_for_a_number(node, tmp_path):
    got = call(node, tmp_path, [("csvCell", [None]), ("csvCell", [0]), ("csvCell", [-1]),
                                ("csvCell", [12]), ("csvCell", [True])])
    assert got == ["", "0", "-1", "12", "true"]


def test_csvText_is_a_byte_order_mark_then_crlf_rows_python_reads_back(node, tmp_path):
    rows = [["role", "filter"], ["admin", "=cmd|' /C calc'!A0"], ["a,b", 'q"uote'], ["", "-1"],
            ["multi\nline", EMOJI]]
    text = one(node, tmp_path, "csvText", rows)
    assert text.startswith("﻿")
    assert text.endswith("\r\n")
    back = list(csv.reader(io.StringIO(text[1:], newline="")))
    assert back == [[formula_guarded(cell) for cell in row] for row in rows]


# ---------------------------------------------------------------- effective access (item 184)

import time  # noqa: E402

import easyadmin_users_core as users_core  # noqa: E402
from easyadmin_access_cases import CASES, roles_by_name  # noqa: E402


@pytest.mark.parametrize("case", sorted(CASES))
def test_effectiveAccess_gives_what_the_python_merge_gives(node, tmp_path, case):
    names, contents, own_default = CASES[case]
    lookup = roles_by_name(contents)
    expected = json.loads(json.dumps(users_core.effective_access(names, lookup, own_default)))
    assert one(node, tmp_path, "effectiveAccess", names, lookup, own_default) == expected


GLOB_PATTERNS = ["*", "_*", "main", "ma*", "*n", "m*n", "*a*i*", "**", "a**b", "*_audit", "_a*t", "",
                 "ma*in", "*main*", "_", "_*_", "x*y*z", "*x"]
GLOB_NAMES = ["main", "_audit", "_internal", "", "mmain", "ain", "xyz", "xaybz", "_", "__", "a b",
              "audit_", "mainn", "Main"]


def test_globMatch_equals_pattern_matches(node, tmp_path):
    pairs = [(p, n) for p in GLOB_PATTERNS for n in GLOB_NAMES]
    got = call(node, tmp_path, [("globMatch", [p, n]) for p, n in pairs])
    assert got == [core.pattern_matches(p, n) for p, n in pairs]
    assert any(got) and not all(got)


def test_globMatch_of_a_hostile_pattern_is_quick(node, tmp_path):
    began = time.time()
    got = call(node, tmp_path, [("globMatch", ["*a" * 2000, "a" * 3999 + "b"]),
                                ("globMatch", ["_" + "*a" * 2000, "_" + "a" * 4000])])
    assert got == [False, True]
    assert time.time() - began < 30   # includes starting node; a backtracking RegExp takes minutes


def test_effectiveAccess_of_many_roles_is_quick(node, tmp_path):
    contents = dict(("role%03d" % i, {"capabilities": ["cap%d" % n for n in range(200)],
                                      "srchJobsQuota": i, "imported_roles": ["role%03d" % (i + 1)]})
                    for i in range(500))
    lookup = roles_by_name(contents)
    names = ["role%03d" % i for i in range(0, 500, 10)]
    got = one(node, tmp_path, "effectiveAccess", names, lookup, "")
    assert len(got["roles"]) == 500 and len(got["capabilities"]) == 200


# ---------------------------------------------------------------- the review before saving (item 175)

def test_reviewGroups_orders_owners_without_case_then_tab_attribute_and_item(node, tmp_path):
    lines = [
        {"owner": "power", "tabIndex": 1, "fieldIndex": 0, "item": "b"},
        {"owner": "Admin", "tabIndex": 0, "fieldIndex": 1, "item": "z"},
        {"owner": "power", "tabIndex": 0, "fieldIndex": 1, "item": "a"},
        {"owner": "Admin", "tabIndex": 0, "fieldIndex": 0, "item": "y"},
        {"owner": "power", "tabIndex": -1, "fieldIndex": -1},          # a new role comes first in its group
        {"owner": "Admin", "tabIndex": 0, "fieldIndex": 0, "item": "x"},
        {"owner": "alpha", "tabIndex": 0, "fieldIndex": 0, "item": "q"},
    ]
    groups = one(node, tmp_path, "reviewGroups", lines)
    assert [g["owner"] for g in groups] == ["Admin", "alpha", "power"]
    assert [[line.get("item") for line in g["lines"]] for g in groups] == [
        ["x", "y", "z"], ["q"], [None, "a", "b"]]


def test_reviewGroups_keeps_the_order_of_equal_lines_and_handles_none(node, tmp_path):
    same = [{"owner": "a", "tabIndex": 0, "fieldIndex": 0, "item": "i", "n": n} for n in range(5)]
    assert [line["n"] for line in one(node, tmp_path, "reviewGroups", same)[0]["lines"]] == [0, 1, 2, 3, 4]
    assert one(node, tmp_path, "reviewGroups", []) == []


def test_reviewValueText_joins_lists_and_names_an_empty_value(node, tmp_path):
    got = call(node, tmp_path, [
        ("reviewValueText", [["a", "b"]]), ("reviewValueText", [[]]), ("reviewValueText", [""]),
        ("reviewValueText", [None]), ("reviewValueText", [None, "(role default)"]),
        ("reviewValueText", ["x"]), ("reviewValueText", [0]), ("reviewValueText", [-1])])
    assert got == ["a, b", "(empty)", "(empty)", "(empty)", "(role default)", "x", "0", "-1"]


def test_reviewIsLong_cuts_after_sixty_characters(node, tmp_path):
    assert one(node, tmp_path, "reviewIsLong", "x" * 60) is False
    assert one(node, tmp_path, "reviewIsLong", "x" * 61) is True
    assert one(node, tmp_path, "reviewIsLong", "") is False


# ---------------------------------------------------------------- arrow keys in a grid (item 178)
#
# A grid is rows of cells of controls: shape[row][cell] = [(kind, enabled), ...]. Row 0 is the header
# row. The drawing below is a Role management grid with two roles and three columns.

I, B = "input", "button"


def ctl(kind=I, enabled=True):
    return {"kind": kind, "enabled": enabled}


def shape(rows):
    return [[[ctl(*c) if isinstance(c, tuple) else ctl(c) for c in cell] for cell in row] for row in rows]


def grid():
    #            corner   col a        col b          col c
    return shape([
        [[], [I], [(B), I], [I]],                          # header: column b is an added column (x, box)
        [[I, B], [I], [I], [I]],                           # role 1: row box, Clone, three cells
        [[I, B], [I], [I], [I]],                           # role 2
    ])


def go(node, tmp_path, rows, row, cell, stop, key, ctrl=False):
    return one(node, tmp_path, "gridTargetIn", rows, {"row": row, "cell": cell, "stop": stop},
               {"key": key, "ctrl": ctrl})


def at(row, cell, stop):
    return {"row": row, "cell": cell, "stop": stop}


def test_gridTarget_is_there_to_call(node, tmp_path):
    # A new function: this fails (it is not found) until the helper exists.
    assert go(node, tmp_path, grid(), 1, 1, 0, "ArrowRight") is not None


def test_gridTarget_right_and_left_walk_the_row_through_the_header_controls(node, tmp_path):
    g = grid()
    # row box -> Clone -> cell a -> cell b -> cell c, and back.
    assert go(node, tmp_path, g, 1, 0, 0, "ArrowRight") == at(1, 0, 1)
    assert go(node, tmp_path, g, 1, 0, 1, "ArrowRight") == at(1, 1, 0)
    assert go(node, tmp_path, g, 1, 2, 0, "ArrowRight") == at(1, 3, 0)
    assert go(node, tmp_path, g, 1, 1, 0, "ArrowLeft") == at(1, 0, 1)
    assert go(node, tmp_path, g, 1, 0, 1, "ArrowLeft") == at(1, 0, 0)
    # The header row: the x (button) then the box of a column.
    assert go(node, tmp_path, g, 0, 2, 0, "ArrowRight") == at(0, 2, 1)
    assert go(node, tmp_path, g, 0, 2, 1, "ArrowLeft") == at(0, 2, 0)
    assert go(node, tmp_path, g, 0, 2, 0, "ArrowLeft") == at(0, 1, 0)   # the corner has no control


def test_gridTarget_stops_at_the_edges_and_does_not_wrap(node, tmp_path):
    g = grid()
    assert go(node, tmp_path, g, 1, 3, 0, "ArrowRight") is None
    assert go(node, tmp_path, g, 2, 0, 0, "ArrowLeft") is None
    assert go(node, tmp_path, g, 0, 1, 0, "ArrowLeft") is None          # the corner holds nothing
    assert go(node, tmp_path, g, 0, 1, 0, "ArrowUp") is None
    assert go(node, tmp_path, g, 2, 1, 0, "ArrowDown") is None


def test_gridTarget_up_and_down_keep_the_column_and_reach_the_header_box(node, tmp_path):
    g = grid()
    assert go(node, tmp_path, g, 1, 2, 0, "ArrowDown") == at(2, 2, 0)
    assert go(node, tmp_path, g, 2, 2, 0, "ArrowUp") == at(1, 2, 0)
    # From the first body row up to the column's box, not its x.
    assert go(node, tmp_path, g, 1, 2, 0, "ArrowUp") == at(0, 2, 1)
    assert go(node, tmp_path, g, 1, 1, 0, "ArrowUp") == at(0, 1, 0)
    # Down from the x goes to the cell below; down from the header box too.
    assert go(node, tmp_path, g, 0, 2, 0, "ArrowDown") == at(1, 2, 0)
    assert go(node, tmp_path, g, 0, 2, 1, "ArrowDown") == at(1, 2, 0)


def test_gridTarget_a_row_box_goes_to_the_row_box_and_a_button_to_the_button(node, tmp_path):
    g = grid()
    assert go(node, tmp_path, g, 1, 0, 0, "ArrowDown") == at(2, 0, 0)
    assert go(node, tmp_path, g, 1, 0, 1, "ArrowDown") == at(2, 0, 1)
    assert go(node, tmp_path, g, 2, 0, 1, "ArrowUp") == at(1, 0, 1)
    # The header's corner holds nothing: there is nowhere up from the row's own controls.
    assert go(node, tmp_path, g, 1, 0, 0, "ArrowUp") is None
    # A row without the button (no edit rights on that row) gives the box instead.
    odd = grid()
    odd[2][0] = [ctl(I)]
    assert go(node, tmp_path, odd, 1, 0, 1, "ArrowDown") == at(2, 0, 0)


def test_gridTarget_skips_disabled_controls_in_the_direction_of_travel(node, tmp_path):
    g = grid()
    g[1][2] = [ctl(I, False)]
    g[1][1] = [ctl(I, False)]
    assert go(node, tmp_path, g, 1, 3, 0, "ArrowLeft") == at(1, 0, 1)
    assert go(node, tmp_path, g, 1, 0, 1, "ArrowRight") == at(1, 3, 0)
    # Down over a row whose box is disabled lands on the next one that is enabled.
    g[2][2] = [ctl(I, False)]
    assert go(node, tmp_path, g, 0, 2, 1, "ArrowDown") is None
    assert go(node, tmp_path, g, 0, 3, 0, "ArrowDown") == at(1, 3, 0)
    # Nothing enabled that way: no move.
    for cell in (1, 2, 3):
        g[1][cell] = [ctl(I, False)]
    assert go(node, tmp_path, g, 1, 0, 1, "ArrowRight") is None


def test_gridTarget_home_and_end_go_to_the_ends_of_the_row(node, tmp_path):
    g = grid()
    assert go(node, tmp_path, g, 1, 2, 0, "Home") == at(1, 0, 0)
    assert go(node, tmp_path, g, 1, 2, 0, "End") == at(1, 3, 0)
    assert go(node, tmp_path, g, 0, 2, 1, "Home") == at(0, 1, 0)
    assert go(node, tmp_path, g, 0, 2, 0, "End") == at(0, 3, 0)
    g[1][3] = [ctl(I, False)]
    assert go(node, tmp_path, g, 1, 1, 0, "End") == at(1, 2, 0)


def test_gridTarget_ctrl_home_and_end_go_to_the_first_and_last_box_never_a_header_box(node, tmp_path):
    g = grid()
    assert go(node, tmp_path, g, 2, 3, 0, "Home", ctrl=True) == at(1, 1, 0)
    assert go(node, tmp_path, g, 1, 1, 0, "End", ctrl=True) == at(2, 3, 0)
    # A first and last box that are disabled (a read-only user) are skipped.
    g[1][1] = [ctl(I, False)]
    g[2][3] = [ctl(I, False)]
    assert go(node, tmp_path, g, 2, 2, 0, "Home", ctrl=True) == at(1, 2, 0)
    assert go(node, tmp_path, g, 1, 1, 0, "End", ctrl=True) == at(2, 2, 0)
    # A first row that is disabled whole.
    for cell in (1, 2, 3):
        g[1][cell] = [ctl(I, False)]
    assert go(node, tmp_path, g, 2, 2, 0, "Home", ctrl=True) == at(2, 1, 0)


def test_gridTarget_a_grid_of_one_box_and_a_grid_with_no_enabled_box(node, tmp_path):
    one_box = shape([[[], [I]], [[I], [I]]])
    for key in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"):
        assert go(node, tmp_path, one_box, 1, 1, 0, key) in (None, at(0, 1, 0), at(1, 0, 0))
    assert go(node, tmp_path, one_box, 1, 1, 0, "ArrowRight") is None
    assert go(node, tmp_path, one_box, 1, 1, 0, "ArrowDown") is None
    none = shape([[[], [(I, False)]], [[(I, False)], [(I, False)]]])
    assert go(node, tmp_path, none, 1, 1, 0, "Home", ctrl=True) is None


def test_gridTarget_ignores_a_key_that_is_not_a_movement(node, tmp_path):
    for key in ("a", "Tab", "Enter", " ", "PageDown", "Escape"):
        assert go(node, tmp_path, grid(), 1, 1, 0, key) is None


# ---------------------------------------------------------------- copyName (item 200)
#
# The first free "<source>_copy", "_copy_2", ... shared by the role and index forms. A new helper, so
# it cannot fail before the change.

def test_copyName_takes_the_first_free_suffix(node, tmp_path):
    runner = tmp_path / "copyname.js"
    runner.write_text(
        "var fs = require('fs'); var vm = require('vm');\n"
        "var factory = null;\n"
        "var sandbox = { window: { location: { search: '' } }, TextEncoder: TextEncoder,\n"
        "  define: function (n, d, b) { factory = b; } };\n"
        "vm.createContext(sandbox); vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);\n"
        "var stub = function () { throw new Error('no jQuery'); };\n"
        "var api = factory(stub, { make_url: function (p) { return p; }, getConfigValue: function () { return 'a'; } });\n"
        "var cases = JSON.parse(process.argv[3]);\n"
        "var out = cases.map(function (c) {\n"
        "  return api.copyName(c.source, c.max, function (name) { return c.taken.indexOf(name) !== -1; });\n"
        "});\n"
        "process.stdout.write(JSON.stringify(out));\n")
    cases = [
        {"source": "web", "max": 100, "taken": []},
        {"source": "web", "max": 100, "taken": ["web_copy"]},
        {"source": "web", "max": 100, "taken": ["web_copy", "web_copy_2", "web_copy_3"]},
        {"source": "a" * 100, "max": 100, "taken": []},
        {"source": "a" * 100, "max": 100, "taken": ["a" * 95 + "_copy"]},
    ]
    done = run_node(node, [str(runner), COMMON, json.dumps(cases)])
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got == ["web_copy", "web_copy_2", "web_copy_4", "a" * 95 + "_copy", "a" * 93 + "_copy_2"]
    assert all(len(name) <= 100 for name in got)


# ---------------------------------------------------------------- quoted names (item 333)


@pytest.mark.parametrize("name, expected", [
    ("user", '"user"'), ("", '""'),
    # Nothing is escaped: the pages write the message as text, never as markup.
    ('say "hi" <b>', '"say "hi" <b>"'),
])
def test_quoted_puts_a_name_in_double_quotes(node, tmp_path, name, expected):
    assert one(node, tmp_path, "quoted", name) == expected


def test_quotedList_quotes_each_name_and_joins_them_with_commas(node, tmp_path):
    cases = [[], ["power"], ["admin", "constructor", "a, b"]]
    got = call(node, tmp_path, [("quotedList", [names]) for names in cases])
    assert got == ["", '"power"', '"admin", "constructor", "a, b"']


# ---------------------------------------------------------------- carrying the theme on links

APP = "/en-US/app/easyadmin"
# The page the runner pretends to be on: the helper's third argument.
PAGE = "http://h" + APP + "/role_management?theme=dark"


def themed(node, tmp_path, cases):
    """``themedHref`` for each ``(href, theme)``, as ``(href, theme, PAGE)``."""
    return call(node, tmp_path, [("themedHref", [href, theme, PAGE]) for href, theme in cases])


THEMED = [
    # (href, theme, what the helper answers); None means the link stays as it is
    (APP + "/user_management", "dark", APP + "/user_management?theme=dark"),
    (APP + "/user_management", "light", APP + "/user_management?theme=light"),
    ("user_management?role=a%20b", "dark", APP + "/user_management?role=a%20b&theme=dark"),
    (APP + "/user_management?role=a%26b%3Dc%23d%E2%82%AC", "dark",
     APP + "/user_management?role=a%26b%3Dc%23d%E2%82%AC&theme=dark"),
    ("http://h" + APP + "/index_management", "dark", APP + "/index_management?theme=dark"),
    (APP, "dark", APP + "/role_management?theme=dark"),
    (APP + "/", "dark", APP + "/role_management?theme=dark"),
    (APP + "/?x=1", "light", APP + "/role_management?x=1&theme=light"),
    (APP + "/user_management?theme=light", "dark", APP + "/user_management?theme=dark"),
    (APP + "/user_management?theme=dark&theme=light", "dark", APP + "/user_management?theme=dark"),
    (APP + "/user_management?theme=dark", "dark", None),
    (APP + "/app_management?x=1#precedence", "dark", APP + "/app_management?x=1&theme=dark#precedence"),
    (APP + "/app_management#precedence", "dark", APP + "/app_management?theme=dark#precedence"),
    # Never changed:
    ("#precedence", "dark", None),
    ("", "dark", None),
    ("/en-US/app/search/search", "dark", None),
    ("/en-US/manager/easyadmin/x", "dark", None),
    ("/en-US/app/easyadminx/role_management", "dark", None),
    (APP + "/a/b", "dark", None),
    (APP + "/bad-name", "dark", None),
    (APP + "/..%2Fsearch", "dark", None),
    ("http://other" + APP + "/role_management", "dark", None),
    ("https://h" + APP + "/role_management", "dark", None),
    ("javascript:alert(1)", "dark", None),
    ("mailto:x@example.com", "dark", None),
    ("blob:http://h/1234", "dark", None),
    ("data:text/html,x", "dark", None),
    ("http://[", "dark", None),
    ("\ud83d" + APP + "/x", "dark", None),
    # The URL parser drops a trailing control character, as the browser does for the same href: the answer
    # is the clean path, and nothing raises.
    (APP + "/role_management\u0000", "dark", APP + "/role_management?theme=dark"),
    (APP + "/user_management", "default_system_theme", None),
    (APP + "/user_management", "", None),
    (APP + "/user_management", None, None),
    (APP + "/user_management", "DARK", None),
]


@pytest.mark.parametrize("href, theme, expected", THEMED)
def test_themedHref_carries_the_theme_on_this_apps_own_links_only(node, tmp_path, href, theme, expected):
    assert themed(node, tmp_path, [(href, theme)]) == [expected]


def test_themedHref_never_answers_a_value_that_was_not_asked_for(node, tmp_path):
    # Whatever the page URL or the href holds, the only theme value that can come out is the one passed in.
    got = themed(node, tmp_path, [(APP + "/user_management?theme=%3Cscript%3E", "dark")])
    assert got == [APP + "/user_management?theme=dark"]


def test_themedHref_keeps_a_non_http_page_untouched(node, tmp_path):
    got = call(node, tmp_path, [("themedHref", [APP + "/user_management", "dark", "about:blank"])])
    assert got == [None]


def test_the_default_view_is_the_one_the_navigation_defaults_to(node, tmp_path):
    nav = open(os.path.join(REPO_ROOT, "apps", "easyadmin", "default", "data", "ui", "nav", "default.xml"),
               encoding="utf-8").read()
    import re
    default = re.search(r'<view\s+name="([^"]+)"\s+default="true"', nav)
    assert default, "default/data/ui/nav/default.xml has no default view"
    assert one(node, tmp_path, "DEFAULT_VIEW") == default.group(1)


# ------------------------------------------- the words of "Copy to N selected" (items 280 and 284)

USERS = ("selected user", "selected users")


def outcome(node, tmp_path, copied=0, already=0, hidden=0, value="Europe/London"):
    return one(node, tmp_path, "copyOutcome", {"copied": copied, "already": already, "hidden": hidden,
                                                "label": "Time zone", "value": value,
                                                "one": USERS[0], "many": USERS[1]})


@pytest.mark.parametrize("counts,lines", [
    ({"copied": 1}, ["Copied Time zone Europe/London to 1 selected user."]),
    ({"copied": 2}, ["Copied Time zone Europe/London to 2 selected users."]),
    ({"copied": 2, "already": 1}, ["Copied Time zone Europe/London to 2 selected users.",
                                   "1 already holds it, so nothing was staged for it."]),
    ({"copied": 1, "already": 2}, ["Copied Time zone Europe/London to 1 selected user.",
                                   "2 already hold it, so nothing was staged for them."]),
    ({"already": 1}, ["Nothing was staged: 1 selected user already holds Time zone Europe/London."]),
    ({"already": 2}, ["Nothing was staged: 2 selected users already hold Time zone Europe/London."]),
    ({"copied": 1, "hidden": 1}, ["Copied Time zone Europe/London to 1 selected user.",
                                  "1 selected user is hidden by the filters and was not changed."]),
    ({"already": 1, "hidden": 2}, ["Nothing was staged: 1 selected user already holds Time zone Europe/London.",
                                   "2 selected users are hidden by the filters and were not changed."]),
])
def test_copyOutcome_says_what_was_copied_what_was_held_and_what_was_hidden(node, tmp_path, counts, lines):
    assert outcome(node, tmp_path, **counts) == lines


def test_copyLabel_has_the_visible_words_first_and_then_what_is_copied(node, tmp_path):
    got = one(node, tmp_path, "copyLabel", 1, "Time zone", "Europe/London", *USERS)
    assert got == {"text": "Copy to 1 selected",
                   "name": "Copy to 1 selected: Time zone Europe/London to 1 selected user"}
    got = one(node, tmp_path, "copyLabel", 3, "Max hot buckets", "5", "selected index", "selected indexes")
    assert got == {"text": "Copy to 3 selected",
                   "name": "Copy to 3 selected: Max hot buckets 5 to 3 selected indexes"}


@pytest.mark.parametrize("value,shown", [
    ("x" * 60, "x" * 60),
    ("x" * 61, "x" * 60 + "\u2026"),
    ("x" * 1023, "x" * 60 + "\u2026"),
    ("x" * 59 + EMOJI + "tail", "x" * 59 + "\u2026"),  # never half of a surrogate pair
])
def test_a_long_copied_value_is_cut_without_splitting_a_character(node, tmp_path, value, shown):
    assert outcome(node, tmp_path, copied=1, value=value) == [
        "Copied Time zone %s to 1 selected user." % shown]
    assert one(node, tmp_path, "copyLabel", 1, "Time zone", value, *USERS)["name"] == \
        "Copy to 1 selected: Time zone %s to 1 selected user" % shown


# ---------------------------------------------------------------- imported settings (item 313)

from easyadmin_imported_cases import CASES as IMPORTED_CASES, NOT_REPORTED, RULED, splunkd_imported  # noqa: E402


def _sources(sources):
    return [{"role": role, "value": value} for role, value in sources]


@pytest.mark.parametrize("case", sorted(IMPORTED_CASES))
def test_importedSetting_gives_what_splunkd_reports(node, tmp_path, case):
    field, sources, expected = IMPORTED_CASES[case]
    assert splunkd_imported(field, sources) == expected, "premise: the oracle agrees with the written answer"
    assert one(node, tmp_path, "importedSetting", field, _sources(sources)) == expected
    # The order the roles were reached in changes nothing.
    assert one(node, tmp_path, "importedSetting", field, _sources(sources[::-1])) == expected


def test_importedSetting_has_no_rule_for_what_splunkd_does_not_report(node, tmp_path):
    got = call(node, tmp_path, [("importedSetting", [field, _sources([("a", "5")])])
                                for field in NOT_REPORTED + ("nonsense", "__proto__", "constructor")])
    assert got == [None] * len(got)
    assert all(one(node, tmp_path, "importedSetting", field, []) is not None for field in RULED)


def test_importedSetting_will_not_guess_from_a_value_that_is_not_a_whole_number(node, tmp_path):
    bad = ["", "many", "1.5", "1e3", " ", None, "Infinity"]
    fields = ("srchJobsQuota", "srchTimeWin", "srchTimeEarliest")
    got = call(node, tmp_path, [("importedSetting", [field, _sources([("a", "1"), ("b", value)])])
                                for field in fields for value in bad])
    assert got == [None] * len(got)
    # A typed "007" is what splunkd will store as 7.
    assert one(node, tmp_path, "importedSetting", "srchJobsQuota", _sources([("a", "007")])) == "7"


# ---------------------------------------------------------------- the theme a user wants

NO_MATCH_MEDIA = object()

PREFERRED = [
    # (saved theme, what the browser's matchMedia answers, the theme wanted)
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
