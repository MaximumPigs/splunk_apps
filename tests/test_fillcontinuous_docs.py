"""The documented syntax must list every option the command declares.

The README, the Splunkbase listing and the command's own docstring each carry a
synopsis, and a new option (maxrows) once reached the option table but not the
synopsis. searchbnf.conf carries a fourth, the one the Search Assistant shows
while a search is typed, for the command and for its fillgaps alias. Reading the
options from the command keeps all of them from drifting.
"""

import os
import re

import pytest

fillcontinuous = pytest.importorskip(
    "fillcontinuous",
    reason="vendored splunklib is missing; run scripts/vendor_splunklib.py",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "apps", "fillcontinuous")


def declared_options():
    """Options this command adds, not the SDK's inherited ones or the by list."""
    from splunklib.searchcommands.decorators import Option
    cls = fillcontinuous.FillContinuousCommand
    inherited = {name for base in cls.__mro__[1:] for name, value in vars(base).items()
                 if isinstance(value, Option)}
    return sorted(name for name, value in vars(cls).items()
                  if isinstance(value, Option) and name not in inherited and name != "by")


def synopsis(text):
    """The first fenced block after a line that starts the syntax."""
    match = re.search(r"\n(?:```[a-z]*\n|\s+\.\. code-block::\n)(\s*fillcontinuous \[.*?)(?:\n```|\n\s*\n)",
                      text, re.S)
    assert match, "no fillcontinuous synopsis found"
    return match.group(1)


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_the_command_declares_the_options_we_expect():
    # Guards the helper itself: an empty list would make every check below pass.
    assert {"span", "fillvalue", "marker", "start", "end", "maxbuckets", "maxrows"} <= set(declared_options())


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "bin", "fillcontinuous.py"),
])
def test_every_option_is_in_the_synopsis(where):
    text = synopsis(read(*where))
    missing = [name for name in declared_options() if name + "=" not in text]
    assert not missing, "%s synopsis lacks %s" % ("/".join(where), missing)


def searchbnf_syntax(stanza):
    """The syntax line of one searchbnf.conf stanza."""
    text = read("apps", "fillcontinuous", "default", "searchbnf.conf")
    match = re.search(r"^\[%s-command\]\n(?:(?!\[).*\n)*?syntax = (.*)$" % re.escape(stanza),
                      text, re.M)
    assert match, "no syntax line in [%s-command]" % stanza
    return match.group(1)


@pytest.mark.parametrize("stanza", ["fillcontinuous", "fillgaps"])
def test_every_option_is_in_the_search_assistant_syntax(stanza):
    text = searchbnf_syntax(stanza)
    missing = [name for name in declared_options() if "(%s=" % name not in text]
    assert not missing, "searchbnf.conf [%s-command] syntax lacks %s" % (stanza, missing)


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("apps", "fillcontinuous", "default", "searchbnf.conf"),
    ("splunkbase", "fillcontinuous", "listing.md"),
])
def test_the_documented_ranges_follow_the_ceilings(where):
    # The ceilings are enforced in the core; a documented range that drifted
    # from them would tell people the wrong thing to type.
    text = read(*where)
    for ceiling in (fillcontinuous.DEFAULT_MAX_BUCKETS, fillcontinuous.DEFAULT_MAX_ROWS):
        assert re.search(r"from 1 to %d\b" % ceiling, re.sub(r"\\\n\s*", "", text)), \
            "%s does not say 'from 1 to %d'" % ("/".join(where), ceiling)


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "bin", "fillcontinuous.py"),
])
def test_the_synopsis_shows_the_search_window_keywords(where):
    text = synopsis(read(*where))
    assert "start=<epoch>|earliest" in text and "end=<epoch>|latest" in text


@pytest.mark.parametrize("stanza", ["fillcontinuous", "fillgaps"])
def test_the_search_assistant_syntax_shows_the_search_window_keywords(stanza):
    text = searchbnf_syntax(stanza)
    assert "(start=(<epoch>|earliest))?" in text and "(end=(<epoch>|latest))?" in text


@pytest.mark.parametrize("where", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "default", "searchbnf.conf"),
])
def test_the_documents_use_the_keywords_in_their_example(where):
    assert "start=earliest end=latest" in read(*where)


def test_the_readmes_appinspect_section_carries_no_version_that_goes_stale():
    # The line once read "version 1.1.19: 81 passed" two releases after the app
    # moved on. The verify pipeline and the release workflow hold the result for
    # each version; the README states only what stays true.
    text = read("apps", "fillcontinuous", "README.md")
    section = text.split("\n## AppInspect\n", 1)[1].split("\n## ", 1)[0]
    assert not re.search(r"\d+\.\d+\.\d+", section.split("- `", 1)[0]), section
    assert not re.search(r"\d+ passed", section), section


