# coding=utf-8
#
# Copyright 2026 MaximumPigs - https://github.com/maximumpigs
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License. You may obtain a copy of
# the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations under
# the License.

"""Gap filling for time-binned Splunk results, independent of splunklib.

``timechart`` and ``makecontinuous`` both densify a sparse time series, but only
along a single dimension. ``makecontinuous`` has no concept of group-by fields,
so given results split across several it does not error: it inserts one row per
missing bucket, carrying no group-by values at all, rather than one row per
series. This module does the same job keyed on the whole tuple of group-by
fields, so every series gets its own row in every bucket.

The bucket grid is anchored on the timestamps actually present in the data:
synthetic buckets go *between* consecutive observed times and, with
``range_start`` or ``range_end``, before the first or after the last. They are
counted from a real row, never from a fabricated origin. That keeps generated rows aligned with
whatever binning produced the input. Day and week boundaries are not a constant
number of seconds apart across a daylight-saving transition. Given the search
user's UTC offsets (``utc_offset``), buckets of a whole number of days are
stepped in whole local days, so they keep the local time of day of the real rows.
Without them, a gap of one span plus or minus the clock shift is counted by
rounding: no bucket is ever added within the shift of a real one.

A day typed in hours or a smaller unit (a ClockSpan: 24h, 1440m) is another
bin: Splunk puts it on whole multiples of the span from the epoch in every zone.
Rows that are all on that grid are stepped in fixed seconds.

Months, quarters and years (a CalendarSpan) are not numbers of seconds at all.
Their buckets begin at local midnight on the 1st, counted in calendar months from
the earliest row's month (January of its year for a span in years), and need the
UTC offsets: there is nothing to fall back to without them.

Nothing here imports splunklib, so the logic is unit testable without a Splunk
install or the vendored SDK on sys.path.
"""

import bisect
import collections
import datetime
import difflib
import functools
import math
import re

__all__ = [
    "CalendarSpan",
    "ClockSpan",
    "DEFAULT_MAX_BUCKETS",
    "DEFAULT_MAX_ROWS",
    "FillContinuousError",
    "FillResult",
    "bare_field_tokens",
    "build_calendar_grid",
    "build_grid",
    "check_marker",
    "check_range_bound",
    "check_range_order",
    "field_names",
    "fill",
    "off_grid_gaps",
    "off_grid_message",
    "infer_span",
    "is_bare_file_name",
    "is_realtime_sid",
    "parse_field_list",
    "parse_field_name",
    "parse_limit",
    "no_group_field_message",
    "parse_range_bound",
    "parse_span",
    "parse_splunk_tz",
    "quoted_equals_args",
    "realtime_note",
    "check_group_fields_present",
    "refused_options_message",
    "shown",
    "shown_field",
    "single_quoted_equals_args",
    "span_text",
    "split_field_token",
    "too_many_buckets_message",
    "edge_time_text",
    "too_many_rows_message",
    "unquoted",
]

# A grid this large is nearly always a mistaken span rather than an intended
# search.
DEFAULT_MAX_BUCKETS = 100000

# Bounding the grid alone is not enough: output is buckets multiplied by series,
# and the series count comes from the data, so a high-cardinality group-by can
# amplify a few hundred input rows into millions. Everything is held in memory
# on the search head at once, so cap the product as well.
#
# Both limits are exposed as options that can be *lowered* but not raised - see
# parse_limit, which the command calls from prepare(). A ceiling the caller can
# switch off is not a ceiling.
DEFAULT_MAX_ROWS = 1000000

# Hidden fields that show a row is still an event: Splunk puts them on events,
# and stats, timechart, tstats and a table of named fields leave them off (table *
# keeps them). Several, because a later reporting command makes splunkd leave out
# _cd, _bkt and _si, and `fields - _raw` leaves the rest (all observed on the dev
# Splunk).
_EVENT_MARKS = ("_raw", "_cd", "_indextime", "_bkt", "_serial", "_si", "_sourcetype")

# What Splunk itself says about an event, with the tag:: fields of
# _is_event_field. A fill value there would be a source or an index that does not
# exist. The date_ names are listed, not matched by prefix, as date_of_birth is
# somebody's own field.
_EVENT_FIELDS = frozenset((
    "host", "index", "source", "sourcetype", "splunk_server", "splunk_server_group",
    "linecount", "punct", "eventtype", "tag", "timestartpos", "timeendpos",
    "date_hour", "date_mday", "date_minute", "date_month", "date_second",
    "date_wday", "date_year", "date_zone",
))

# What the SDK's Fieldname validator accepted, except that it ends with "$",
# which lets a trailing newline through; \Z does not.
_FIELD_NAME = re.compile(r"[_.a-zA-Z-][_.a-zA-Z0-9-]*\Z")

# More characters than any accepted whole number needs (the largest ceiling is
# seven digits). Checked before int(): Python 3.11+ refuses more than 4300
# digits with a ValueError, 3.9 would spend time converting them.
_MAX_LIMIT_CHARS = 20

# How much of a refused value a message repeats, in UTF-8 bytes: see _size.
_SHOWN_BYTES = 40

_FIELD_CHARS = "letters, digits, _, . and -, not starting with a digit"

# The number may be left out, as bin and timechart allow (h is 1h); a letter must
# then come next, so a blank span is still no span. For text already stripped: a
# second \s* at the end made a long run of spaces take quadratic time.
_SPAN_PATTERN = re.compile(r"^(\d+(?:\.\d+)?|(?=[a-zA-Z]))\s*([a-zA-Z]*)$")

# The fixed-width units; calendar ones are below. Splunk reads a bare "m" as
# minutes and "mon" as months, so the two must not be conflated.
_UNIT_SECONDS = {
    "": 1,
    # bin and timechart read us, and the off-grid warning writes a span that is
    # not whole milliseconds in it, so the span it names can be given back here.
    "us": 0.000001,
    "ms": 0.001,
    "cs": 0.01,
    "ds": 0.1,
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
}

# What may follow the @ of a span. Case matters, as it does to bin there, and bin
# silently ignores any other text: 1w@mon or 1w@w1+6h gave weeks that begin on
# another day (dev Splunk). So a week takes a weekday only (w and week are
# Sunday, as w0 and w7 are). Any other span may also name any unit of a second or
# more; apart from w and week, such a unit moved none of its buckets in bin.
_WEEKDAY_SNAPS = frozenset(["w", "week"] + ["w%d" % day for day in range(8)])

# Dimensionless slack for a bucket count, as opposed to the tolerance used when
# comparing timestamps. Keeps an exact multiple such as 300/100 from flooring to
# 2 because the division landed on 2.9999999996.
_QUOTIENT_EPSILON = 1e-9

# Splunk bins d and w spans (and multiples) on the local midnight of the user's
# timezone; spans typed in h or less stay on fixed epoch boundaries, 24h and more
# included (observed on the dev Splunk: 1h to 12h kept exactly their span across a
# clock change, and 24h, 48h and 168h began on multiples of it from the epoch).
# So only spans of a day or more can meet a day that is not 24 hours long.
_DAY_SECONDS = 86400

# The largest daylight-saving shift in the tz database is two hours
# (Antarctica/Troll); it is one hour almost everywhere. Well under half a day, so
# rounding a gap to a whole number of spans is never ambiguous.
_MAX_CLOCK_SHIFT = 7200

# A month and a year have no constant length, so these spans are counted in
# calendar months and never turned into seconds.
_CALENDAR_UNITS = {
    "mon": "mon", "month": "mon", "months": "mon",
    "q": "q", "qtr": "q", "qtrs": "q", "quarter": "q", "quarters": "q",
    "y": "y", "yr": "y", "yrs": "y", "year": "y", "years": "y",
}

# The multiples bin makes, and the months in one unit. On the dev Splunk
# (10.6.1) bin gave no rows for any other: 5mon, 7mon to 11mon, 13mon, 24mon,
# 3q, 5q, 71y, 100y, 1.0mon.
_CALENDAR_MULTIPLES = {
    "mon": (1, (1, 2, 3, 4, 6, 12)),
    "q": (3, (1, 2, 4)),
    "y": (12, range(1, 71)),
}

_SNAPS = _WEEKDAY_SNAPS.union(
    _CALENDAR_UNITS, (unit for unit, seconds in _UNIT_SECONDS.items() if unit and seconds >= 1))

# ``text`` is the span as bin reads it, for messages; ``years`` says buckets
# begin in January (1y), not in the earliest row's month (12mon).
CalendarSpan = collections.namedtuple("CalendarSpan", ["text", "months", "years"])


class ClockSpan(float):
    """A span's seconds, typed in hours or a smaller unit, or in no unit.

    bin steps these from the epoch in every timezone, even at 24h and more,
    where 1d and 1w follow local midnight. A float, so it counts and compares as
    one; a plain float (an inferred span) names no unit.
    """

    __slots__ = ()


class WeekdaySpan(float):
    """A span's seconds, typed in days or weeks with a snap to a weekday (1w@w1).

    The snap places no row, as the grid is counted from the real ones. Only
    span_text reads it, to write the span back for bin.
    """

    __slots__ = ("snap",)

    def __new__(cls, seconds, snap):
        span = super().__new__(cls, seconds)
        span.snap = snap
        return span


FillResult = collections.namedtuple(
    "FillResult",
    ["records", "span", "bucket_count", "series_count", "filled_count", "skipped_count",
     "off_grid_count", "off_grid_pair", "undated_count"],
    # No off-grid gaps: the rows were already on the span's grid, as before.
    # For a CalendarSpan the count is of real times that begin no bucket, and
    # the pair holds only the first of them. undated_count is the part of
    # skipped_count with no single _time value at all (see _is_undated).
    defaults=(0, None, 0),
)


def _is_event(record):
    """Whether a row is still an event, not a result made from events.

    By value, not key: a chunk's rows share their columns, so a stats row beside
    an event has a _raw too, with None in it.
    """
    return any(record.get(name) is not None for name in _EVENT_MARKS)


def _is_event_field(name):
    """Whether Splunk itself sets ``name`` on an event (tag::host is a tag too)."""
    return name in _EVENT_FIELDS or name.startswith("tag::")


def field_names(records):
    """Every field name used by any record, in first-seen order.

    splunklib fixes a chunk's output columns from the first record written, so
    the command wrapper must register every name up front. Synthesised rows omit
    internal fields such as ``_raw``; when one sorts first, real rows would
    otherwise lose them. First-seen order (not a set) keeps the columns
    deterministic.
    """
    seen = set()
    names = []
    for record in records:
        for name in record:
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


class FillContinuousError(ValueError):
    """A user-facing configuration or input error, safe to show in SPL.

    Keep the text under 256 bytes: splunkd cuts a search command's error there
    (observed on the dev Splunk, a message ended mid-word at 256, and one with
    Arabic digits, two bytes each, after 215 characters), so
    whatever follows, usually the advice, never reaches the person. The unit
    suite holds every refusal to that, with the longest value it echoes.
    """


def _size(text):
    """The length of ``text`` as splunkd counts it for the cut: UTF-8 bytes."""
    return len(text.encode("utf-8", "replace"))


def shown(text):
    """``text`` as it may appear in a message: control characters replaced, cut.

    The value is whatever the person (or a dashboard token) typed, so it can be
    thousands of characters long or hold newlines. A message repeats enough of
    it to recognise (``-24h@h``) and no more. The cut is counted in bytes, as
    splunkd's is, and never leaves part of a character.
    """
    text = "".join(c if c.isprintable() else "?" for c in str(text))
    if _size(text) > _SHOWN_BYTES:
        kept = text.encode("utf-8", "replace")[:_SHOWN_BYTES]
        text = kept.decode("utf-8", "ignore") + "..."
    return text


def shown_field(name):
    """A field name as it must be typed to be taken whole: quoted when it needs it.

    ``Region, Zone`` printed bare reads as two names and ``a=b`` as an option,
    and quoted is the only way the person can give either back, so a refusal
    that names one shows it quoted.
    """
    text = shown(name)
    if any(c in ",=" or c.isspace() for c in str(name)):
        return '"%s"' % text.replace('"', '\\"')
    return text


def _scan(raw):
    """``raw`` as (character, was_quoted) pairs with the quotes themselves removed.

    A comma or space inside double quotes belongs to the name; ``\\"`` and
    ``\\\\`` inside them are an escaped quote and backslash. An unterminated
    quote runs to the end, and a trailing backslash is kept: the scan never
    raises, whatever the text.
    """
    out = []
    quoted = False
    i = 0
    text = str(raw)
    while i < len(text):
        c = text[i]
        if c == '"':
            quoted = not quoted
        elif quoted and c == "\\" and i + 1 < len(text) and text[i + 1] in '"\\':
            out.append((text[i + 1], True))
            i += 1
        else:
            out.append((c, quoted))
        i += 1
    return out


def unquoted(raw):
    """What splunkd puts in ``args`` for the argument typed as ``raw``."""
    return "".join(c for c, _ in _scan(raw))


def split_field_token(raw):
    """The field names in one argument as typed, splitting only at commas outside quotes.

    ``host,sourcetype`` is two names, ``"Region, Zone"`` one, and
    ``"Cost Center",host`` two (the comma after the closing quote separates, so
    the README's "commas or spaces" lists keep working). Unquoted names are
    stripped of whitespace as before; a quoted one is kept as typed. Empty names
    are dropped.
    """
    names = []
    current = []

    def flush():
        # Trimmed by index: pop(0) per leading space was quadratic on a long
        # run of non-breaking spaces, which splunkd does not split at.
        start, end = 0, len(current)
        while start < end and current[start][0].isspace() and not current[start][1]:
            start += 1
        while end > start and current[end - 1][0].isspace() and not current[end - 1][1]:
            end -= 1
        if start < end:
            names.append("".join(c for c, _ in current[start:end]))
        del current[:]

    for char, quoted in _scan(raw):
        if char == "," and not quoted:
            flush()
        else:
            current.append((char, quoted))
    flush()
    return names


def _aligned(args, raw_args):
    """``args`` and ``raw_args`` as lists that match word for word, or None."""
    if not isinstance(args, (list, tuple)) or not isinstance(raw_args, (list, tuple)):
        return None
    args, raw_args = list(args), list(raw_args)
    if len(raw_args) == len(args) + 1:
        raw_args = raw_args[1:]
    if len(raw_args) != len(args):
        return None
    if not all(isinstance(x, str) for x in args + raw_args):
        return None
    if any(unquoted(raw) != arg for raw, arg in zip(raw_args, args)):
        return None
    return args, raw_args