_COUNT_WORDS = {"no": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _stated_warnings(section):
    """The warning count the AppInspect section states, or None when it states none.

    Takes the singular and "no warnings" too: a later AppInspect run with fewer
    warnings must be describable without editing this test.
    """
    stated = re.search(r"\band (no|one|two|three|four|five|\d+) warnings?\b", section)
    if not stated:
        return None
    word = stated.group(1)
    return int(word) if word.isdigit() else _COUNT_WORDS[word]


@pytest.mark.parametrize("sentence,count", [
    ("no manual checks**, and three warnings. All three", 3),
    ("no manual checks**, and one warning. It is", 1),
    ("no manual checks**, and no warnings.", 0),
    ("no manual checks**, and 12 warnings.", 12),
    ("no manual checks**.", None),
])
def test_the_stated_warning_count_is_read_in_every_form(sentence, count):
    assert _stated_warnings(sentence) == count


def test_the_readmes_warning_count_matches_the_warnings_it_explains():
    text = read("apps", "fillcontinuous", "README.md")
    section = text.split("\n## AppInspect\n", 1)[1].split("\n## ", 1)[0]
    stated = _stated_warnings(section)
    assert stated is not None, section
    assert stated == len(re.findall(r"^- `check_", section, re.M)), section


def test_the_listing_does_not_deny_the_file_the_command_reads():
    # It once said the add-on "reads and writes no files" long after the command
    # had begun reading the search's own info file for its zone and time range.
    text = " ".join(read("splunkbase", "fillcontinuous", "listing.md").split())
    assert '"info.csv"' in read("apps", "fillcontinuous", "bin", "fillcontinuous.py")
    assert "reads and writes no files" not in text
    assert "`info.csv`" in text


@pytest.mark.parametrize("path", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
])
def test_the_published_texts_say_record_is_refused_and_what_earlier_versions_left(path):
    # record=true once saved the search's job folder on the search head. The
    # command does not remove what is there, so the admin is told what to look for.
    text = " ".join(read(*path).split())
    assert "`record=true` is refused" in text
    assert "`record=` and `show_configuration=` take true or false" not in text
    assert "Two things can make it write" not in text
    assert "`FillContinuousCommand-`" in text
    # Not "an administrator": the admin role on Splunk Cloud has no access to
    # the search head's files, so that advice could not be followed there.
    assert "Someone with access to the search head's files can" in text
    assert "An administrator can" not in text
    assert "`$SPLUNK_HOME/var/run/splunklib.searchcommands/recordings/`" in text


def test_the_bucket_limit_docs_say_the_message_names_the_times():
    """From 1.1.29 the refusal names the earliest and latest time (item 402).

    The README used to tell people to look for the bad row themselves; its quotes
    of the message are the code's own text, so they cannot drift from it.
    """
    from fillcontinuous_core import build_grid, too_many_buckets_message
    with open(os.path.join(APP, "README.md"), encoding="utf-8") as handle:
        readme = handle.read()
    listing_path = os.path.join(ROOT, "splunkbase", "fillcontinuous", "listing.md")
    with open(listing_path, encoding="utf-8") as handle:
        listing = handle.read()
    assert "look for such rows." not in readme
    assert "names the earliest and latest time" in readme
    assert "names the earliest and latest time" in listing
    assert "1.1.29" in readme and "1.1.29" in listing
    with pytest.raises(Exception) as excinfo:
        build_grid([0, 1e300], 86400.0)
    assert str(excinfo.value) in readme
    inferred = too_many_buckets_message(
        0.5, 100000, True, 1767225600.5, 1767312000)
    assert inferred in readme


def test_the_order_docs_say_text_order_like_stats_and_how_to_get_numeric_order():
    """Group-by values come out as text, as `stats by` gives them (item 413).

    Observed on the dev Splunk: stats orders "9", "10", "2" as 10, 2, 9, and so does the command.
    """
    for path in (os.path.join(APP, "README.md"),
                 os.path.join(ROOT, "splunkbase", "fillcontinuous", "listing.md")):
        with open(path, encoding="utf-8") as handle:
            text = " ".join(handle.read().split())
        assert "then by the group-by values** as text, field by field" in text, path
        assert "`10` comes before `2`" in text, path
        assert "`| sort 0 _time num(<field>)`" in text, path