def quoted_equals_args(args, raw_args):
    """The arguments whose first ``=`` was typed inside double quotes.

    ``"a=b"`` is a field name and ``a="b"`` an option, but both reach the SDK
    as ``a=b``. Texts, not positions, are returned, as the SDK's parser is
    handed one text at a time: a text also typed with that ``=`` unquoted is
    left out. So is a text typed before the ``by`` keyword, where options stand:
    ``"maxbucket=10" by host`` is a misspelt option. Empty when ``raw_args``
    does not line up with ``args``.
    """
    aligned = _aligned(args, raw_args)
    if aligned is None:
        return frozenset()
    quoted, plain = set(), set()
    keyword = next((i for i, arg in enumerate(aligned[0]) if arg.strip().lower() == "by"), -1)
    for position, (arg, raw) in enumerate(zip(*aligned)):
        # A word with no = lands in plain too, which takes nothing out of quoted.
        first_quoted = next((was_quoted for c, was_quoted in _scan(raw) if c == "="), False)
        (quoted if first_quoted and position > keyword else plain).add(arg)
    return frozenset(quoted - plain)


def single_quoted_equals_args(args):
    """The arguments that are, or are part of, a single-quoted name holding ``=``.

    Splunk keeps single quotes on and splits at the spaces and commas inside
    them, so ``'a=b'`` arrives whole and ``'Cost a=b'`` as ``'Cost`` and
    ``a=b'``. Of a quote never closed, only the text that carries it counts, as
    in ``_quoted_runs``. Texts are returned, for the reason quoted_equals_args
    gives, and a text also typed before the ``by`` keyword is left out, as
    there: options stand there. In ``'a'=b`` the ``=`` is outside the quotes:
    an option.
    """
    if not isinstance(args, (list, tuple)) or not all(isinstance(x, str) for x in args):
        return frozenset()
    keyword = next((i for i, arg in enumerate(args) if arg.strip().lower() == "by"), -1)
    names = args[keyword + 1:]
    pieces = {arg for arg in names if arg.startswith("'")}
    for run in _quoted_runs(names):
        pieces.update(run)
    return frozenset(
        arg for arg in pieces.difference(args[:keyword + 1])
        if "=" in arg and not (arg.startswith("'") and arg[1:].partition("=")[0].endswith("'")))


def bare_field_tokens(args, raw_args, fieldnames, equals_fields=frozenset()):
    """The text of each bare word in ``fieldnames`` as typed, or None to fall back.

    splunkd hands the command its arguments twice: ``args`` with the double
    quotes removed (what the SDK parses, so the quoting is lost) and
    ``raw_args`` as typed. Only the second says which commas were inside a quoted
    name. It is used only when it lines up with ``args`` word for word
    (allowing one extra leading element, in case the command name is ever
    included) and the words that are not options are the SDK's ``fieldnames``;
    any doubt returns None and the caller splits at every comma, as before. A
    word that holds ``=`` is an option unless the caller names it in
    ``equals_fields``.
    """
    try:
        aligned = _aligned(args, raw_args)
        if aligned is None or fieldnames is None:
            return None
        bare = [raw for arg, raw in zip(*aligned)
                if "=" not in arg or arg in equals_fields]
        if [unquoted(raw) for raw in bare] != list(fieldnames):
            return None
        return bare
    except Exception:
        return None


# The most of an error splunkd shows (see FillContinuousError): a refusal of
# options is built to fit, so the list of options, which comes last, is seen.
_MESSAGE_BYTES = 255

# What splunklib's own options take. They are the only ones refused while the
# arguments are read (the command's own options are checked in prepare()), so
# these are the only names an "Illegal value" can carry. record= takes less than
# splunklib would: the command refuses a true value.
_SDK_OPTION_FORMS = {
    "record": "false, or leave it out: recording is not supported",
    "show_configuration": "true or false",
    "logging_level": "DEBUG, INFO, WARNING, ERROR, CRITICAL or NOTSET",
    "logging_configuration": "a file name in the app's local or default folder",
}


def refused_options_message(refused, valid, also=()):
    """The one error for options the command does not take or will not accept.

    ``refused`` is a list of ``(kind, name, value)``: kind ``"unknown"`` for a
    name the command has no option for, ``"single"`` for such a name that is
    part of a single-quoted name holding ``=``, ``"illegal"`` for a name it has
    with a value that is not accepted. ``valid`` is the option names to offer, in the
    order they are documented; ``also`` are names it takes but does not list
    (such as splunklib's own ``logging_level``), which may still be
    suggested. splunklib's own text is only "Unrecognized
    option: name=value", which neither says what the command does take nor
    notices a slip of one letter.

    When every unknown name is of the ``"single"`` kind, the advice on quoting
    takes the place of the list of options (``_single_quoted_message``);
    beside another unknown name they are reported with it, under the list.

    Unknown names are reported before illegal values, as the command's other
    refusals report only the first wrong option: both in one message would not
    fit in what splunkd shows. As many refusals are named as fit in
    ``_MESSAGE_BYTES`` with the advice, and the rest are counted.

    The name and value are whatever was typed, so they are cleaned and cut by
    ``shown`` like every other echoed value. The caller must pass the result to
    ``write_error`` as a format *argument*: splunklib renders messages with
    str.format, so a brace in it would raise if it were the template.
    """
    unknown = [item for item in refused if item[0] in ("unknown", "single")]
    if unknown and all(item[0] == "single" for item in unknown):
        return _single_quoted_message(unknown, valid, also)
    if unknown:
        lowered = {name.lower(): name for name in list(valid) + list(also)}
        parts = []
        for _, name, value in unknown:
            part = shown("%s=%s" % (name, value))
            # Case-folded: option names are lower case, so Span= is a slip of
            # the shift key, and the suggestion should say so.
            close = difflib.get_close_matches(str(name).lower(), list(lowered), n=1)
            if close:
                part += " (did you mean %s?)" % lowered[close[0]]
            parts.append(part)
        head = "Unrecognized option%s: " % ("s" if len(parts) > 1 else "")
        # The whole list, not only the nearest name: when nothing is close, or
        # the slip is not a spelling one, the list is what the person needs.
        tail = ". fillcontinuous takes these options: %s." % ", ".join(valid)
    else:
        parts = []
        for _, name, value in refused:
            part = shown("%s=%s" % (name, value))
            form = _SDK_OPTION_FORMS.get(str(name))
            if form:
                part += " (use %s)" % form
            parts.append(part)
        head = "Illegal value%s: " % ("s" if len(parts) > 1 else "")
        tail = "."
    return head + _fitted(parts, _MESSAGE_BYTES - _size(head) - _size(tail)) + tail


def _single_quoted_message(refused, valid, also):
    """The error when every unknown option is part of a single-quoted name.

    What the person lacks is the quoting, not the list of options. A text that
    opens the quote still gets the closest option's name when one is close, as it
    may be a misspelt option after all. When the part before its first ``=`` is an
    option's name, double quotes would be read as that option too, so the
    advice is to rename the field. The first text decides the advice.
    """
    names = list(valid) + list(also)
    parts = []
    for _, name, value in refused:
        part = shown("%s=%s" % (name, value))
        close = name.startswith("'") and difflib.get_close_matches(name[1:].lower(), names, n=1)
        if close:
            part += " (did you mean %s?)" % close[0]
        parts.append(part)
    head = "Unrecognized option%s: " % ("s" if len(parts) > 1 else "")
    option = refused[0][1][1:]
    if refused[0][1].startswith("'") and option in names + ["record"]:
        advice = (" To group by a field of that name, rename it before this command: "
                  "in double quotes too it is read as the %s= option." % option)
    else:
        base = _size(head + parts[0] + _more(len(parts) - 1) + ".")
        advice = _quote_advice(["%s=%s" % refused[0][1:]], (),
                               lambda form: base + _size(form) <= _MESSAGE_BYTES)
    tail = "." + advice
    return head + _fitted(parts, _MESSAGE_BYTES - _size(head) - _size(tail)) + tail


def is_bare_file_name(value):
    """Whether ``value`` names a file without saying where it is.

    For splunklib's ``logging_configuration=``: a bare name is looked up only in
    the app's own local/ and default/ folders, but splunklib also takes an
    absolute path or one with ``..``, which reaches any file on the host.
    """
    text = str(value)
    return (
        text not in ("", ".", "..")
        and "/" not in text
        and "\\" not in text
        and ":" not in text
        and all(c.isprintable() for c in text)
    )


def _fitted(parts, room):
    """``parts`` joined, as many as fit in ``room`` bytes with a count of the rest.

    The first is always named: one cut value and its suggestion fit by design,
    which the unit suite holds with the longest name and value.
    """
    named = parts[:1]
    for part in parts[1:]:
        left = len(parts) - len(named) - 1
        if _size(", ".join(named + [part]) + _more(left)) > room:
            break
        named.append(part)
    return ", ".join(named) + _more(len(parts) - len(named))


def _more(count):
    return " and %d more" % count if count > 0 else ""


def _empty(name, give):
    return FillContinuousError(
        "fillcontinuous %s= is empty. %s, or leave %s= out." % (name, give, name)
    )


def parse_limit(name, text, ceiling):
    """Return the ``maxbuckets=`` or ``maxrows=`` value as a whole number.

    ``None`` means not given: the ceiling. The value can lower the limit but
    never raise it, so ``1..ceiling`` is the whole range: a ceiling the search
    can switch off protects nothing on a shared search head. Forms the SDK's
    Integer validator took are still taken (``+10``, ``1_0``, spaces), so a
    dashboard that works today keeps working.
    """
    if text is None:
        return ceiling
    refusal = FillContinuousError(
        "fillcontinuous %s=%s is not accepted. %s= must be a whole number from "
        "1 to %d, for example %s=5000; it can lower the limit, not raise it."
        % (name, shown(text), name, ceiling, name)
    )
    if isinstance(text, str):
        text = text.strip()
        if not text:
            raise _empty(
                name, "Give a whole number from 1 to %d" % ceiling
            )
        if len(text) > _MAX_LIMIT_CHARS:
            raise refusal
        try:
            value = int(text)
        except ValueError:
            raise refusal
    elif isinstance(text, int) and not isinstance(text, bool):
        value = text
    else:
        raise refusal
    if not 1 <= value <= ceiling:
        raise refusal
    return value


# The keyword each option takes for "the search's own time", and the info.csv
# field it is read from. The names in messages are the file's (_search_et), not
# the SDK's (search_et), so a person can look them up.
SEARCH_BOUND_KEYWORDS = {"start": "earliest", "end": "latest"}
_SEARCH_BOUND_FIELDS = {"start": "_search_et", "end": "_search_lt"}

# A real epoch is under 20 characters. Longer text is refused before float()
# sees it, so a huge value is never parsed.
_MAX_BOUND_CHARS = 64

# What splunkd reports as the latest time of a tstats, mstats or mcatalog search
# whose where clause has earliest= and no latest= (seen on 10.6.1), also when the
# time picker has a latest time. The largest 32-bit number, not a date to fill
# to. A search really set to that second reads the same and cannot be told apart.
_NO_LATEST_TIME = 2147483647


def is_search_bound(name, text):
    """True when ``text`` is the keyword that ``name=`` resolves from the search."""
    return (
        isinstance(text, str)
        and text.strip().lower() == SEARCH_BOUND_KEYWORDS.get(name)
    )


def all_time_note(name):
    """The message for a bound that fell back to the data's own range.

    It names no cause: All time and a where clause with only one of the two times
    end here alike. The advice is last, where splunkd's cut would take it from.
    """
    if name == "start":
        return (
            "fillcontinuous start=earliest: the search has no earliest time, so "
            "filling starts at the first bucket with data. To fill further back, "
            "give the search an earliest time (for tstats or mstats, earliest= in "
            "the where clause)."
        )
    return (
        "fillcontinuous end=latest: the search has no latest time, so filling "
        "ends at the last bucket with data. To fill further on, give the search "
        "a latest time (for tstats or mstats, latest= in the where clause)."
    )


def is_realtime_sid(sid):
    """True when the search's id is a real-time search's.

    splunkd starts such an id with ``rt_`` and refuses a real-time job given any
    other (10.6.1). The info file that would also tell is not complete during
    getinfo, where the command asks. An ordinary search gets such an id
    only when whoever created it chose it.
    """
    return isinstance(sid, str) and sid.startswith("rt_")


def realtime_note(name):
    """all_time_note's twin for a real-time search, which has a window but gives none."""
    if name == "start":
        return (
            "fillcontinuous start=earliest: a real-time search gives the command no "
            "earliest time, so filling starts at the first bucket with data."
        )
    return (
        "fillcontinuous end=latest: a real-time search gives the command no "
        "latest time, so filling ends at the last bucket with data."
    )


def one_bucket_note(all_time=False):
    """The message for a span left out over rows that all share one time."""
    return (
        "fillcontinuous added no rows: all rows with a numeric _time are in one "
        "time bucket, so no span could be worked out. To add buckets before or "
        "after it, give span= with start= or end=%s."
        % (" in epoch seconds" if all_time else "")
    )


def no_time_message(skipped, undated, nothing_filled):
    """The warning for the rows passed through for having no numeric _time.

    ``undated`` of the ``skipped`` rows have no single ``_time`` value; the rest
    hold text, or a number that is not finite. ``nothing_filled`` says that no
    row had a usable time, so the whole search came back as it went in. The two
    causes need different fixes. Totals are spoken of only when some rows were
    usable or both causes are present. strptime gives no value at all when its
    format does not match, so whoever follows the advice for text with a wrong
    format meets the advice for a missing _time next: it names the format too.
    """
    head = (
        "fillcontinuous added no rows: it passed through %d row(s) with no numeric _time"
        % skipped if nothing_filled else
        "fillcontinuous passed through %d row(s) with no numeric _time" % skipped
    )
    if not undated:
        if nothing_filled:
            return (
                "%s. It is text or not a finite number there: format _time only after this "
                "command, or turn text back into a time with strptime first." % head
            )
        # A totals row labelled in _time (addcoltotals labelfield=_time) is text too.
        return (
            "%s. It is text or not a finite number there: format _time and add totals only "
            "after this command, or turn text back into a time with strptime first." % head
        )
    if undated < skipped:
        return (
            "%s: %d without one value, %d not a number. Keep _time in every stats by "
            "list, format it and add totals only after this command, or use strptime on "
            "text." % (head, undated, skipped - undated)
        )
    if nothing_filled:
        return (
            "%s. Each row needs one _time: keep _time in the stats by list (stats count "
            "by _time, host), rename or remove it only after this command, and check any "
            "strptime format." % head
        )
    return (
        "%s. Each row needs one _time value to be filled around: keep _time in every "
        "stats by list, add totals or change _time only after this command, and check any "
        "strptime format." % head
    )


def search_bound(name, value):
    """The search's earliest or latest as float epoch seconds, or None.

    ``value`` is the text of the search's info.csv column (``_search_et`` /
    ``_search_lt``), or None when the column is left out. None means the
    search gives no such bound: All time leaves ``_search_et`` out (or writes 0)
    and ``_search_lt`` out (or writes +Infinity), a real-time search leaves out
    both, and a where clause with ``earliest=`` and no ``latest=`` writes
    ``_NO_LATEST_TIME`` as ``_search_lt``. Anything that is not a finite epoch is refused with the
    field's name, because a person cannot fix the file but can give epoch
    seconds instead. The value reaches the message only through ``shown``.
    """
    field = _SEARCH_BOUND_FIELDS[name]

    def refuse(echo):
        return FillContinuousError(
            "fillcontinuous %s=%s cannot use the search's %s time, %s%s: it is "
            "not epoch seconds. Give epoch seconds instead, for example "
            "%s=1767225600."
            % (name, SEARCH_BOUND_KEYWORDS[name], SEARCH_BOUND_KEYWORDS[name],
               field, echo, name)
        )

    if value is None or value == "":
        return None
    # bool is an int: True would read as 1 second after the epoch.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise refuse("")
    if isinstance(value, str):
        text = value.strip()
        try:
            # A lone surrogate would fail later, when the text is written out.
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise refuse("")
        if len(text) > _MAX_BOUND_CHARS:
            raise refuse("=" + shown(text))
        try:
            number = float(text)
        except ValueError:
            raise refuse("=" + shown(text))
    else:
        number = float(value)
    if math.isnan(number):
        raise refuse("=" + shown(value))
    if name == "start":
        if number <= 0:
            return None           # All time: earliest 0, or -inf
        if math.isinf(number):
            raise refuse("=" + shown(value))
        return number
    if number in (math.inf, _NO_LATEST_TIME):
        return None               # no latest time: All time, or a where clause
    if number == -math.inf:
        raise refuse("=" + shown(value))
    return number


def parse_range_bound(name, text):
    """Return ``start=`` or ``end=`` as a finite float, or None when not given.

    Epoch seconds only: this function has no search to resolve ``-24h@h``
    against, so it points to the keyword that does (the command resolves
    ``start=earliest`` and ``end=latest`` itself, from the search's info file)
    and to a subsearch for any other relative time. Anything ``float()`` took
    is still taken, so no search that works today stops.
    """
    if text is None:
        return None
    if isinstance(text, str):
        text = text.strip()
        if not text:
            raise _empty(
                name, "Give epoch seconds, for example %s=1767225600" % name
            )
        try:
            value = float(text)
        except ValueError:
            raise FillContinuousError(
                "fillcontinuous %s=%s is not epoch seconds. Use %s=1767225600, "
                "%s=%s for the search's own time, or a subsearch: [| makeresults "
                '| eval %s=relative_time(now(), "-24h@h") | return %s]'
                % (name, shown(text), name, name, SEARCH_BOUND_KEYWORDS[name],
                   name, name)
            )
    else:
        value = text
    return check_range_bound(name, value)


def check_range_order(range_start, range_end, search_bounds=()):
    """Refuse an ``end`` that is not later than ``start``.

    ``end`` is exclusive, so an equal pair covers no time, and an inverted pair
    used to be accepted and add rows nobody asked for. ``search_bounds`` names
    the bounds read from the search (``start=earliest``, ``end=latest``): the
    message then names the keyword the person typed, not a number they never
    saw, and does not suggest swapping, since ``start=latest`` is refused.
    """
    if range_start is None or range_end is None or range_end > range_start:
        return
    # 32 characters: longer than any time a search can have, and short enough
    # that every message below fits what splunkd shows.
    start_text = _cut(_format_number(range_start), 32)
    end_text = _cut(_format_number(range_end), 32)
    if "start" in search_bounds and "end" in search_bounds:
        raise FillContinuousError(
            "fillcontinuous start=earliest end=latest: the search's latest time "
            "(%s) is not later than its earliest (%s), so the range covers no "
            "time. Pick a time range that ends after it starts."
            % (end_text, start_text)
        )
    if "start" in search_bounds:
        raise FillContinuousError(
            "fillcontinuous end=%s is not later than start=earliest, the search's "
            "earliest time (%s), so the range covers no time. Give a later end=, "
            "or pick a time range that starts earlier." % (end_text, start_text)
        )
    if "end" in search_bounds:
        raise FillContinuousError(
            "fillcontinuous end=latest, the search's latest time (%s), is not "
            "later than start=%s, so the range covers no time. Give an earlier "
            "start=, or pick a time range that ends later." % (end_text, start_text)
        )
    raise FillContinuousError(
        "fillcontinuous end=%s is not later than start=%s, so the range covers "
        "no time (end= is exclusive); swap them if they were given the wrong "
        "way round."
        % (end_text, start_text)
    )


# splunkd's chunked CSV, both ways. It strips the spaces and tabs at either end
# of a cell that is not quoted, and reads an unquoted empty cell as no value,
# while "" is an empty string (observed on the dev Splunk). Python's csv module
# cannot say either thing: it writes " x " and "" without quotes, and reads ""
# and nothing alike. Quoting every cell is no answer, as splunkd then takes each
# absent field for an empty string.

# "" with nothing else in its cell, or what looks like it inside a quoted value.
# The literal comes first so that the search for it is fast.
_EMPTY_QUOTES = re.compile(r'""(?<![^,\n]"")(?![^,\r\n])')

# What must be quoted: what CSV needs, edge whitespace, and the empty string.
_NEEDS_QUOTES = re.compile(r'[",\r\n]|\A\s|\s\Z|\A\Z')


def mark_empty_values(text):
    """``text`` with "x" in each cell that was "", or None when there is none.

    Read beside the original by restore_empty_values: only cells the original
    reads as empty are looked at, so no value can be mistaken for the mark.
    """
    parts = []
    copied = counted = quotes = 0
    for found in _EMPTY_QUOTES.finditer(text):
        quotes += text.count('"', counted, found.start())
        counted = found.start()
        # An odd number of quotes so far: inside a quoted value, which has its
        # own quotes doubled, so it is not a cell.
        if quotes % 2:
            continue
        parts.extend((text[copied:counted], '"x"'))
        copied = found.end()
    if not parts:
        return None
    parts.append(text[copied:])
    return "".join(parts)


def restore_empty_values(record, marked):
    """Tell an empty string from no value in ``record``, in place, and return it.

    ``marked`` is the same row read from mark_empty_values' text, or None when
    that found no "" cell. An empty cell becomes "" when it was sent as "" and
    None (the field is absent) when nothing was sent. The fields stay, so a
    column the rows have is still seen as one.
    """
    for name, value in record.items():
        if value == "":
            record[name] = "" if marked is not None and marked[name] != "" else None
    return record


# Stands in for NUL while the text is read: Python's csv module refuses a NUL
# before 3.11. A lone surrogate cannot be in the text already: the SDK decodes
# each chunk with errors="replace", which turns an encoded surrogate into U+FFFD.
# One character for one, so a cell gets no nearer the reader's size limit.
_NUL_STAND_IN = "\ud800"


def hide_nuls(text):
    """``text`` with a stand-in for each NUL: ``text`` itself when it has none."""
    return text.replace("\0", _NUL_STAND_IN)


def restore_nuls(record):
    """``record`` read from hide_nuls' text, with NUL back where it stood.

    In every name, value and member of a multivalue; None, an absent field,
    stays. Called after restore_empty_values, which looks names up in a record
    that still has the stand-in.
    """
    def restore(value):
        if value is None:
            return None
        if isinstance(value, list):
            return [restore(member) for member in value]
        return value.replace(_NUL_STAND_IN, "\0")

    return {restore(name): restore(value) for name, value in record.items()}


def csv_line(values):
    """One CSV row, without its line end: None is no value, "" is quoted."""
    cells = []
    for value in values:
        if value is None:
            cells.append("")
            continue
        text = str(value)
        if _NEEDS_QUOTES.search(text):
            text = '"%s"' % text.replace('"', '""')
        cells.append(text)
    return ",".join(cells)


def parse_field_name(name, text):
    """Return ``text`` if it can name a field the command writes, else raise."""
    if text is None:
        return None
    if not text.strip():
        raise _empty(name, "Give a field name, for example %s=was_filled" % name)
    if not _FIELD_NAME.match(text):
        raise FillContinuousError(
            "fillcontinuous %s=%s is not a field name it can create. Use %s, "
            "for example %s=was_filled." % (name, shown(text), _FIELD_CHARS, name)
        )
    return text


def no_group_field_message(option_like=None):
    """The error for a command with no group-by field.

    ``option_like`` is a quoted argument that was read as an option
    (``end=x``), when there is one: the person may have meant it as the field,
    and an example with other names would not tell them why it was not taken.
    """
    if option_like is None:
        return ("fillcontinuous needs at least one group-by field, for example: "
                "fillcontinuous span=1h by host, sourcetype")
    return (
        "fillcontinuous needs at least one group-by field: %s was read as the %s= "
        "option, quoted or not. To group by a field of that name, rename it before "
        "this command." % (shown_field(option_like), shown(option_like.partition("=")[0]))
    )


def parse_field_list(text, options=()):
    """Return the ``by=`` option as a list of field names (empty when not given).

    ``options`` is the names the command takes as options. A refused name that
    starts with one and ``=`` is read as that option when listed after the
    options, quoted or not, so it is told to rename the field instead.
    """
    if text is None:
        return []
    names = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        if not _FIELD_NAME.match(part):
            # Without an = the head is the whole name, never an option's: every
            # option's name is a name by= takes.
            head = part.partition("=")[0]
            if head in options:
                raise FillContinuousError(
                    "fillcontinuous by= cannot use the field name %s: it reads as the "
                    "%s= option, quoted or not. Rename the field before this command "
                    "and group by the new name." % (shown(part), shown(head))
                )
            raise FillContinuousError(
                "fillcontinuous by= cannot use the field name %s. by= takes "
                "letters, digits, _, . and -; list any other name after the "
                'options instead: fillcontinuous span=1h by "Cost Center"'
                % shown(part)
            )
        names.append(part)
    return names


def check_range_bound(name, value):
    """Return ``value`` if it is None or finite, else raise FillContinuousError.

    ``start`` and ``end`` arrive from splunklib's Float validator, which is a
    plain ``float()``: it accepts ``inf`` and ``nan`` and turns ``1e400`` into
    ``inf`` without complaint. Infinity overflows ``int()`` in the grid builder
    and nan fails every comparison, so the bound would be silently ignored.
    The parsed value is not echoed: the user typed ``1e400``, the float is inf.
    """
    if value is None or math.isfinite(value):
        return value
    raise FillContinuousError(
        "fillcontinuous %s= must be a finite number of epoch seconds, for "
        "example %s=1767225600. Infinity, nan and values too large to "
        "represent, such as 1e400, are not accepted." % (name, name)
    )


def check_marker(marker_field, group_fields):
    """Return ``marker_field`` if it can name a new field, else raise.

    The marker is written onto every row, so a name the command already uses
    would be overwritten with 0 and 1: a group-by field would merge the series,
    ``_time`` would break the ordering. ``__mv_`` is the SDK's prefix for the
    values of a multivalue field, so a marker there writes a second column of
    the same name. A field the results already carry is checked in ``fill``,
    which is the only place that sees the rows.
    """
    if not marker_field:
        return marker_field
    suggestion = "Name a field the results do not have, for example marker=was_filled."
    if marker_field in ("_time", "_span"):
        raise FillContinuousError(
            "fillcontinuous marker=%s names a field the command sets itself. "
            "The marker is a new field, 1 on added rows and 0 on real ones. %s"
            % (shown(marker_field), suggestion)
        )
    if marker_field.startswith("__mv_"):
        raise FillContinuousError(
            "fillcontinuous marker=%s uses the __mv_ prefix, which Splunk "
            "reserves for the values of multivalue fields. %s"
            % (shown(marker_field), suggestion)
        )
    if marker_field in group_fields:
        raise FillContinuousError(
            "fillcontinuous marker=%s names a group-by field, so it would "
            "replace its values with 0 or 1 and merge the series. %s"
            % (shown(marker_field), suggestion)
        )
    return marker_field


def parse_span(text):
    """Return ``text`` as a span in seconds, or a CalendarSpan for mon, q and y.

    The seconds of a span typed in a unit shorter than a day, or in none, are a
    ClockSpan.

    A snap (1w@w1) is checked and then places no row: the grid is counted from
    the real rows, which bin has already put where the snap says. Only a weekday
    snap on days or weeks is kept, in a WeekdaySpan.

    Raises FillContinuousError for unparseable input, for a multiple of a
    calendar unit that bin does not make and for a snap that is not one of
    _SNAPS (for weeks, of _WEEKDAY_SNAPS).
    """
    if text is None:
        raise FillContinuousError("A span is required but none was given.")

    width, at, snap = str(text).strip().partition("@")
    span, unit = _parse_width(width.rstrip(), text)
    # Checked after the width, whose own refusals say more than one about the @.
    if at:
        weeks = _UNIT_SECONDS.get(unit) == 7 * _DAY_SECONDS
        if snap not in (_WEEKDAY_SNAPS if weeks else _SNAPS):
            raise FillContinuousError(
                "Could not read span '%s'. After the @, %s, with no offset. Or give the "
                "span without the @ part." % (
                    shown(text),
                    "a span in weeks takes w or a day from w0 (Sunday) to w6 (Saturday)"
                    if weeks else "it takes one unit, such as d, w1 or mon"))
    if snap in _WEEKDAY_SNAPS and not isinstance(span, (CalendarSpan, ClockSpan)):
        return WeekdaySpan(span, snap)
    return span