_CALENDAR_DOCS = [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
    ("apps", "fillcontinuous", "default", "searchbnf.conf"),
]


def _flat(path):
    return " ".join(read(*path).replace("\\\n", " ").split())


def _multiples(kind):
    from fillcontinuous_core import _CALENDAR_MULTIPLES
    counts = list(_CALENDAR_MULTIPLES[kind][1])
    if kind == "y":
        assert counts == list(range(counts[0], counts[-1] + 1))
        return "%d to %d" % (counts[0], counts[-1])
    return ", ".join(str(n) for n in counts[:-1]) + " or %d" % counts[-1]


@pytest.mark.parametrize("path", _CALENDAR_DOCS, ids=["readme", "listing", "searchbnf"])
def test_the_published_texts_list_the_calendar_spans_the_command_takes(path):
    text = _flat(path).replace("`", "")
    for said in ("%s with mon" % _multiples("mon"), "%s with q" % _multiples("q"),
                 "%s with y" % _multiples("y")):
        assert said in text, (path, said)
    # And none still says they are refused, or gives the fill-by-day route as
    # the way to get them.
    assert "fixed-width units only" not in text.lower()
    assert "are rejected, not approximated" not in text
    assert "uses a calendar unit" not in text
    assert "fill at span=1d, then bin by month" not in text


@pytest.mark.parametrize("path", _CALENDAR_DOCS[:2], ids=["readme", "listing"])
def test_the_published_monthly_average_leaves_an_empty_month_empty(path):
    # With the default 0 an empty month would read as a real average of 0.
    assert ('| bin _time span=1mon | stats avg(bytes) as bytes by _time, host '
            '| fillcontinuous span=1mon fillvalue="" by host') in _flat(path)


def test_the_search_assistant_has_a_monthly_example():
    assert ('| bin _time span=1mon | stats avg(bytes) as bytes by _time, host '
            '| fillcontinuous span=1mon fillvalue="" by host') in _flat(_CALENDAR_DOCS[2])


def test_the_readme_quotes_the_calendar_messages_as_the_command_writes_them():
    from fillcontinuous_core import (CalendarSpan, FillContinuousError,
                                     build_calendar_grid, off_grid_message, parse_span)
    text = _flat(_CALENDAR_DOCS[0])
    assert off_grid_message((1767312000,), 57, parse_span("1mon"), False) in text
    with pytest.raises(FillContinuousError) as refused:
        parse_span("5mon")
    assert str(refused.value) in text
    with pytest.raises(FillContinuousError) as no_zone:
        build_calendar_grid([0], CalendarSpan("1mon", 1, False))
    assert str(no_zone.value) in text


def test_the_readme_quotes_the_monthly_ending_of_the_off_grid_warning():
    from fillcontinuous_core import off_grid_message
    said = off_grid_message((1767225600, 1767231000), 1, 31 * 86400.0, True)
    ending = said[said.index("For monthly rows"):]
    assert "`%s`" % ending in _flat(_CALENDAR_DOCS[0]), ending


@pytest.mark.parametrize("path", _CALENDAR_DOCS[:2])
def test_the_docs_name_the_where_clause_that_leaves_a_search_with_no_latest_time(path):
    from fillcontinuous_core import all_time_note
    text = _flat(path)
    assert "`%s`" % all_time_note("end") in text
    assert "where clause" in text and "tstats" in text and "19 January 2038" in text


def test_the_search_assistant_names_the_where_clause_case():
    text = _flat(_CALENDAR_DOCS[2])
    assert "tstats or mstats where clause with only earliest= gives no latest time" in text


def test_the_readme_quotes_the_one_bucket_message_as_the_command_writes_it():
    from fillcontinuous_core import one_bucket_note
    assert "`%s`" % one_bucket_note() in _flat(_CALENDAR_DOCS[0])


@pytest.mark.parametrize("path", _CALENDAR_DOCS)
def test_the_published_texts_say_one_bucket_without_a_span_returns_the_rows(path):
    assert "one time bucket" in _flat(path), path


def test_the_troubleshooting_entry_quotes_the_refusal():
    listing = _flat(_CALENDAR_DOCS[1])
    assert "is not a calendar span Splunk's bin makes" in listing
    assert "Supported units are us, ms, cs, ds, s, m (minutes), h, d, w, mon, q and y." in listing