def _parse_width(width, text):
    """(the span, its unit) for a span without its snap; ``text`` is all that was typed."""
    match = _SPAN_PATTERN.match(width)
    if match is None:
        raise FillContinuousError(
            "Could not read span '%s'. Use a number followed by a unit, "
            "for example 30s, 5m, 1h or 1d." % (shown(text),)
        )

    magnitude, unit = match.group(1) or "1", match.group(2).lower()

    if unit in _CALENDAR_UNITS:
        unit = _CALENDAR_UNITS[unit]
        months, multiples = _CALENDAR_MULTIPLES[unit]
        # Compared as text: bin takes ASCII digits only (01mon is 1mon), and
        # int() refuses thousands of digits on newer Pythons.
        digits = magnitude.lstrip("0")
        for count in multiples:
            if digits == str(count):
                return CalendarSpan("%d%s" % (count, unit), count * months, unit == "y"), unit
        raise FillContinuousError(
            "Span '%s' is not a calendar span Splunk's bin makes. Use 1, 2, 3, 4, 6 "
            "or 12 with mon, 1, 2 or 4 with q, or 1 to 70 with y, for example "
            "span=1mon." % (shown(text),)
        )

    if unit not in _UNIT_SECONDS:
        raise FillContinuousError(
            "Unknown span unit '%s' in '%s'. Supported units are us, ms, cs, ds, s, "
            "m (minutes), h, d, w, mon, q and y." % (shown(unit), shown(text))
        )

    # Divided, not multiplied, for us: 100 * 0.000001 is 9.999999999999999e-05,
    # while 100 / 1e6 is the 0.0001 that bin's 100us rows are apart.
    seconds = (float(magnitude) / 1e6 if unit == "us"
               else float(magnitude) * _UNIT_SECONDS[unit])
    if seconds <= 0:
        raise FillContinuousError("Span '%s' must be greater than zero." % (shown(text),))
    # float() turns a run of hundreds of digits into inf without complaint; an
    # infinite span puts every row in one bucket and drops start= and end=.
    if not math.isfinite(seconds):
        raise FillContinuousError(
            "Span '%s' is too large. Use a number followed by a unit, for "
            "example 30s, 5m, 1h or 1d." % (shown(text),)
        )
    return (seconds if _UNIT_SECONDS[unit] >= _DAY_SECONDS else ClockSpan(seconds)), unit


# A smallest gap of this or less is taken for chance, not the bin: busy
# whole-second events often hold two a second apart, which divides every other
# gap, and filling at it would bury the advice to bin them first.
_FINEST_GAP_SECONDS = 1
# A smallest gap needing more buckets than this for each distinct row time is a
# stray pair (a daily job that ran twice a minute apart), not the bin. Simulated
# hourly rows with one hour in fifty present stayed within it.
_FINEST_BUCKETS_PER_TIME = 100


def infer_span(times, utc_offset=None):
    """Guess the bucket width from the gaps between distinct timestamps.

    Returns the first width _inferred_spans offers: the smallest gap when every
    other one is a whole multiple of it (within its limits), else the most
    common one. None when there are fewer than two distinct timestamps.
    """
    spans = _inferred_spans(times, utc_offset)
    return spans[0] if spans else None


def _inferred_spans(times, utc_offset=None):
    """The widths to try for a span left out, the best first.

    Sparse rows are often two buckets apart more than one, so where every gap is
    a whole multiple of the smallest, that is the width, and the most common gap
    follows it for a fill that would pass maxbuckets or maxrows at the smaller
    one. Otherwise the most common gap alone. Empty when there are fewer than two
    distinct timestamps to compare, or all are less than a microsecond apart. A
    day or week across a clock change is not a whole number of 24 hours, so such
    a gap is first counted in days: in local wall-clock time with ``utc_offset``
    (a function from an epoch to the search user's UTC offset), else by the size
    of a clock shift.
    """
    ordered = sorted(set(times))
    # No bin is finer than a microsecond, so rows closer than one share a bucket.
    # Rounding alone would make two of 0.7 us. At today's dates a float steps by
    # 0.24 us, so real 1us rows can differ by 0.95 us: a step is allowed for that.
    if ordered and ordered[-1] - ordered[0] < 1e-6 - math.ulp(
            max(abs(ordered[0]), abs(ordered[-1]))):
        return []

    gaps = []
    for earlier, later in zip(ordered, ordered[1:]):
        delta = round(later - earlier, 6)
        # Two finite times far enough apart (-1.7e308 and 1.7e308) differ by
        # inf, and an infinite span made build_grid crash on inf / inf.
        if delta > 0 and math.isfinite(delta):
            gaps.append((earlier, later, delta))

    if not gaps:
        return []

    lengths = [delta for _, _, delta in gaps]
    # Two or more gaps of one length are the width the rows were binned at
    # (bin span=23h), not clock changes: those do not repeat back to back.
    if len(lengths) == 1 or len(set(lengths)) > 1:
        lengths = _day_lengths(gaps, utc_offset)

    # Most frequent difference wins. Ties break toward the smaller span so that
    # data with many long gaps is still filled at the finer resolution.
    counts = collections.Counter(lengths)
    common = max(counts.items(), key=lambda item: (item[1], -item[0]))[0]

    finest = min(lengths)
    if (_FINEST_GAP_SECONDS < finest < common
            # Gaps add up to one bucket fewer than the grid; the half
            # allows for float noise.
            and sum(lengths) / finest < _FINEST_BUCKETS_PER_TIME * len(ordered) - 0.5
            # In plain seconds too: 25 hours across a clock change count as a
            # day, but between rows binned at 50m they are 30 whole buckets.
            and all(abs(math.remainder(length, finest)) <= 1e-6
                    or abs(math.remainder(delta, finest)) <= 1e-6
                    for (_, _, delta), length in zip(gaps, lengths))):
        return [finest, common]
    return [common]


def _on_whole_days(seconds):
    """True when ``seconds`` is one or more whole 24-hour days."""
    return seconds > _DAY_SECONDS / 2 and abs(math.remainder(seconds, _DAY_SECONDS)) <= 1e-6


def _wall_gap(row_wall, earlier, later):
    """Seconds on the local clock from the real row ``earlier`` to ``later``.

    ``row_wall`` is what _row_clock gave for the rows.
    """
    return row_wall(later) - row_wall(earlier)


def _day_lengths(gaps, utc_offset):
    """The length of each gap, those a clock change made uneven counted in days.

    ``gaps`` are (earlier, later, seconds). A gap that is already whole 24-hour
    days stays as it is: rows binned in UTC, read in a zone with clock changes.
    """
    plain = [delta for _, _, delta in gaps]
    lengths = None
    if utc_offset is not None:
        offset = _checked(utc_offset)
        try:
            lengths = []
            row_wall = _row_clock(offset, [gaps[0][0]] + [later for _, later, _ in gaps])
            for earlier, later, delta in gaps:
                if delta >= _DAY_SECONDS - _MAX_CLOCK_SHIFT and not _on_whole_days(delta):
                    wall = _wall_gap(row_wall, earlier, later)
                    if _on_whole_days(wall):
                        delta = float(round(wall))
                lengths.append(delta)
        except _NoOffset:
            lengths = None

    if lengths is None:
        # No zone: the clocks go forward once and back once a year, so at most
        # one short and one long gap can be a clock change. More than that are
        # the data's own width (23h).
        lengths = list(plain)
        for sign in (1, -1):
            odd = [i for i, delta in enumerate(plain)
                   if delta >= _DAY_SECONDS - _MAX_CLOCK_SHIFT
                   and 1e-6 < sign * math.remainder(delta, _DAY_SECONDS) <= _MAX_CLOCK_SHIFT
                   # Clock shifts are 30 minutes, one hour or two.
                   and abs(math.remainder(delta, 1800)) <= 1e-6]
            if len(odd) == 1:
                # remainder, not round(x / day) * day: that makes an int too
                # large for a float near 1.79e308.
                lengths[odd[0]] -= math.remainder(plain[odd[0]], _DAY_SECONDS)

    # A gap that is no number of days but is a multiple of a corrected one (46
    # hours beside 23) shows the rows were binned at that width after all. Only
    # widths under two days are asked about: there are a handful, so unbinned
    # results spanning many clock changes are still handled in linear time.
    others = [old for old, new in zip(plain, lengths)
              if old == new and not _on_whole_days(old)]
    widths = {old for old, new in zip(plain, lengths)
              if old != new and old < 2 * _DAY_SECONDS}
    binned = {width for width in widths
              if any(abs(math.remainder(other, width)) <= 1e-6 for other in others)}
    return [old if old in binned else new for old, new in zip(plain, lengths)]


def _interior_buckets(earlier, later, span, tolerance):
    """Yield the synthetic buckets between two consecutive observed times.

    A generator, so the caller's bucket guard trips before a huge gap is built.
    """
    gap = later - earlier
    if span >= _DAY_SECONDS - tolerance:
        # A day or week bucket across a clock change is 23 or 25 hours (167 or
        # 169 for a week) long. Count the buckets by rounding, so a gap that is
        # one span plus or minus the shift holds none, and never place one
        # within the shift of a real row.
        count = int(round(gap / span))
        shift = gap - count * span
        if count >= 1 and tolerance < abs(shift) <= _MAX_CLOCK_SHIFT + tolerance:
            for i in range(1, count):
                # The results cannot show on which day of a multi-day gap the
                # clocks changed. Stepping from the nearer real row is right
                # more often than anchoring every bucket on one end.
                if 2 * i < count:
                    yield earlier + i * span
                else:
                    yield later - (count - i) * span
            return

    step = 1
    # Multiply from the anchor rather than accumulating, so a long run of
    # synthetic buckets cannot drift by repeated float addition.
    while earlier + step * span < later - tolerance:
        yield earlier + step * span
        step += 1


# The search's timezone as splunkd serialises it into the `_tz` field of the
# search's info.csv. Observed on Splunk 10.6.1 for tz=Europe/London,
# Australia/Sydney and America/New_York users and for a UTC user:
#
#   ### SERIALIZED TIMEZONE FORMAT 1.0;Y-75 NW 4C 4D 54;Y3600 YS 42 53 54;...;
#   @-37242000 5;@57722400 7;...;@2740006800 9;F;$
#
# After the header, ';' separates records: `Y<utc offset seconds> <two flag
# letters> <abbreviation as hex bytes>` is a local-time type (numbered from 0 in
# order), `@<epoch> <type>` says that type starts at that epoch (strictly
# increasing; they run to the 2050s), `F` and `$` end the list. A zone with no
# transitions (UTC) is `C0;Y0 NW 55 54 43;$`: one type, no `@` records.
_TZ_HEADER = "### SERIALIZED TIMEZONE FORMAT 1.0;"
# The real strings are about 2.5 KB. A cap keeps a damaged or hostile value from
# being parsed at all.
_TZ_MAX_CHARS = 64 * 1024
_TZ_MAX_TYPES = 256
_TZ_MAX_TRANSITIONS = 5000
_TZ_MAX_OFFSET = 26 * 3600
_TZ_INT = re.compile(r"-?[0-9]{1,15}\Z")
_TZ_FLAGS = re.compile(r"[A-Z]{2}\Z")
_TZ_HEX_BYTE = re.compile(r"[0-9A-Fa-f]{2}\Z")


def parse_splunk_tz(text, calendar=False):
    """Return a function from an epoch to the search's UTC offset, or None.

    ``text`` is the ``_tz`` value of the search's info.csv. The result gives the
    offset in seconds at an epoch, or None for an epoch the string does not
    cover (before its first or from its last transition: the string lists
    transitions into the 2050s but does not say what follows). The whole
    string is checked first and anything that is not exactly the observed form
    gives None, so the caller falls back to placing buckets without a zone.
    Never raises.

    ``calendar`` also reads the zones that no longer change: with no `F` the
    last listed offset holds from then on (Sao Paulo since 2019), and a `C` zone
    may list old transitions (Kolkata's is from 1945). A calendar span cannot be
    placed without a zone, so it asks for them. Day and week spans do not: they
    are right there without one, and a zone would change how rows binned in
    another timezone are filled.
    """
    try:
        return _parse_splunk_tz(text, calendar)
    except Exception:
        return None


def _tz_int(token):
    if _TZ_INT.match(token) is None:
        raise ValueError("not an integer")
    return int(token)


def _parse_splunk_tz(text, calendar):
    if not isinstance(text, str) or len(text) > _TZ_MAX_CHARS:
        return None
    if not text.startswith(_TZ_HEADER) or not text.endswith(";$"):
        return None
    records = text[len(_TZ_HEADER):-2].split(";")

    offsets = []
    times = []
    kinds = []
    seen_constant = False
    seen_final = False
    for record in records:
        if seen_final or not record:
            return None
        letter, rest = record[0], record[1:]
        if letter == "C":
            # The offset of a zone that no longer changes, ahead of its types.
            fixed = _tz_int(rest)
            if seen_constant or offsets:
                return None
            seen_constant = True
        elif letter == "Y":
            if times:
                return None
            fields = rest.split(" ")
            if len(fields) < 3 or len(fields) > 10 or _TZ_FLAGS.match(fields[1]) is None:
                return None
            if any(_TZ_HEX_BYTE.match(item) is None for item in fields[2:]):
                return None
            offset = _tz_int(fields[0])
            if abs(offset) > _TZ_MAX_OFFSET or len(offsets) >= _TZ_MAX_TYPES:
                return None
            offsets.append(offset)
        elif letter == "@":
            fields = rest.split(" ")
            if len(fields) != 2:
                return None
            moment, kind = _tz_int(fields[0]), _tz_int(fields[1])
            if not 0 <= kind < len(offsets):
                return None
            if times and moment <= times[-1]:
                return None
            if len(times) >= _TZ_MAX_TRANSITIONS:
                return None
            times.append(moment)
            kinds.append(kind)
        elif record == "F":
            seen_final = True
        else:
            return None

    if not offsets:
        return None
    if not times:
        # No transitions: one offset for ever (UTC and the zones that never move).
        if len(offsets) != 1:
            return None
        constant = offsets[0]
        return lambda moment: constant if _finite(moment) else None
    if seen_constant and (not calendar or fixed != offsets[kinds[-1]] or seen_final):
        return None
    # `F` says that the changes carry on past the last one listed.
    holds = calendar and not seen_final

    def utc_offset(moment):
        if not _finite(moment):
            return None
        position = bisect.bisect_right(times, moment) - 1
        # Before the first transition the string names no type, and after the
        # last it does not give the rule that carries on.
        if position < 0 or (position >= len(times) - 1 and not holds):
            return None
        return offsets[kinds[position]]

    return utc_offset


def _finite(moment):
    return isinstance(moment, (int, float)) and math.isfinite(moment)


def _whole_days(span):
    """Return ``span`` as a whole number of days (at least one), else None.

    Only such a span can have been binned on the user's local midnight (1d, 1w;
    one typed as 24h was not, see _day_zone). 36h and the like are left on the
    fixed-seconds rules.
    """
    if span < _DAY_SECONDS * (1 - 1e-9):
        return None
    days = span / _DAY_SECONDS
    if abs(days - round(days)) > 1e-9:
        return None
    return int(round(days))


def _local(utc_offset, moment):
    """Wall-clock seconds for an epoch: the epoch plus the zone's offset."""
    return moment + utc_offset(moment)


def _row_wall(utc_offset, moment):
    """The wall-clock day boundary a real row stands for, or its wall-clock time.

    Where the clocks go forward at midnight (Cairo, Santiago), that midnight
    does not exist and bin labels the day with the moment of the change, so its
    row reads 01:00. Taken at face value it would put every day stepped from it
    at 01:00 too, and make the day before it look 25 hours long. Such a row is
    read as midnight: the clock just before it had not yet passed midnight.
    """
    wall = _local(utc_offset, moment)
    # Not floor(wall / day) * day: that is an int, too large for float
    # arithmetic when a row's time is near 1.79e308.
    midnight = wall - wall % _DAY_SECONDS
    if moment + utc_offset(moment - 1) <= midnight:
        return midnight
    return wall


def _row_clock(offset, ordered):
    """Return the function giving the wall-clock time each real row stands for.

    That is _row_wall, which reads a row on a skipped midnight as midnight,
    unless the other rows show it is no midnight: rows kept at 01:00 every day
    (a report that runs at that hour) have one at 01:00 on the short day too.
    Read as midnight, it would put the days after it an hour early and the day
    before it 23 hours away. ``offset`` is a _checked one; rows it cannot
    answer for are no evidence either way.
    """
    shifted = set()
    hours = collections.Counter()
    for moment in ordered:
        try:
            wall = _local(offset, moment)
            if _row_wall(offset, moment) != wall:
                shifted.add(wall % _DAY_SECONDS)
            else:
                hours[wall % _DAY_SECONDS] += 1
        except _NoOffset:
            continue
    read = _local if any(hours[hour] > hours[0] for hour in shifted) else _row_wall
    return functools.partial(read, offset)


def _epoch_of_local(utc_offset, wall, near):
    """Return the epoch whose local wall-clock time is ``wall``.

    ``near`` is a real row in the same stretch of time, whose offset starts the
    search. Where the clocks fall back, a midnight that occurs twice gets its
    second occurrence, which is where bin labels that day (seen for the Azores);
    any other wall time gets its first. Where they spring forward over it (a
    zone that changes at midnight), no epoch has that wall time and the answer
    is the moment of the change, the first instant of the new offset, so the
    bucket is neither lost nor placed in the previous day.
    """
    guess = wall - utc_offset(near)
    # Offsets either side of the guess. A change moves the clock by at most two
    # hours, so four hours either side holds both sides of any one change.
    offsets = sorted({
        utc_offset(guess - 4 * 3600),
        utc_offset(guess),
        utc_offset(guess + 4 * 3600),
    })
    exact = [wall - offset for offset in offsets
             if abs((wall - offset) + utc_offset(wall - offset) - wall) <= 1e-6]
    if exact:
        if math.remainder(wall, _DAY_SECONDS) == 0:
            return max(exact)
        return min(exact)
    return max(wall - offset for offset in offsets)


class _NoOffset(Exception):
    """The timezone does not say what the offset is at some time asked about."""


def _checked(utc_offset):
    """``utc_offset`` as a function that always returns an int, or raises _NoOffset."""
    def offset(moment):
        # A lookup that fails on an absurd epoch (a date outside the range the
        # zone data covers) means "no answer", never a traceback for the user.
        try:
            value = utc_offset(moment)
        except Exception:
            raise _NoOffset()
        if value is None:
            raise _NoOffset()
        return value
    return offset


def _rows_in_fixed_days(row_wall, ordered, span, tolerance):
    """True when the real rows show they were not binned in this zone's days.

    Rows a whole number of spans apart in seconds, but not in local wall-clock
    time, straddle a clock change of this zone without following it: a summary
    index written by a search in another timezone, read by a user in this one,
    say. Stepping those in local days would put every filled bucket after the
    change an hour from the real rows, so the grid keeps to fixed seconds.
    Pairs the zone cannot answer for are no evidence either way.
    """
    for earlier, later in zip(ordered, ordered[1:]):
        try:
            wall_gap = _wall_gap(row_wall, earlier, later)
        except _NoOffset:
            continue
        gap = later - earlier
        # -1.7e308 and 1.7e308 are inf apart, which round() cannot take.
        if not math.isfinite(gap):
            continue
        if (abs(gap - round(gap / span) * span) <= tolerance
                and abs(wall_gap - round(wall_gap / span) * span) > tolerance):
            return True
    return False


def _wall_clock_buckets(offset, row_wall, earlier, later, span, tolerance):
    """Yield the whole-day buckets strictly between two real rows, in local time.

    Steps in whole local days from ``earlier``, so every bucket keeps the real
    rows' local time of day across a clock change. ``offset`` is a _checked one
    and ``row_wall`` what _row_clock gave for the rows.
    """
    wall_later = _local(offset, later)
    wall_earlier = row_wall(earlier)
    step = 1
    while True:
        wall = wall_earlier + step * span
        if wall >= wall_later - tolerance:
            return
        moment = _epoch_of_local(offset, wall, earlier)
        # A candidate that fell on or past a real row is not a bucket of its own.
        if earlier + tolerance < moment < later - tolerance:
            yield moment
        step += 1