@pytest.mark.parametrize("path", _CALENDAR_DOCS, ids=["readme", "listing", "searchbnf"])
def test_the_published_texts_state_how_a_left_out_span_is_worked_out(path):
    """Item 450: the smallest gap that divides the others, within its limits."""
    from fillcontinuous_core import _FINEST_BUCKETS_PER_TIME, _FINEST_GAP_SECONDS
    assert _FINEST_GAP_SECONDS == 1
    text = _flat(path).replace("`", "")
    for said in ("the smallest gap", "every other gap is a whole multiple of it",
                 "%d buckets for each distinct" % _FINEST_BUCKETS_PER_TIME,
                 "more than a second" if path[-1] != "searchbnf.conf" else "over a second",
                 "else the most common" if path[-1] == "searchbnf.conf" else "most common gap"):
        assert said in text, (path, said)
    assert "The most common gap still decides" not in text
    assert "inferred from the most common gap" not in text


def test_the_option_help_states_how_a_left_out_span_is_worked_out():
    text = " ".join(read("apps", "fillcontinuous", "bin", "fillcontinuous.py").split())
    assert ("the smallest one where every other is a whole multiple of it and it is over a "
            "second (within limits, see the README), else the most common one") in text
    assert "Inferred from the most common gap" not in text


@pytest.mark.parametrize("path", _CALENDAR_DOCS, ids=["readme", "listing", "searchbnf"])
def test_the_published_texts_tell_a_day_typed_in_hours_from_a_d_span(path):
    """Item 454: 24h is bin's fixed grid, and the texts say so from the parser."""
    from fillcontinuous_core import ClockSpan, parse_span, span_text
    assert isinstance(parse_span("24h"), ClockSpan) and span_text(parse_span("24h")) == "24h"
    text = _flat(path).replace("`", "").replace("\\ ", "")
    assert "24h" in text
    assert ("is a fixed length" in text if path[-1] != "README.md"
            else "A span typed in h or a shorter unit" in text), path
    assert "1 January 1970" in text, path
    if path[-1] != "searchbnf.conf":
        # Hours, minutes and seconds alike are not a d span.
        assert all(typed in text for typed in ("24h", "1440m", "86400s")), path
        # How the case the rows cannot settle is decided, and the two limits.
        assert "London in winter" in text and "decides" in text, path
        assert "A span you leave out names no unit" in text, path
        assert "span=24h" in text and "aligntime=" in text, path
        # The rows cannot show their bin across both changes of a year either.
        assert "a gap that holds both changes of a year" in text, path


@pytest.mark.parametrize("path", _CALENDAR_DOCS[:2], ids=["readme", "listing"])
def test_the_published_texts_name_the_event_fields_left_empty(path):
    """Item 459: the list is read from the code, so a name added there is owed here."""
    from fillcontinuous_core import _EVENT_FIELDS
    text = _flat(path)
    for name in _EVENT_FIELDS:
        said = "`date_*`" if name.startswith("date_") else "`%s`" % name
        assert said in text, (path, name)
    # table drops the hidden fields only when its fields are named.
    for said in ("`tag::`", "`_raw`", "| fillnull value=0 source", "1.1.39",
                 "`table` with the fields named", "`table _time *`"):
        assert said in text, (path, said)


@pytest.mark.parametrize("path", _CALENDAR_DOCS + [("apps", "fillcontinuous", "bin",
                                                   "fillcontinuous.py")],
                         ids=["readme", "listing", "searchbnf", "option help"])
def test_the_published_texts_say_added_rows_between_events_leave_those_fields_empty(path):
    text = _flat(path).replace("`", "")
    assert "Splunk's own event fields" in text, path
    assert "hold the fill value in fields such as index and source" not in text, path


def test_the_readme_says_times_under_a_microsecond_apart_only_can_read_as_two_buckets():
    """Item 470: pairs 0.9 us apart are read either way, as the stored _time falls."""
    from fillcontinuous_core import fill
    counts = set()
    for nanos in range(0, 2000000, 1000):
        times = ["1767225600.%09d" % nanos, "1767225600.%09d" % (nanos + 900)]
        counts.add(fill([{"_time": moment, "host": "a"} for moment in times],
                        ["host"]).bucket_count)
    assert counts == {1, 2}
    text = _flat(("apps", "fillcontinuous", "README.md"))
    assert "0.9 microseconds can read as a whole one" in text


def test_a_quoted_name_that_starts_like_an_option_is_that_option_as_the_readme_says():
    """The one quoted name with = that is not a field: README, Syntax (#482)."""
    import types

    from splunklib.searchcommands.decorators import Option

    text = " ".join(read("apps", "fillcontinuous", "README.md").split())
    assert "before its first `=` is one of the command's options" in text
    assert '| rename "end=x" as endx | fillcontinuous span=1h by endx | rename endx as "end=x"' in text

    cls = fillcontinuous.FillContinuousCommand
    names = sorted({name for klass in cls.__mro__ for name, value in vars(klass).items()
                    if isinstance(value, Option)})
    assert {"span", "by", "record", "logging_level"} <= set(names), names
    for name in names + ["nosuchoption"]:
        command = cls()
        command.options.reset()
        arg = "%s=x" % name
        command._metadata = types.SimpleNamespace(searchinfo=types.SimpleNamespace(
            args=["by", arg], raw_args=["by", '"%s"' % arg]))
        command._protocol_v2_option_parser(arg)
        assert (arg in command._equals_fields) == (name == "nosuchoption"), name


def test_the_readme_quotes_the_message_for_a_single_quoted_name_with_an_equals_sign():
    """Item 484: the message in the README is the one the command writes."""
    from fillcontinuous_core import refused_options_message, single_quoted_equals_args

    command = fillcontinuous.FillContinuousCommand()
    command.options.reset()
    valid, also = command._option_names()
    assert single_quoted_equals_args(["by", "'a=b'"]) == {"'a=b'"}
    message = refused_options_message([("single", "'a", "b'")], valid, also)
    text = _flat(("apps", "fillcontinuous", "README.md"))
    assert "`by 'a=b'` stops with `%s`" % message in text


@pytest.mark.parametrize("path,heading", [
    (_CALENDAR_DOCS[0], "\n## Behaviour worth knowing\n"),
    (_CALENDAR_DOCS[1], "\n### Things worth knowing\n"),
], ids=["readme", "listing"])
def test_the_published_texts_say_a_running_search_shows_no_added_rows(path, heading):
    """Item 483: Splunk Web's preview does not run the command, so gaps seen there are no fault.

    Item 486: a real-time search has only its preview until it is stopped.
    """
    section = " ".join(read(*path).split(heading, 1)[1].split("\n## ", 1)[0].split())
    for said in ("Rows are added when the search finishes, not in previews",
                 "without the added rows and without the `marker` column",
                 "A real-time search shows no added rows while it runs",
                 "on the search page or in a dashboard panel",
                 "Once you stop the search, the added rows and the `marker` column are there",
                 "use an ordinary time range, such as the last 5 minutes, and give the panel a refresh interval"):
        assert said in section, (path, said)


@pytest.mark.parametrize("path", [
    ("apps", "fillcontinuous", "README.md"),
    ("splunkbase", "fillcontinuous", "listing.md"),
])
def test_the_warnings_for_rows_without_a_time_are_quoted_as_the_command_writes_them(path):
    from fillcontinuous_core import no_time_message

    text = _flat(path)
    for skipped, undated, nothing_filled in [
            (3, 3, True), (3, 0, True), (3, 1, True), (1, 1, False), (1, 0, False)]:
        assert no_time_message(skipped, undated, nothing_filled) in text, (path, undated, nothing_filled)
    assert "stats count by _time, host" in text
    assert "`strptime` leaves `_time` empty, which gives this warning too" in text
    assert "bin or stats before this command" not in text
    assert "Run `bin` or `stats`" not in text


@pytest.mark.parametrize("path", _CALENDAR_DOCS + [
    ("apps", "fillcontinuous", "bin", "fillcontinuous.py")],
    ids=["readme", "listing", "searchbnf", "option-help"])
def test_the_published_texts_say_span_takes_a_snap(path):
    assert "1w@w1" in _flat(path), path


@pytest.mark.parametrize("path", _CALENDAR_DOCS[:2], ids=["readme", "listing"])
def test_the_published_texts_say_what_a_snap_does_and_which_are_refused(path):
    from fillcontinuous_core import FillContinuousError, parse_span

    text = _flat(path)
    assert "the real rows decide the weekday" in text.replace("*", ""), path
    for snap in ("1w@w1+6h", "1w@mon"):
        with pytest.raises(FillContinuousError):
            parse_span(snap)
        assert "`%s`" % snap in text, (path, snap)
    with pytest.raises(FillContinuousError) as refused:
        parse_span("1w@mon")
    assert "`%s`" % refused.value in text, path


def test_the_listing_says_to_correct_a_refused_snap_in_bin_too():
    # bin takes 1w@mon and ignores it, so a person told only to leave the snap
    # out of this command would keep weeks that begin on the wrong day.
    text = _flat(_CALENDAR_DOCS[1])
    assert "When `bin` was given the same snap, correct it there too" in text
    assert "leave it out here and keep it in `bin`" not in text