def _first_day_of_month(index):
    """Days from 1 January 1970 to the 1st of month ``index`` (year * 12 + month - 1).

    Whole-number arithmetic on the Gregorian calendar, not datetime: a row's
    time can lie outside the years 1 to 9999 datetime knows.
    """
    # The year is taken to begin in March, so a leap day is its last.
    year, month = divmod(index - 2, 12)
    return (365 * year + year // 4 - year // 100 + year // 400
            + (153 * month + 2) // 5 - 719468)


def _month_of_day(day):
    """The index of the month that holds ``day`` (days since 1 January 1970)."""
    # At most one month out: 146097 days are 4800 months.
    index = (day + 719528) * 4800 // 146097
    while _first_day_of_month(index) > day:
        index -= 1
    while _first_day_of_month(index + 1) <= day:
        index += 1
    return index


class _Calendar(object):
    """The buckets of a CalendarSpan, numbered from the one that holds ``first``.

    Bucket 0 begins in the month of ``first``, the earliest row, or in January
    of its year for a span in years. bin counts quarters (and other spans of
    several months) from the month the search's time range begins in, January
    1970 on All time, so they need not be the calendar's. Every row it labelled
    is a whole number of buckets from there, so counting from a row gives the
    same months whichever it was. bin's years begin on 1 January. ``offset`` is
    a _checked zone function.
    """

    def __init__(self, span, offset, first, tolerance):
        self._months = span.months
        self._offset = offset
        self._tolerance = tolerance
        self._origin = 0
        month = self._month(first)
        self._origin = month - month % 12 if span.years else month
        self._starts = {}

    def _month(self, moment):
        wall = _local(self._offset, moment) + self._tolerance
        return _month_of_day(int(math.floor(wall / _DAY_SECONDS)))

    def bucket(self, moment):
        """The number of the bucket that holds ``moment``."""
        return (self._month(moment) - self._origin) // self._months

    def _wall(self, number):
        return _first_day_of_month(self._origin + number * self._months) * _DAY_SECONDS

    def start(self, number):
        """The epoch at which bucket ``number`` begins, where bin labels it."""
        if number not in self._starts:
            wall = self._wall(number)
            self._starts[number] = float(_epoch_of_local(self._offset, wall, wall))
        return self._starts[number]

    def length(self, number):
        """The seconds bucket ``number`` covers, what timechart puts in _span."""
        try:
            return self.start(number + 1) - self.start(number)
        except _NoOffset:
            # The next bucket begins past the years the zone data covers, as a
            # 40y one from 2025 does in London. That must not refuse a row the
            # zone can place, so it is counted without a clock change.
            return float(self._wall(number + 1) - self._wall(number))


def _tolerance(span, moments):
    """The float slack within which two times count as equal, for ``span``.

    ``moments`` are the times the slack must cover (None entries are skipped).
    """
    # A millionth of the span is not enough below a second: an epoch near
    # 1.8e9 is only held to about 2.4e-7 s, so 1767225600.124 - 0.001 lands
    # 2e-7 short of 1767225600.123 and a bucket a hair before start=, end= or a
    # real row was added. A few units in the last place of the largest time
    # cover that noise; capped well under a span, so two buckets never merge.
    magnitude = max(abs(moment) for moment in moments if moment is not None)
    return max(span * 1e-6, min(2 * math.ulp(magnitude), span / 4))


def _day_zone(utc_offset, ordered, span, tolerance):
    """The checked zone function that places whole-day buckets, and the rows' _row_clock.

    Both None without a zone, for a span that is not a whole number of days, when
    a ClockSpan's real rows are all on its fixed grid, and when the real rows show
    they were binned in fixed 24-hour days across a change.

    The unit alone does not decide: rows binned at 1d and filled with span=24h
    are off the fixed grid wherever local midnight is not midnight UTC, and keep
    local days. Where the two coincide (London in winter) the rows cannot show
    which bin it was, and the typed unit is taken.
    """
    if utc_offset is None or _whole_days(span) is None:
        return None, None
    if isinstance(span, ClockSpan) and all(
            abs(math.remainder(moment, span)) <= tolerance for moment in ordered):
        return None, None
    offset = _checked(utc_offset)
    row_wall = _row_clock(offset, ordered)
    if _rows_in_fixed_days(row_wall, ordered, span, tolerance):
        return None, None
    return offset, row_wall


def off_grid_gaps(times, span, utc_offset=None):
    """Count the gaps between consecutive real times that are off the span's grid.

    Returns ``(count, first_pair)``, the pair being the first two times (earlier,
    later) that are not a whole number of spans apart, or None. Two shapes are
    off the grid: a gap that is not close to a whole number of spans (rows never
    binned, or binned at another span), and one shorter than a span. A gap of
    several whole spans is not: missing buckets are what the command fills. For
    the same reason a span finer than the one the rows were binned at cannot be
    told from data with missing buckets, and is not reported.

    A span of a day or more allows the clock-change shift (23 or 25 hours, 167 or
    169 for a week) as the grid does: in whole local days where _day_zone gives a
    zone, else within ``_MAX_CLOCK_SHIFT``. Pure and never raises on finite input.
    """
    ordered = sorted(set(moment for moment in times if _finite(moment)))
    if len(ordered) < 2 or not _finite(span) or span <= 0:
        return 0, None
    tolerance = _tolerance(span, (ordered[0], ordered[-1]))
    offset, row_wall = _day_zone(utc_offset, ordered, span, tolerance)
    shifts = span >= _DAY_SECONDS - tolerance

    def off(distance, allowance):
        ratio = distance / span
        if not math.isfinite(ratio):
            return True
        whole = round(ratio)
        if whole < 1:
            return distance > tolerance
        return abs(distance - whole * span) > allowance

    count = 0
    first_pair = None
    for earlier, later in zip(ordered, ordered[1:]):
        wall_gap = None
        if offset is not None:
            try:
                wall_gap = _wall_gap(row_wall, earlier, later)
            except _NoOffset:
                wall_gap = None
        if wall_gap is not None:
            bad = off(wall_gap, tolerance)
        else:
            bad = off(later - earlier,
                      _MAX_CLOCK_SHIFT + tolerance if shifts else tolerance)
        if bad:
            count += 1
            if first_pair is None:
                first_pair = (earlier, later)
    return count, first_pair


# Room for the inferred span in a refusal: a cut one is marked with "...", so a
# hostile gap never pushes the advice, which comes last, past what splunkd shows.
_INFERRED_SPAN_CHARS = 18

# The binning the inferred-span refusals give as an example. Rows already at it
# or wider were binned (or are sparse), so binning at it again would leave the
# span as it is or make it finer: those get the given-span advice instead.
_BIN_EXAMPLE_SECONDS = 3600

# What splunkd shows of a command's error text; a message stays under it.
_MESSAGE_LIMIT = 256

_EPOCH_UTC = datetime.datetime(1970, 1, 1)


def too_many_buckets_message(span, max_buckets, inferred=False, earliest=None,
                             latest=None, earliest_option=None, latest_option=None):
    """The refusal for a range needing more than ``max_buckets`` buckets.

    Under 256 characters (what splunkd shows of a command's error), the advice
    last. An inferred span is one the person never typed, so the text says where
    it came from and that binning the rows first is the fix.

    ``earliest`` and ``latest`` are the edges of the range that was measured, so
    a row with an absurd ``_time`` is named instead of being hunted for;
    ``earliest_option`` / ``latest_option`` (``"start"``, ``"end"``) say that
    option set that edge rather than a row. Without edges the text has no times.
    When it would pass 256 characters the dates go first, then the times.
    """
    # The command's validator caps maxbuckets at its default, so at the default
    # the only fixes are a wider span or a narrower range; advising a raise
    # there would send the user into a second error.
    lowered = max_buckets < DEFAULT_MAX_BUCKETS
    if inferred and span < _BIN_EXAMPLE_SECONDS:
        advice = ("Bin the rows first, for example bin _time span=1h, %s." % (
            "give span=, or raise maxbuckets (up to %d)" % DEFAULT_MAX_BUCKETS
            if lowered else "or give span="))
    elif inferred:
        advice = "%s." % (
            "Give a wider span=, narrow the time range, or raise maxbuckets "
            "(up to %d)" % DEFAULT_MAX_BUCKETS
            if lowered else "Give a wider span= or narrow the time range")
    elif lowered:
        advice = ("Widen the span, narrow the time range, or raise maxbuckets "
                  "(up to %d)." % DEFAULT_MAX_BUCKETS)
    else:
        advice = "Widen the span or narrow the time range."
    if inferred:
        head = ("fillcontinuous inferred span=%s from the gaps between rows, which "
                "needs more than %d time buckets" % (
                    _cut(span_text(span), _INFERRED_SPAN_CHARS), max_buckets))
    else:
        # Cut like the inferred span: the times need the room.
        head = ("Filling this range at span=%s would need more than %d time buckets"
                % (_cut(_format_span(span), _INFERRED_SPAN_CHARS), max_buckets))
    if earliest is not None and latest is not None:
        for dates in (True, False):
            text = "%s from %s to %s. %s" % (
                head, edge_time_text(earliest, earliest_option, dates),
                edge_time_text(latest, latest_option, dates), advice)
            if len(text) < _MESSAGE_LIMIT:
                return text
    return "%s. %s" % (head, advice)


def too_many_rows_message(span, bucket_count, series_count, projected, max_rows,
                          inferred=False):
    """The refusal for a fill that would produce more than ``max_rows`` rows."""
    counts = (
        "%d bucket(s) across %d series would produce %d rows, over the %d row limit."
        % (bucket_count, series_count, projected, max_rows)
    )
    if not inferred:
        counts = "Filling " + counts
    if inferred:
        advice = (
            "Bin the rows first, for example bin _time span=1h, give span=, "
            "or group by fewer fields." if span < _BIN_EXAMPLE_SECONDS else
            "Give a wider span=, narrow the time range, or group by fewer fields.")
        return "fillcontinuous inferred span=%s from the rows; %s %s" % (
            _cut(span_text(span), _INFERRED_SPAN_CHARS), counts, advice)
    return (
        "%s Widen the span, narrow the time range, or group by fewer "
        "or lower-cardinality fields." % counts
    )


def build_grid(times, span, range_start=None, range_end=None,
               max_buckets=DEFAULT_MAX_BUCKETS, utc_offset=None, inferred=False):
    """Return the ordered bucket timestamps covering ``times``.

    Every observed timestamp is preserved exactly. Synthetic buckets are added
    into interior gaps, and beyond the observed range for every bucket that
    overlaps ``[range_start, range_end)``: ``range_end`` is exclusive, like a
    search's latest time, and the bucket that holds an unaligned ``range_start``
    is included. A bucket is labelled by its start, so with the search's earliest
    and latest times these are the buckets ``timechart`` shows for the window.

    ``utc_offset`` is a function from an epoch to the search user's UTC offset
    in seconds (None when it cannot say). With it, buckets of a whole number of
    days are placed in whole local days, so they sit on the same local time as
    the real rows across a daylight-saving change. Without it, for any other
    span, for a ClockSpan whose real rows are all on its fixed grid, or when the
    real rows themselves were binned in fixed 24-hour days across a change of
    this zone, buckets are placed in fixed seconds as before.

    ``inferred`` says ``span`` was worked out from the rows rather than given,
    which changes only the wording of the bucket-limit refusal.
    """
    # Before the empty-times return, so the core is safe on its own and the
    # answer does not depend on the data.
    check_range_bound("start", range_start)
    check_range_bound("end", range_end)

    ordered = sorted(set(times))
    if not ordered:
        return []

    if max_buckets is None:
        max_buckets = DEFAULT_MAX_BUCKETS

    first, last = ordered[0], ordered[-1]

    # Floating point spans (sub-second, or a fractional inferred span) make
    # exact comparison unsafe; everything within this slack counts as equal.
    # A millionth of the span is not enough below a second: an epoch near
    # 1.8e9 is only held to about 2.4e-7 s, so 1767225600.124 - 0.001 lands
    # 2e-7 short of 1767225600.123 and a bucket a hair before start=, end= or a
    # real row was added. A few units in the last place of the largest time
    # cover that noise; capped well under a span, so two buckets never merge.
    tolerance = _tolerance(span, (first, last, range_start, range_end))
    grid = []

    earliest, earliest_option, latest, latest_option = _range_edges(
        first, last, range_start, range_end, tolerance)

    def too_many():
        return FillContinuousError(too_many_buckets_message(
            span, max_buckets, inferred, earliest, latest, earliest_option, latest_option))

    def guard():
        if len(grid) > max_buckets:
            raise too_many()

    # Refused before any stepping. A day added to 1e300 is lost to rounding, so
    # a loop that walks there makes no progress and never reaches guard(), and
    # times that are inf apart cannot be counted at all. The whole range is
    # measured, not each gap: near 4e25 every gap can be under the limit and
    # still be walked without adding a bucket, once per row. A tenth and one span
    # of slack, as a day bucket can be up to _MAX_CLOCK_SHIFT (a twelfth of a
    # day) longer than its span; guard() still counts those. range_start needs
    # no check here: the leading generators make their own.
    final = last if range_end is None else max(last, range_end)
    if (final - first) / span > max_buckets * 1.1 + 1:
        raise too_many()

    offset, row_wall = _day_zone(utc_offset, ordered, span, tolerance)

    def add(wall_clock, fixed):
        """Append the buckets of one stretch, each checked against the limit.

        ``wall_clock`` is the generator that places them in local days (None
        without a zone); ``fixed`` places them in fixed seconds. When the zone
        runs out part-way (a time its list of clock changes does not cover), the
        stretch is redone with ``fixed``, so the zone only ever improves a
        result and never fails a search.
        """
        mark = len(grid)
        if wall_clock is not None:
            try:
                for bucket in wall_clock:
                    grid.append(bucket)
                    guard()
                return
            except _NoOffset:
                del grid[mark:]
        for bucket in fixed:
            grid.append(bucket)
            guard()

    def leading_fixed():
        # How many spans back the bucket that holds range_start begins: a
        # range_start inside a bucket keeps that bucket (bin labels a bucket by
        # its start, and timechart over the window shows it), so the quotient
        # is rounded up, less a slack so a start on a boundary adds no extra
        # one. The range stays lazy, so a wildly distant range_start trips the
        # bucket guard rather than allocating.
        quotient = (first - range_start) / span
        # A finite start can still be unreachable: with a tiny span the
        # quotient itself overflows to inf, and int() would raise. Anything
        # past max_buckets would trip the guard on the way anyway, so say so now.
        if not math.isfinite(quotient) or quotient > max_buckets:
            raise too_many()
        for step in range(int(math.ceil(quotient - tolerance / span)), 0, -1):
            yield first - step * span

    def leading_wall_clock():
        # Whole local days back from the first real row, each kept when the day
        # overlaps range_start: the one after it begins after range_start. Two
        # more than the whole count are tried, since the day that holds an
        # unaligned range_start begins before it, and the wall clocks of a day
        # that is 25 hours long are a day further apart than its epochs suggest.
        # Walked from the earliest, carrying the following boundary, so the
        # range stays lazy.
        wall_first = row_wall(first)
        wall_start = _local(offset, range_start)
        quotient = (wall_first - wall_start) / span
        if not math.isfinite(quotient) or quotient > max_buckets:
            raise too_many()
        steps = int(quotient + _QUOTIENT_EPSILON) + 2
        moment = _epoch_of_local(offset, wall_first - steps * span, first)
        previous = None
        for step in range(steps, 0, -1):
            following = (_epoch_of_local(offset, wall_first - (step - 1) * span, first)
                         if step > 1 else first)
            # Never a bucket on or after the one after it, or one that does not
            # come after the one before it, whatever the zone says. The one
            # after must also begin later on the wall clock: a start inside a
            # repeated midnight hour is before the second midnight's epoch but
            # not before its day, so the day before does not overlap the window.
            if (following > range_start + tolerance
                    and wall_first - (step - 1) * span > wall_start + tolerance
                    and moment < following - tolerance
                    and moment < first - tolerance
                    and (previous is None or moment > previous + tolerance)):
                previous = moment
                yield moment
            moment = following

    def trailing_fixed():
        step = 1
        # range_end is exclusive, like a search's latest time.
        while last + step * span < range_end - tolerance:
            yield last + step * span
            step += 1

    def trailing_wall_clock():
        wall_last = row_wall(last)
        previous = last
        step = 1
        while True:
            moment = _epoch_of_local(offset, wall_last + step * span, last)
            if moment >= range_end - tolerance:
                return
            # Never a bucket on or before the one before it, whatever the zone says.
            if moment > previous + tolerance:
                previous = moment
                yield moment
            step += 1

    if range_start is not None and range_start < first - tolerance:
        add(leading_wall_clock() if offset is not None else None, leading_fixed())

    grid.append(first)
    for earlier, later in zip(ordered, ordered[1:]):
        add(
            _wall_clock_buckets(offset, row_wall, earlier, later, span, tolerance)
            if offset is not None else None,
            _interior_buckets(earlier, later, span, tolerance),
        )
        grid.append(later)
        guard()

    if range_end is not None and range_end > last + tolerance:
        add(trailing_wall_clock() if offset is not None else None, trailing_fixed())

    return grid


def build_calendar_grid(times, span, range_start=None, range_end=None,
                        max_buckets=DEFAULT_MAX_BUCKETS, utc_offset=None):
    """The buckets of a CalendarSpan covering ``times``, as ``(grid, lengths, off_grid)``.

    ``grid`` is as build_grid gives it: every real time as it is, and the start
    of each bucket that holds none. ``lengths`` maps each of them (_quantise) to
    its bucket's length in seconds, what timechart puts in ``_span``.
    ``off_grid`` lists the real times that are not where a bucket begins. A
    bucket holding such a row is not missing, so none is added beside it.

    There is no fallback without a zone: a month begins at a local midnight.
    """
    check_range_bound("start", range_start)
    check_range_bound("end", range_end)
    ordered = sorted(set(times))
    if not ordered:
        return [], {}, []
    if max_buckets is None:
        max_buckets = DEFAULT_MAX_BUCKETS
    if utc_offset is None:
        raise FillContinuousError(
            "fillcontinuous span=%s needs the search's time zone, and Splunk gave none "
            "it can read. For counts and sums, fill at span=1d, then add "
            "| bin _time span=%s | stats sum(count) as count by _time host"
            % (span.text, span.text)
        )

    first, last = ordered[0], ordered[-1]
    # Of a day, not of the span: a millionth of 70 years is 37 minutes.
    tolerance = _tolerance(_DAY_SECONDS, (first, last, range_start, range_end))
    earliest, earliest_option, latest, latest_option = _range_edges(
        first, last, range_start, range_end, tolerance)

    def too_many():
        return FillContinuousError(too_many_buckets_message(
            span, max_buckets, False, earliest, latest, earliest_option, latest_option))

    # As in build_grid, before any lookup or stepping. A month is up to a tenth
    # longer than the 28 days it is counted at here.
    if (latest - earliest) / (span.months * 28 * _DAY_SECONDS) > max_buckets * 1.1 + 1:
        raise too_many()

    try:
        calendar = _Calendar(span, _checked(utc_offset), first, tolerance)
        numbers = [calendar.bucket(moment) for moment in ordered]
        low, high = numbers[0], numbers[-1]
        if earliest_option:
            low = min(low, calendar.bucket(range_start))
        if latest_option:
            beyond = calendar.bucket(range_end)
            # range_end is exclusive, like a search's latest time.
            if calendar.start(beyond) >= range_end - tolerance:
                beyond -= 1
            high = max(high, beyond)
        held = set(numbers)
        if high - low + 1 > max_buckets:
            raise too_many()
        if len(ordered) + (high - low + 1) - len(held) > max_buckets:
            # The buckets alone fit, so a wider span or a narrower range is not
            # the fix: the rows keep many times within a bucket.
            raise FillContinuousError(
                "fillcontinuous span=%s: the rows have more different times than the "
                "limit of %d time buckets, so they are not binned by %s. Run "
                "bin _time span=%s before stats."
                % (span.text, max_buckets, span.text, span.text)
            )
        placed = list(zip(ordered, numbers))
        placed.extend((calendar.start(number), number)
                      for number in range(low, high + 1) if number not in held)
        placed.sort()
        lengths = {_quantise(moment): calendar.length(number) for moment, number in placed}
        off_grid = [moment for moment, number in zip(ordered, numbers)
                    if abs(moment - calendar.start(number)) > tolerance]
    except _NoOffset:
        raise FillContinuousError(
            "fillcontinuous span=%s cannot place buckets from %s to %s: part of that is "
            "outside the years Splunk's time zone data covers. Narrow the time range."
            % (span.text, edge_time_text(earliest, earliest_option),
               edge_time_text(latest, latest_option))
        )
    return [moment for moment, _ in placed], lengths, off_grid


def _range_edges(first, last, range_start, range_end, tolerance):
    """``(earliest, its option, latest, its option)``: the edges a refusal names.

    A row's time and None, or start= / end= when that option pushed the edge
    past the rows (the same tests that add the leading and trailing buckets, so
    the label says what built the grid).
    """
    earliest = ((range_start, "start")
                if range_start is not None and range_start < first - tolerance
                else (first, None))
    latest = ((range_end, "end") if range_end is not None and range_end > last + tolerance
              else (last, None))
    return earliest + latest


def _single_quoted(name):
    """Whether a group-by name carries a single quote at either end.

    Splunk leaves single quotes on search command arguments, so ``'Cost Center'``
    arrives as the two names ``'Cost`` and ``Center'``. Eval and where quote field
    names that way, so people type it here; only double quotes group a name.
    A quote inside a name (``O'Brien``) is just a character.
    """
    text = str(name)
    return text.startswith("'") or text.endswith("'")


def _quoted_runs(group_fields):
    """The runs of group-by names a single-quoted name was split into.

    ``'Server Host Name'`` arrives as ``'Server``, ``Host``, ``Name'``: each run
    is the names from one that opens a quote to the next that closes it, quotes
    still on. A name quoted whole (``'host'``) is a run of one. A quote never
    closed makes no run: the names after it may be meant on their own.
    """
    names = [str(field) for field in group_fields]
    runs = []
    index = 0
    while index < len(names):
        first = names[index]
        index += 1
        if not first.startswith("'"):
            continue
        if len(first) > 1 and first.endswith("'"):
            runs.append([first])
            continue
        for end in range(index, len(names)):
            if names[end].endswith("'"):
                runs.append([first] + names[index:end + 1])
                index = end + 1
                break
        else:
            break       # nothing closes this one, so no later one is closed either
    return runs


def _requoted_name(group_fields, candidates):
    """The name a single-quoted run of group-by names was meant to be, or None.

    ``'Region``, ``Zone'`` is put back together with whichever separator gives a
    field the rows have (``Region, Zone``): the comma or space that separated
    the pieces is not kept, so a guess that matches no field would mislead. A
    name quoted whole (``'host'``) needs no guessing, only the rows' spelling
    when they have it. The first run that gives a name wins; None when none does.
    """
    lowered = {}
    for name in candidates:
        lowered.setdefault(str(name).lower(), name)
    for run in _quoted_runs(group_fields):
        if len(run) == 1:
            inner = run[0][1:-1]
            if inner:
                return str(lowered.get(inner.lower(), inner))
            continue
        inner = [run[0][1:]] + run[1:-1] + [run[-1][:-1]]
        for separator in (" ", ", ", ","):
            joined = separator.join(inner)
            if joined.lower() in lowered:
                return str(lowered[joined.lower()])
    return None


def _quote_advice(group_fields, candidates, fits):
    """The advice for a single-quoted name: the longest form that ``fits``.

    The person's own name when it can be pieced back together, else the
    general ``by "Cost Center"``; the shortest form last so splunkd's cut
    never takes the example. ``fits`` takes the advice and says whether the
    whole message then stays within what splunkd shows.
    """
    name = _requoted_name(group_fields, candidates)
    example = shown_field(name) if name else '"Cost Center"'
    forms = [
        " Single quotes do not group a name. Use double quotes: by %s." % example,
        ' Single quotes do not group a name. Use double quotes: by "Cost Center".',
        ' Use double quotes: by "Cost Center".',
    ]
    for form in forms:
        if fits(form):
            return form
    return forms[-1]


def check_group_fields_present(group_fields, seen, candidates):
    """Refuse the group-by fields that are on no timed row, naming the closest real ones.

    ``seen`` is the group-by fields at least one row with a numeric ``_time``
    carries; ``candidates`` the other fields those rows have, the ones that are
    not grouped by. A field on no such row cannot tell series apart: every row
    reads it as absent, so the series it should split merge, and the real field
    (the one the person meant) is treated as one more value column. The command
    asks Splunk for its group-by fields (see prepare()), so one on no row is on
    none of the events either, and is almost always a misspelling or the wrong
    case. Over events the candidates are only the fields Splunk passed on.

    Every missing field is named in the one message, each with its closest
    candidate. When one has none, the fields the rows do have are listed, as
    many as fit: that list is what the person needs to correct it. The text is
    kept to what splunkd shows (``_MESSAGE_BYTES``), the advice last.
    """
    missing = []
    for field in group_fields:
        if field not in seen and field not in missing:
            missing.append(field)
    if not missing:
        return

    lowered = {}
    for name in candidates:
        lowered.setdefault(str(name).lower(), name)
    # Every piece of a single-quoted name, the middle ones too: Host in
    # 'Server Host Name' is a third of a name, not a misspelling of host.
    slipped = set()
    for run in _quoted_runs(group_fields):
        slipped.update(run)
    # The pieces of a quoting slip are named first: the advice that ends the
    # message is about them, and _fitted always names the first part. A piece
    # has no suggestion, so it is short enough that the advice always fits.
    quoted_parts = []
    parts = []
    unmatched = False
    for field in missing:
        # Case-folded, like the option names: Host for host is a slip of the
        # shift key. Other group-by fields are never offered: they are used.
        part = shown_field(field)
        if _single_quoted(field) or str(field) in slipped:
            # A quoting slip, not a misspelling: a suggestion for part of a name
            # ('Region -> Region, Zone) would only point at the wrong thing.
            quoted_parts.append(part)
            continue
        close = difflib.get_close_matches(str(field).lower(), list(lowered), n=1)
        if close:
            part += " (did you mean %s?)" % shown_field(lowered[close[0]])
        else:
            unmatched = True
        parts.append(part)
    parts = quoted_parts + parts

    head = "fillcontinuous cannot group by "
    middle = ": no row with a _time has %s, so %s cannot tell series apart." % (
        ("that field", "it") if len(missing) == 1 else ("these fields", "they"))
    check = " Check the spelling and case." if unmatched else ""
    advice = ""
    if quoted_parts:
        # _fitted always names the first part, and says how many it left out.
        base = _size(head + parts[0] + _more(len(parts) - 1) + middle + check)
        advice = _quote_advice(
            group_fields, candidates, lambda form: base + _size(form) <= _MESSAGE_BYTES)
    named = _fitted(
        parts, _MESSAGE_BYTES - _size(head + middle + advice + check))
    text = head + named + middle + advice
    if unmatched and candidates:
        room = _MESSAGE_BYTES - _size(text + " The rows have: .")
        listed = "%s The rows have: %s." % (
            text, _fitted([shown_field(name) for name in candidates], room))
        # _fitted always names the first field; when even that does not fit
        # beside long names, the general advice is what is left room for.
        if _size(listed) <= _MESSAGE_BYTES:
            check = listed[len(text):]
    text += check
    raise FillContinuousError(text)


def fill(records, group_fields, span=None, fillvalue="0", range_start=None,
         range_end=None, marker_field=None, max_buckets=DEFAULT_MAX_BUCKETS,
         max_rows=DEFAULT_MAX_ROWS, utc_offset=None):
    """Densify ``records`` so every series has a row in every time bucket.

    ``records`` is any iterable of mappings, as delivered by a search command.
    ``group_fields`` names the fields whose combined values identify a series.
    Records without a numeric ``_time`` are passed through untouched rather than
    dropped, so nothing is silently lost. A multivalue group value (a list) is
    one series made of its values in order, and filled rows carry the same list.
    ``marker_field`` must be a new field: one the rows already carry is refused
    rather than overwritten. ``span`` is seconds, None to infer them (the
    widths of _inferred_spans, the first that fits both limits), or a
    CalendarSpan. parse_span's ClockSpan says the seconds were typed in a unit
    bin does not take on the local clock. Rows all in one time bucket, with no
    ``span`` and no ``range_start`` or ``range_end``, come back with no row
    added: ``bucket_count`` is then 1 and the result's ``span`` is None.
    An added row's ``_time`` is that of the first real row at the same time
    whose ``_time`` is text, whatever its series. Where there is none it has
    as many decimals as the real rows' plain numbers all have, at most six and
    never fewer than the time needs to the microsecond; when their counts
    differ, no trailing zeros.
    ``utc_offset`` is passed to ``build_grid`` or, for a calendar span, to
    ``build_calendar_grid``. When any row with a numeric ``_time`` is an event
    (_is_event), Splunk's own event fields have no value on the added rows,
    whatever ``fillvalue`` is, unless they are grouped by.
    """
    calendar = isinstance(span, CalendarSpan)
    if span is not None and not calendar and span <= 0:
        raise FillContinuousError("Span must be greater than zero.")
    check_range_bound("start", range_start)
    check_range_bound("end", range_end)
    check_range_order(range_start, range_end)
    # Materialised first: an iterator of group fields would otherwise be used
    # up by the marker check, leaving no fields and merging every series.
    group_fields = list(group_fields)
    # Here as well as in the command, so the core is safe on its own.
    check_marker(marker_field, group_fields)

    # Callers may hand through unset command options rather than omitting the
    # argument, so None means "use the default" rather than being an error.
    if fillvalue is None:
        fillvalue = "0"
    elif fillvalue == "":
        # "" asks for a field with no value. Written as an empty string it
        # would reach Splunk as one (see csv_line).
        fillvalue = None
    if max_buckets is None:
        max_buckets = DEFAULT_MAX_BUCKETS
    if max_rows is None:
        max_rows = DEFAULT_MAX_ROWS

    originals = []
    passthrough = []
    undated_count = 0
    observed_times = set()
    time_texts = {}
    occupied = set()
    series_order = []
    series_seen = set()
    value_fields = []
    value_seen = set()
    span_field_present = False

    group_lookup = set(group_fields)
    group_seen = set()

    marker_in_use = False
    events = False

    for record in records:
        # Key presence, not truthiness: an empty value is still the user's
        # field. Passthrough rows count too, so the answer does not depend on
        # whether _time parsed.
        if marker_field and marker_field in record:
            marker_in_use = True
        moment = _to_epoch(record.get("_time"))
        if moment is None:
            passthrough.append(record)
            undated_count += _is_undated(record.get("_time"))
            continue

        key = tuple(_series_value(record.get(field)) for field in group_fields)
        if key not in series_seen:
            series_seen.add(key)
            series_order.append(key)

        observed_times.add(moment)
        occupied.add((key, _quantise(moment)))
        if isinstance(record["_time"], str):
            time_texts.setdefault(_quantise(moment), record["_time"])
        originals.append((moment, key, record))
        events = events or _is_event(record)

        for field in record:
            if field == "_span":
                span_field_present = True
            elif field in group_lookup:
                group_seen.add(field)
            elif field == "_time":
                continue
            elif field.startswith("_"):
                # Other internal fields carry no meaningful zero, so they are
                # left off synthetic rows rather than invented.
                continue
            elif field not in value_seen:
                value_seen.add(field)
                value_fields.append(field)

    if marker_in_use:
        raise FillContinuousError(
            "fillcontinuous marker=%s names a field the results already have; "
            "marking would overwrite it with 0 and 1. Name a new field, for "
            "example marker=was_filled, or rename the existing field before this "
            "command." % shown(marker_field)
        )

    if not originals:
        return FillResult(list(passthrough), span, 0, 0, 0, len(passthrough),
                          undated_count=undated_count)

    check_group_fields_present(group_fields, group_seen, value_fields)

    inferred = span is None
    widths = [span]
    if inferred:
        widths = _inferred_spans(observed_times, utc_offset)
        # Times less than a microsecond apart are one bucket to the inference, so
        # only a difference that overflows gets its own words.
        if not widths and not math.isfinite(
                max(observed_times) - min(observed_times)):
            raise FillContinuousError(
                "Cannot infer a span: the rows' times are too far apart to "
                "measure. Pass span explicitly, for example: fillcontinuous "
                "span=1h by host"
            )
        # Rows in one bucket need no span, as every series has its row there; a
        # start= or end= asks for buckets beyond it, which only a span can place.
        if not widths and (range_start is not None or range_end is not None):
            raise FillContinuousError(
                "Cannot infer a span from a single time bucket. Pass span "
                "explicitly, for example: fillcontinuous span=1h by host"
            )

    if not widths:
        grid = []
    elif calendar:
        grid, lengths, off_grid = build_calendar_grid(
            observed_times, span, range_start=range_start, range_end=range_end,
            max_buckets=max_buckets, utc_offset=utc_offset,
        )
    else:
        # A finer width than the most common gap must never turn a search that
        # returned rows into a refusal: past either limit, go on to the next,
        # and only the last one's refusal is heard.
        *finer, span = widths
        for width in finer:
            try:
                grid = build_grid(
                    observed_times, width, range_start=range_start,
                    range_end=range_end, max_buckets=max_buckets,
                    utc_offset=utc_offset, inferred=inferred,
                )
            except FillContinuousError:
                continue
            if len(grid) * len(series_order) <= max_rows:
                span = width
                break
        else:
            grid = build_grid(
                observed_times, span, range_start=range_start, range_end=range_end,
                max_buckets=max_buckets, utc_offset=utc_offset, inferred=inferred,
            )

    # Checked before anything is materialised. The grid on its own may be well
    # inside its limit while the product is not: a few hundred rows spread over
    # a few hundred series is enough to amplify into millions.
    projected = len(grid) * len(series_order)
    if projected > max_rows:
        raise FillContinuousError(too_many_rows_message(
            span, len(grid), len(series_order), projected, max_rows, inferred))

    # After the grid and the row limit, so an error is the only thing said.
    if not widths:
        off_grid_count, off_grid_pair = 0, None
    elif calendar:
        off_grid_count, off_grid_pair = len(off_grid), tuple(off_grid[:1]) or None
    else:
        off_grid_count, off_grid_pair = off_grid_gaps(observed_times, span, utc_offset)
        span_value = _format_number(span)

    output = []

    # None, not a missing key: it is written as no value all the same, and the
    # column keeps its place when an added row is the first one written.
    filled_values = {
        name: None if events and _is_event_field(name) else fillvalue
        for name in value_fields
    }

    # Built once per series, not per row: a multivalue of a thousand values
    # filled across many buckets would otherwise copy its list and its joined
    # sort string into every synthetic row (hundreds of MB from two input rows).
    # An absent value sorts as the empty string does, so the two series are told
    # apart to keep one order in every bucket: absent first.
    sort_keys = {key: (_sortable(key), tuple(value is not None for value in key))
                 for key in series_order}

    for moment, key, record in originals:
        if marker_field:
            record = dict(record)
            record[marker_field] = "0"
        output.append((moment, sort_keys[key], record))

    # Splunk groups by the text of _time, so an added row must write a time as
    # the real rows at it do: .25 beside .250 is two groups. Worked out once for
    # each bucket, not for each added row.
    decimals = _shared_decimals(record["_time"] for _, _, record in originals)
    buckets = []
    for bucket in grid:
        identity = _quantise(bucket)
        text = time_texts.get(identity) or _bucket_time(bucket, decimals)
        buckets.append((bucket, identity, text))

    filled_count = 0
    for key in series_order:
        # A field that was absent on the real rows stays absent, rather than
        # being invented as an empty string. A multivalue goes back as a list,
        # the type the real rows carry; the rows of one series share it, which
        # is safe because nothing downstream mutates a record's values.
        group_values = [
            (field, list(value) if isinstance(value, tuple) else value)
            for field, value in zip(group_fields, key)
            if value is not None
        ]
        sort_key = sort_keys[key]
        for bucket, identity, time_text in buckets:
            if (key, identity) in occupied:
                continue
            synthetic = {"_time": time_text}
            synthetic.update(group_values)
            synthetic.update(filled_values)
            if span_field_present:
                synthetic["_span"] = (
                    _format_number(lengths[identity]) if calendar else span_value)
            if marker_field:
                synthetic[marker_field] = "1"
            output.append((bucket, sort_key, synthetic))
            filled_count += 1

    # Text order, as `stats by _time, ...` gives it (see _sortable): that is what
    # the input almost always is, so the command does not reshuffle a caller's results.
    output.sort(key=lambda item: (item[0], item[1]))

    ordered_records = [item[2] for item in output]
    ordered_records.extend(passthrough)

    return FillResult(
        records=ordered_records,
        span=span,
        bucket_count=len(grid) if widths else 1,
        series_count=len(series_order),
        filled_count=filled_count,
        skipped_count=len(passthrough),
        off_grid_count=off_grid_count,
        off_grid_pair=off_grid_pair,
        undated_count=undated_count,
    )


def _to_epoch(value):
    """Return ``value`` as a finite float epoch, or None if it is not one."""
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        moment = float(value)
    else:
        text = str(value).strip()
        # float() allows an underscore between digits and Splunk does not, so
        # strftime's 2026_01_02 would be taken for 20260102 seconds.
        if "_" in text:
            return None
        try:
            moment = float(text)
        except ValueError:
            return None

    # Reject inf and nan, including the silent overflow of something like
    # "1e400". An infinite timestamp makes the gap between two buckets
    # infinite, so the grid builder iterates until the bucket guard trips; nan
    # compares false against everything and would become a bucket of its own.
    # Non-finite values are treated as unparseable, so the row passes through
    # untouched rather than being dropped.
    if not math.isfinite(moment):
        return None
    return moment


def _is_undated(value):
    """Whether a _time that is no number is also not one piece of text.

    Absent, blank, or several values (stats values(_time) as _time): formatting
    later, the advice for text, would not help any of these.
    """
    if value is None or isinstance(value, (list, tuple)):
        return True
    return not str(value).strip()


def _quantise(moment):
    """Bucket identity key, rounded so float noise cannot split one bucket."""
    return round(moment, 6)


def _series_value(value):
    """Hashable form of one group-by value, for the series key.

    splunklib hands a multivalue field over as a list, and the key goes into
    sets. The values stay in their order, so ["a", "b"] and ["b", "a"] are two
    series. splunklib only makes a list for two or more values, so a one-item
    list is folded into its item and an empty one into None (absent), so one
    series is never split in two.
    """
    if isinstance(value, (list, tuple)):
        if not value:
            return None
        if len(value) == 1:
            return value[0]
        return tuple(value)
    return value


def _sortable(key):
    """Sort key for a series tuple, since None and str do not compare.

    Values compare as text, never as numbers: `stats count by _time h` orders
    the by values as text, byte by byte (observed on the dev Splunk: "9", "10",
    "2" come out 10, 2, 9), and the output follows it. Do not make this numeric.

    A multivalue sorts as its values joined by a newline, which is how Splunk
    shows it as one string; str() of the tuple would put "('a', 'b')" first.
    """
    return tuple(
        "" if value is None
        else "\n".join(str(item) for item in value) if isinstance(value, tuple)
        else str(value)
        for value in key
    )


def _format_time(moment):
    """Render an epoch for a message: without trailing zeros.

    Not what a filled row carries; see _bucket_time.
    """
    return _format_number(moment)


# A _time whose decimals can be counted; 1.7672256e9 says nothing about them.
_PLAIN_DECIMAL = re.compile(r"-?[0-9]+(?:\.([0-9]*))?\Z")
_MAX_DECIMALS = 6


def _shared_decimals(texts):
    """How many decimals the plain numbers among ``texts`` are all written with.

    0 when they differ or there is none, so that added rows are then written without trailing
    zeros. At most _MAX_DECIMALS: a _time with 100,000 zeros must not be padded
    onto every added row.
    """
    counts = set()
    for text in texts:
        match = _PLAIN_DECIMAL.match(text) if isinstance(text, str) else None
        if match:
            counts.add(len(match.group(1) or ""))
    return min(counts.pop(), _MAX_DECIMALS) if len(counts) == 1 else 0


def _bucket_time(moment, decimals):
    """``_time`` for an added row at a time no real row has as text.

    With at least ``decimals`` decimals, and never fewer than the time needs to
    the microsecond.
    """
    # Rounded first: stepping by a float can land on 1767225600.9999999, which
    # is the whole second after it. Then never with an exponent, which
    # _format_number writes under 0.0001.
    rounded = round(moment, 6)
    text = _format_number(rounded)
    if "e" in text:
        text = ("%.6f" % rounded).rstrip("0")
    whole, _, fraction = text.partition(".")
    fraction = fraction.ljust(decimals, "0")
    return whole + "." + fraction if fraction else whole


def _utc_date(moment):
    """``moment`` (epoch seconds) as ``YYYY-MM-DD HH:MM:SS`` in UTC, or None past years 1 to 9999.

    Worked out by hand from a fixed epoch: ``strftime`` writes year 1 as ``1``
    (not ``0001``) on Linux, ``fromtimestamp`` fails for negative times on
    Windows, and formatting in the process's own zone crashed #381. The
    fraction is dropped (floored), so -0.5 is the last second of 1969.
    """
    try:
        when = _EPOCH_UTC + datetime.timedelta(seconds=math.floor(moment))
    except (OverflowError, ValueError):
        return None
    return "%04d-%02d-%02d %02d:%02d:%02d" % (
        when.year, when.month, when.day, when.hour, when.minute, when.second)


def edge_time_text(moment, option=None, with_date=True):
    """An edge of a refused range as a person reads it: ``[start=|end=]<epoch>[ (<date> UTC)]``.

    A time inside years 1 to 9999 is written as an epoch number without trailing
    zeros and, with ``with_date``, its UTC date. One outside them has no date and is rounded to
    six significant digits in scientific form (``1e300``): the exact value of a
    1e300 is 301 digits, and nobody can search for it by equality anyway.
    """
    # The date is worked out from the epoch as printed (six decimals), not the
    # raw float: 99999.9999996 prints as 100000, and a date of 03:46:39 beside it
    # would name a second the text does not.
    printed = round(float(moment), 6)
    date = _utc_date(printed)
    if date is None:
        mantissa, exponent = ("%.5e" % moment).split("e")
        text = "%se%d" % (mantissa.rstrip("0").rstrip("."), int(exponent))
    else:
        text = _format_time(printed)
        if with_date:
            text += " (%s UTC)" % date
    return (option + "=" + text) if option else text


def _format_span(span):
    """Render a span for a message; a tiny one must not read as span=0.0."""
    if isinstance(span, CalendarSpan):
        return span.text
    text = _format_number(span)
    if float(text) == 0 and span:
        text = repr(float(span))
    return shown(text)


def _format_number(value):
    if float(value).is_integer():
        return str(int(value))
    return repr(round(float(value), 6))


# Units `bin` reads for a span, largest first. Sub-second spans are written in
# milliseconds, or microseconds when not whole milliseconds: on the dev Splunk
# `bin` refused `span=0.001`, `span=1.5`, `span=0.5s` and `span=0.0005s` as
# invalid, so a bare fraction would be advice that fails,
# while `span=100us` and `span=250us` binned. (`bin` is as strict about the
# number: `3us` and `1500ms` are refused too, so the text is the same span,
# not a promise that Splunk has a bin of that width; _bin_has_span says which.)
_BIN_UNITS = (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1))


def span_text(span):
    """``span`` (seconds) as ``bin`` reads it: 3600 is 1h, 5400 90m, 0.25 250ms, 0.0004 400us.

    A ClockSpan is never written in days or weeks: bin puts 1d and 24h buckets
    in different places. A WeekdaySpan keeps its snap (1w@w1), without which bin
    would begin its weeks on another day.
    """
    if float(span).is_integer() and span > 0:
        whole = int(span)
        for unit, seconds in _BIN_UNITS:
            if isinstance(span, ClockSpan) and seconds >= _DAY_SECONDS:
                continue
            if whole % seconds == 0:
                # Not after hours (2.5d is 60h), where bin ignores it.
                snap = "@" + span.snap if isinstance(span, WeekdaySpan) and unit in "wd" else ""
                return shown("%d%s%s" % (whole // seconds, unit, snap))
    milliseconds = span * 1000
    if milliseconds >= 1 and abs(milliseconds - round(milliseconds)) <= 1e-9 * milliseconds:
        return shown("%dms" % round(milliseconds))
    microseconds = span * 1e6
    # The tolerance is relative but tight (1e-12): the inference rounds to 6
    # decimals, so a float error is about 1e-16 of the value, while a span with a
    # fraction of a microsecond must not be rounded into another one.
    if microseconds >= 1 and abs(microseconds - round(microseconds)) <= 1e-12 * microseconds:
        return shown("%dus" % round(microseconds))
    return shown(_format_span(span) + "s")


def _bin_has_span(span):
    """Whether ``bin _time span=<span_text(span)>`` bins rows rather than none.

    On the dev Splunk `bin` took whole seconds of any size (2156s) and a part of
    a second only when it divides one evenly (100us, 400us, 250ms, 2ms), and
    refused 1500us, 3000us, 1000ms, 1000001us and 2156123457us as invalid.
    Advice to run one of those would fail.
    """
    if not math.isfinite(span) or span <= 0:
        return False
    if float(span).is_integer():
        return True
    microseconds = span * 1e6
    whole = round(microseconds)
    return (1 <= whole < 1000000
            and abs(microseconds - whole) <= 1e-12 * microseconds
            and 1000000 % whole == 0)


def _nearest_bin_span(span):
    """A span `bin` does take for one it does not, or None for no usable number.

    Under a second it is the next wider width that divides a second, as a
    narrower one would leave more buckets than the data has: in whole
    milliseconds from 1 ms up (2ms for 1500us, not 1600us, which `bin` also
    takes) and whole microseconds below that. From a second up it is the
    nearest whole second, halves going up.
    """
    if not math.isfinite(span) or span <= 0:
        return None
    if span >= 1:
        return float(math.floor(span + 0.5))
    per_second = 1000 if span >= 0.001 else 1000000
    # The tolerance keeps a float error from pushing an exact width to the next.
    narrowest = max(1, math.ceil(span * per_second * (1 - 1e-12)))
    return next(width for width in range(narrowest, per_second + 1)
                if per_second % width == 0) / per_second


# Lengths in days of a month, a quarter and a year. No fixed span fills such
# rows, so the warning for an inferred one names the calendar span first.
_CALENDAR_LENGTHS = ((28, 31, "monthly", "1mon"), (89, 92, "quarterly", "1q"),
                     (365, 366, "yearly", "1y"))

# Local midnight is at most 14 hours before midnight UTC (Kiribati).
_MAX_UTC_OFFSET = 14 * 3600


def _calendar_alternative(span, moment):
    """``(kind, calendar span)`` when ``span`` is as long as a month, quarter or year.

    None for any other. ``moment`` is a real row's time, which says whether
    yearly rows begin in January.
    """
    # Whole days only: the inference has already counted out a clock change, and a
    # longer span text (2682001s) would push the advice past the cut.
    days = span / _DAY_SECONDS
    for shortest, longest, kind, calendar in _CALENDAR_LENGTHS:
        if days.is_integer() and shortest <= days <= longest:
            if calendar == "1y":
                # 1y begins in January; bin's 12mon and 4q rows need not.
                day = int((moment + _MAX_UTC_OFFSET) // _DAY_SECONDS)
                if _month_of_day(day) % 12:
                    calendar = "12mon"
            return kind, calendar
    return None


def _off_grid_advice(span, written, alternative=None):
    """The fix for off-grid rows, naming only a span that `bin` has.

    ``alternative`` is what _calendar_alternative gave for an inferred span.
    """
    if _bin_has_span(span):
        if alternative:
            return "For %s rows give span=%s, else run bin _time span=%s before stats." % (
                alternative + (written,))
        return "Run bin _time span=%s before stats, or match the span to the bin." % written
    near = _nearest_bin_span(span)
    if near is None:
        return "Bin _time before stats to whole seconds or a span dividing 1s; match the span to it."
    # The span in the search has no bin to match, so both places take the new
    # one. It is never cut, as it is there to be copied; at 17 characters at
    # most the warning still fits under 256 with everything else cut.
    near = span_text(near)
    return "Run bin _time span=%s before stats; use span=%s here." % (near, near)


def off_grid_message(pair, count, span, inferred):
    """The warning for rows that are not on the span's grid, under 256 characters.

    splunkd cuts a message there and the advice is last, so what varies is
    bounded and the count is the first thing dropped when it would not fit.
    """
    if isinstance(span, CalendarSpan):
        return (
            "fillcontinuous: the real row at _time %s does not begin a %s bucket in this "
            "search's time zone%s, so filled rows miss it. Run bin _time span=%s before "
            "stats, in this time zone."
            % (edge_time_text(pair[0]), span.text,
               # Times, not rows: several series can share one.
               " (%d such times)" % count if count > 1 else "", span.text))
    earlier, later = (shown(_format_time(moment)) for moment in pair)
    text_span = "span=%s%s" % (span_text(span), " (inferred)" if inferred else "")
    # Only a span the person never typed: they may have meant 31d itself.
    alternative = _calendar_alternative(span, pair[0]) if inferred else None
    advice = _off_grid_advice(span, span_text(span), alternative)
    plural = "" if count == 1 else "s"

    def build(gaps):
        return (
            "fillcontinuous: real rows at _time %s and %s are not a whole number "
            "of %s apart%s, so filled rows miss them. %s"
            % (earlier, later, text_span, gaps, advice)
        )

    text = build(" (%d such gap%s)" % (count, plural))
    if len(text) >= 256:
        text = build("")
    if len(text) >= 256:
        # Hostile numbers only (an eval'd _time of 1e300 is 301 digits): the
        # start of each is kept and marked as cut, so it never reads as another
        # number, and "(inferred)" stays whole. 18 characters each fit the budget.
        earlier, later = _cut(earlier), _cut(later)
        cut_span = _cut(span_text(span))
        text_span = "span=%s%s" % (cut_span, " (inferred)" if inferred else "")
        advice = _off_grid_advice(span, cut_span, alternative)
        text = build("")
    return text


def _cut(text, size=18):
    """``text`` cut to ``size`` characters, the cut marked with "..."."""
    return text if len(text) <= size else text[:size - 3] + "..."
