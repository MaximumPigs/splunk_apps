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

"""The fillcontinuous custom search command.

A thin splunklib wrapper: all of the gap-filling logic lives in
fillcontinuous_core, which imports nothing from splunklib so it can be unit
tested without Splunk.

Must remain valid on Python 3.9 as well as 3.13 - see python.required in
default/commands.conf. No match statements, no "X | Y" annotations.
"""

import csv
import io
import os
import sys

# The vendored SDK ships in the app's lib/ directory. Splunk does not provide
# splunklib to apps, so this path has to be set up before splunklib is imported.
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib")
)

from splunklib.searchcommands import (  # noqa: E402  (must follow the sys.path setup)
    Configuration,
    EventingCommand,
    Option,
    dispatch,
)
from splunklib.searchcommands.internals import CsvDialect  # noqa: E402

from fillcontinuous_core import (  # noqa: E402
    DEFAULT_MAX_BUCKETS,
    DEFAULT_MAX_ROWS,
    SEARCH_BOUND_KEYWORDS,
    CalendarSpan,
    FillContinuousError,
    all_time_note,
    bare_field_tokens,
    check_marker,
    check_range_order,
    csv_line,
    field_names,
    fill,
    hide_nuls,
    is_bare_file_name,
    is_realtime_sid,
    is_search_bound,
    mark_empty_values,
    no_group_field_message,
    no_time_message,
    off_grid_message,
    one_bucket_note,
    parse_field_list,
    parse_field_name,
    parse_limit,
    parse_range_bound,
    parse_span,
    parse_splunk_tz,
    quoted_equals_args,
    realtime_note,
    refused_options_message,
    restore_empty_values,
    restore_nuls,
    search_bound,
    single_quoted_equals_args,
    split_field_token,
)


@Configuration()
class FillContinuousCommand(EventingCommand):
    """Adds a row for every missing combination of time bucket and group values.

    ##Syntax

    .. code-block::
        fillcontinuous [span=<span>] [fillvalue=<string>] [marker=<field>]
                       [start=<epoch>|earliest] [end=<epoch>|latest]
                       [maxbuckets=<int>] [maxrows=<int>]
                       [by] <field>, ...

    ##Description

    `timechart` adds the missing time buckets (a count shows 0 there, an
    average is left empty) only for a single split-by field.
    `makecontinuous` fills along one dimension and knows nothing of group-by
    fields, so on the output of `stats by _time, a, b` it silently inserts a
    single valueless row per missing bucket instead of one row per series. This
    command fills those gaps keyed on the whole tuple of group-by fields.

    ##Example

    .. code-block::
        index=web | bin _time span=1h | stats count by _time, host, sourcetype
            | fillcontinuous span=1h by host, sourcetype
    """

    span = Option(
        doc="""**Syntax:** **span=***<span>*
        **Description:** Bucket width: us, ms, cs, ds, s, m for minutes, h, d, w
        (24h is a fixed length, not the local day that 1d is, as in bin),
        or a calendar span Splunk's bin makes (1, 2, 3, 4, 6 or 12 with mon, 1, 2
        or 4 with q, 1 to 70 with y). A unit alone is one of it (h is 1h). A snap
        may follow, as in 1w@w1 (weeks from Monday); the real rows decide where
        buckets begin. When
        omitted it is inferred from the gaps between buckets: the smallest one
        where every other is a whole multiple of it and it is over a second
        (within limits, see the README), else the most common one. It is never a
        calendar span. When all rows are in one time bucket and start= and end=
        are not in force, the rows come back as they are, with a message.""",
        require=False,
    )

    fillvalue = Option(
        doc="""**Syntax:** **fillvalue=***<string>*
        **Description:** Value given to every aggregate field on a synthesised
        row. Defaults to 0. Over events, Splunk's own event fields (source,
        index and the like) are left empty there unless grouped by.""",
        require=False,
        default="0",
    )

    marker = Option(
        doc="""**Syntax:** **marker=***<field>*
        **Description:** Name of a field to add, set to 1 on synthesised rows
        and 0 on real ones. Letters, digits, _, . and -, not starting with a
        digit. Must be a field the results do not already have; _time, _span
        and the group-by fields are refused.""",
        require=False,
    )

    start = Option(
        doc="""**Syntax:** **start=***<epoch>|earliest*
        **Description:** Finite epoch seconds, or the word earliest for the
        search's own earliest time (the time picker, or an earliest= in the
        search). Extends the grid backwards, for leading buckets that contain no
        events at all. The bucket that holds start is included, even when start
        is not on a bucket boundary. An All time search has no earliest, nor
        does a tstats or mstats search whose where clause has only latest=, and
        a real-time search gives the command none, so start=earliest then begins
        at the first bucket with data. Other
        relative times such as -24h@h are not accepted.""",
        require=False,
    )

    end = Option(
        doc="""**Syntax:** **end=***<epoch>|latest*
        **Description:** Finite epoch seconds, or the word latest for the
        search's own latest time. Extends the grid forwards. Exclusive, like
        the search's latest time: a bucket that starts at end is not added. Must
        be later than start. A search with no latest time, such as tstats or
        mstats with only earliest= in the where clause, has none to give, nor
        does a real-time search, so end=latest then ends at the last bucket with
        data. Other relative times such as -24h@h are not accepted.""",
        require=False,
    )

    # Both ceilings are capped at their default, so a search can lower them but
    # never raise them: parse_limit, called from prepare(), enforces it. Without
    # a maximum, maxbuckets=1000000000 would switch the protection off entirely,
    # which on a shared search head lets one search exhaust memory for everyone.
    #
    # These options (and marker, start, end, by) are taken as plain text and
    # checked in prepare() rather than by an SDK validator: a validator that
    # refuses a value makes splunklib answer only "Illegal value: name=value",
    # and writes that with str.format, so a brace in the value crashed it.
    maxbuckets = Option(
        doc="""**Syntax:** **maxbuckets=***<int>*
        **Description:** Ceiling on the number of time buckets, guarding against
        a mistaken span producing an unbounded grid. A whole number from 1 to
        100000. Defaults to, and cannot exceed, 100000.""",
        require=False,
    )

    maxrows = Option(
        doc="""**Syntax:** **maxrows=***<int>*
        **Description:** Ceiling on the rows produced, which is buckets
        multiplied by series. Guards against a high-cardinality group-by
        amplifying a small result set. A whole number from 1 to 1000000.
        Defaults to, and cannot exceed, 1000000.""",
        require=False,
    )

    by = Option(
        doc="""**Syntax:** **by=***<field-list>*
        **Description:** Comma-separated group-by fields, of letters, digits,
        _, . and -. The bare form, `fillcontinuous span=1h by host,
        sourcetype`, is equivalent and takes a quoted name, commas, spaces
        and equals signs included: `by "Region, Zone", host`. A name whose
        part before its first = is an option's name is read as that
        option.""",
        require=False,
    )

    def __init__(self):
        super(FillContinuousCommand, self).__init__()
        # transform() is called once per protocol chunk, but the bucket grid can
        # only be worked out once every row has been seen, so rows accumulate
        # here and are emitted on the final chunk.
        self._buffered = []
        self._group_fields = []
        # The parsed options. splunklib keeps the option `x` in `_x`, so those
        # below that are named so replace what was typed; the parsed span has a
        # name of its own, as it is not the text `span` holds.
        self._parsed_span = None
        self._marker = None
        self._start = None
        self._end = None
        # The bounds that asked for the search's own time and found none (All
        # time, a where clause with one time only, or a real-time search): the
        # data's range stands in, and the person is told.
        self._unbounded = []
        self._realtime = False
        self._search_bounds = []
        self._max_buckets = DEFAULT_MAX_BUCKETS
        self._max_rows = DEFAULT_MAX_ROWS
        # Options splunklib would have refused, as (kind, name, value): see
        # _protocol_v2_option_parser and refused_options_message for the kinds.
        self._refused_options = []
        # A quoted name may hold "=", which the SDK takes for name=value. Which
        # arguments were quoted so is worked out on first need, once; those the
        # parser then hands back as field names are kept for prepare().
        self._quoted_equals = None
        self._equals_fields = set()
        self._single_quoted = None

    def _protocol_v2_option_parser(self, arg):
        """Keep a wrong option away from splunklib's own refusal.

        splunklib answers an unknown name, or a value its setter refuses, with
        "Unrecognized option" / "Illegal value" and a str.format call on the
        text it typed. That says nothing of what the command takes, and a brace
        in the name or value raises inside the renderer, so the search died with
        only "exited unexpectedly". Such an argument is noted here and handed to
        the SDK as a bare word, which it takes without complaint; prepare()
        reports it, through write_error's arguments, before anything else.

        A name the command has no option for, whose first "=" was typed inside
        double quotes, is a field name ("a=b"), not a wrong option. An option's
        own name stays that option however it is quoted, so no quoting gets a
        value past the refusals below. Single quotes do not make a field name:
        such a text is refused too, noted as "single" so that the message says
        to use double quotes.
        """
        result = super(FillContinuousCommand, self)._protocol_v2_option_parser(arg)
        if len(result) == 1:
            return result
        name, value = result
        option = self.options.get(str(name))
        if option is None:
            if arg in self._quoted_equals_args():
                self._equals_fields.add(arg)
                return [arg]
            kind = "single" if arg in self._single_quoted_args() else "unknown"
            self._refused_options.append((kind, name, value))
            return [arg]
        if str(name) == "logging_configuration" and not is_bare_file_name(value):
            # splunklib takes any path here, absolute or with .., and hands the
            # file to logging's fileConfig: any search user could have it parse
            # a file anywhere on the search head, and its parse error puts the
            # file's first line (from $SPLUNK_HOME/etc/passwd, a password hash)
            # in search.log. A bare name is looked up only in the app's own
            # local/ and default/ folders, which only an admin can write.
            self._refused_options.append(("illegal", name, value))
            return [arg]
        try:
            # The SDK applies it again right after; the setters are idempotent.
            option.value = value
        except Exception:
            # Not only ValueError: a logging configuration file that does not
            # parse raises RuntimeError, KeyError and more from fileConfig, which
            # splunklib would report as a bare traceback with no message.
            self._refused_options.append(("illegal", name, value))
            return [arg]
        if str(name) == "record" and option.value:
            # splunklib's debugging switch: it saves the search's job folder,
            # whose info.csv holds the session token, under $SPLUNK_HOME on the
            # search head, nothing removes it, and the search then fails. The
            # SDK's own Boolean has read the value, so no spelling of true is
            # missed. Switched off here as well as refused: the SDK reads it
            # again after prepare(). One true value refuses the command,
            # whatever another record= says.
            option.value = False
            self._refused_options.append(("illegal", name, value))
            return [arg]
        return result

    def _quoted_equals_args(self):
        """The arguments whose first "=" was typed inside double quotes, worked out once."""
        if self._quoted_equals is None:
            searchinfo = getattr(self._metadata, "searchinfo", None)
            self._quoted_equals = quoted_equals_args(
                getattr(searchinfo, "args", None), getattr(searchinfo, "raw_args", None))
        return self._quoted_equals

    def _single_quoted_args(self):
        """The arguments that belong to a single-quoted name with "=", worked out once."""
        if self._single_quoted is None:
            searchinfo = getattr(self._metadata, "searchinfo", None)
            self._single_quoted = single_quoted_equals_args(getattr(searchinfo, "args", None))
        return self._single_quoted

    def _read_csv_records(self, ifile):
        """The SDK's records, with empty strings told apart from absent fields.

        Overrides a private method of the SDK, whose csv reader gives '' for
        both. A second read of the text, with a mark in every "" cell, says
        which was which; see fillcontinuous_core for what splunkd sends.

        Python's csv reader refuses a NUL before 3.11, so both reads see a
        stand-in for it, and the records are given their NULs back.
        """
        read = super(FillContinuousCommand, self)._read_csv_records
        sent = ifile.read()
        text = hide_nuls(sent)
        records = read(io.StringIO(text))
        marked_text = mark_empty_values(text)
        if marked_text is None:
            restored = (restore_empty_values(record, None) for record in records)
        else:
            restored = (restore_empty_values(record, marked) for record, marked
                        in zip(records, read(io.StringIO(marked_text))))
        # Only a chunk that held a NUL pays for a second pass over its records.
        if text != sent:
            restored = map(restore_nuls, restored)
        yield from restored

    def _option_names(self):
        """``(listed, unlisted)``: this command's options, then the SDK's own.

        ``record`` is in neither: a suggestion would send the person to an
        option whose only accepted value does nothing.
        """
        # splunklib copies its own options onto every subclass, so "declared in
        # this class" is not enough: one a base class also declares is the SDK's.
        bases = type(self).__mro__[1:]
        own = [
            item.name for key, item in vars(type(self)).items()
            if isinstance(item, Option) and not any(key in vars(base) for base in bases)
        ]
        return own, [name for name in self.options if name not in own and name != "record"]

    def _fail(self, message):
        """Report a fatal, user-facing error and stop.

        Goes through write_error rather than error_exit so the text can be
        passed as a format argument. splunklib renders messages with
        str.format, so text interpolated into the template - a span the user
        typed, say - would raise on any brace it contained.
        """
        self.write_error("{}", message)
        self.logger.error("fillcontinuous aborted: %s", message)
        sys.exit(1)

    def prepare(self):
        """Validate options during getinfo, before any data flows.

        Only the first wrong option is reported, in a fixed order: splunkd
        shows one error message of the search anyway.
        """
        if self._refused_options:
            listed, unlisted = self._option_names()
            self._fail(refused_options_message(self._refused_options, listed, unlisted))

        try:
            self._group_fields = self._resolve_group_fields()
        except FillContinuousError as error:
            self._fail(str(error))

        if not self._group_fields:
            # A quoted name that starts like an option (by "end=x") was read as
            # that option, so the person did type a field: say what became of it.
            self._fail(no_group_field_message(min(self._quoted_equals_args(), default=None)))

        try:
            self._marker = check_marker(
                parse_field_name("marker", self.marker), self._group_fields
            )
            if self.span is not None:
                self._parsed_span = parse_span(self.span)
            # start=earliest / end=latest are resolved on the last chunk, not
            # here: during getinfo the search's info.csv does not yet hold its
            # window (_search_et / _search_lt), and splunklib keeps what it read.
            self._search_bounds = [
                name for name, text in (("start", self.start), ("end", self.end))
                if is_search_bound(name, text)
            ]
            self._start = (None if "start" in self._search_bounds
                           else parse_range_bound("start", self.start))
            self._end = (None if "end" in self._search_bounds
                         else parse_range_bound("end", self.end))
            check_range_order(self._start, self._end)
            self._max_buckets = parse_limit(
                "maxbuckets", self.maxbuckets, DEFAULT_MAX_BUCKETS
            )
            self._max_rows = parse_limit("maxrows", self.maxrows, DEFAULT_MAX_ROWS)
        except FillContinuousError as error:
            self._fail(str(error))

        # Splunk leaves a field of the events themselves (an extracted one, or
        # host) off the rows when no command in the search asks for it. Without
        # this, such a group-by field that only this command names is refused as
        # on no row. Set here, not in @Configuration(): the names are known after
        # parsing. The SDK sends no clear_required_fields under this protocol, so
        # that the list only adds to what later commands ask for rests on the
        # live tests, which check that the other fields still arrive.
        self.configuration.required_fields = ["_time"] + self._group_fields

        # Only for the notes on start=earliest and end=latest. Read here, from
        # getinfo, as each execute chunk writes over this metadata.
        searchinfo = getattr(self._metadata, "searchinfo", None)
        self._realtime = is_realtime_sid(getattr(searchinfo, "sid", None))

    def _resolve_window(self):
        """The window to fill, as ``(start, end)`` epoch seconds or None.

        A bound given as epoch seconds was parsed in prepare(). ``earliest`` and
        ``latest`` are read from the search's info.csv now, on the last chunk:
        splunkd writes the search's window (``_search_et``, ``_search_lt``) after
        getinfo, so a read in prepare() sees an All time search whatever the
        picker says. The file is read again here, not through splunklib's
        ``search_results_info``, which keeps its getinfo-time copy. A bound the
        file has no time for falls back on the data's own range: an All time
        search has none to give, a tstats or mstats where clause with only one of
        earliest= and latest= leaves the other without one, and a real-time
        search's file holds neither (seen on 10.6.1 over windows that move).
        """
        start, end = self._start, self._end
        self._unbounded = []
        if not self._search_bounds:
            return start, end
        raw = self._read_search_window(self._search_bounds[0])
        for name in self._search_bounds:
            bound = search_bound(name, raw[name])
            if bound is None:
                self._unbounded.append(name)
            if name == "start":
                start = bound
            else:
                end = bound
        check_range_order(start, end, self._search_bounds)
        return start, end

    def _read_search_window(self, name):
        """``{"start": text, "end": text}`` from info.csv; None when a field is left out.

        Only the two window columns are kept: the row also holds the search's
        auth token, which must never reach a message, a log line or a record.
        """
        try:
            path = os.path.join(self._metadata.searchinfo.dispatch_dir, "info.csv")
            with io.open(path, "r", newline="", encoding="utf-8") as handle:
                reader = csv.reader(handle)
                header = next(reader)
                row = next(reader)
            columns = dict(zip(header, row))
            return {"start": columns.get("_search_et"), "end": columns.get("_search_lt")}
        except Exception:
            # No path, error text or file content: it could hold anything.
            self.logger.error(
                "fillcontinuous could not read the search's info file for %s=%s",
                name, SEARCH_BOUND_KEYWORDS[name],
            )
            raise FillContinuousError(
                "fillcontinuous %s=%s needs the search's time range, but the "
                "search's info file could not be read. Give epoch seconds "
                "instead, for example %s=1767225600."
                % (name, SEARCH_BOUND_KEYWORDS[name], name)
            )

    def transform(self, records):
        self._buffered.extend(records)

        # _finished is set from each chunk's metadata before transform runs. It
        # is None under the v1 protocol, which this command never uses because
        # commands.conf sets chunked = true; treat that as "go" rather than
        # silently swallowing every row.
        if getattr(self, "_finished", None) is False:
            return

        try:
            range_start, range_end = self._resolve_window()
            result = fill(
                self._buffered,
                self._group_fields,
                span=self._parsed_span,
                fillvalue=self.fillvalue,
                range_start=range_start,
                range_end=range_end,
                marker_field=self._marker,
                max_buckets=self._max_buckets,
                max_rows=self._max_rows,
                utc_offset=self._search_timezone(),
            )
        except FillContinuousError as error:
            self.write_error("{}", str(error))
            return
        finally:
            self._buffered = []

        # Placeholders are {}, not %s: splunklib renders these with str.format.
        # Said even when nothing was filled: the person asked for the search's
        # window and should know it was not available.
        note = realtime_note if self._realtime else all_time_note
        for name in self._unbounded:
            self.write_info("{}", note(name))

        if result.skipped_count:
            # No series: no row had a usable time, so nothing was filled.
            self.write_warning("{}", no_time_message(
                result.skipped_count, result.undated_count, not result.series_count))

        if result.off_grid_count:
            # Rows are unchanged; the filled ones just cannot line up with real
            # rows that are not a whole number of spans apart. `{}`, not the
            # text, is the template, as the text holds numbers from the data.
            self.write_warning("{}", off_grid_message(
                result.off_grid_pair, result.off_grid_count, result.span,
                self._parsed_span is None))

        if result.bucket_count and result.span is None:
            self.write_info("{}", one_bucket_note(bool(self._unbounded)))
        elif result.bucket_count:
            self.write_info(
                "fillcontinuous added {} row(s) across {} bucket(s) and {} series.",
                result.filled_count,
                result.bucket_count,
                result.series_count,
            )

        # splunklib fixes the output chunk's columns from the first record
        # written plus custom_fields. Synthesised rows omit internal fields such
        # as _raw, so when one sorts first every real row would silently lose
        # them. Register the union once, before the first yield.
        self._record_writer.custom_fields.update(field_names(result.records))

        # The SDK's csv writer leaves edge spaces and empty strings unquoted,
        # which splunkd strips and drops (see csv_line). Its own row function is
        # replaced, header and rows alike; the buffer and line end stay its own.
        writer = self._record_writer
        writer._writerow = lambda values: writer._buffer.write(
            csv_line(values) + CsvDialect.lineterminator)

        for record in result.records:
            yield record

    def _search_timezone(self):
        """The search user's UTC offset as a function of the epoch, or None.

        Splunk bins d and w spans in the timezone the search runs in, and
        writes it into the search's info.csv. Read from there, it needs no
        timezone database in Splunk's Python and no extra call to splunkd. When
        it is missing or not in the form this command understands the answer is
        None, and day buckets are placed from the real rows as before: the
        results are still right in any zone without daylight saving, so this is
        only logged, never shown to the person searching. A calendar span has no
        such fallback: fill() then refuses the search.

        Only ``tz`` is read: the same file holds the search's auth token.
        """
        calendar = isinstance(self._parsed_span, CalendarSpan)
        # Read for 24h too: bin does not use the zone for it, but the rows may
        # have been binned at 1d, which only the zone shows.
        if self._parsed_span is not None and not calendar and self._parsed_span < 86400:
            return None            # sub-day buckets are placed in fixed seconds
        try:
            serialised = getattr(self.search_results_info, "tz", None)
        except Exception:
            serialised = None
        utc_offset = parse_splunk_tz(serialised, calendar)
        if utc_offset is None:
            # No value, path or file content: the text could hold anything.
            self.logger.warning(
                "fillcontinuous could not read the search's timezone; %s",
                "span=%s is refused" % self._parsed_span.text if calendar else
                "day and week buckets are placed from the real rows"
            )
        return utc_offset

    def _resolve_group_fields(self):
        """Collect group-by fields from the by= option and the bare field list."""
        names = []

        def add(parts):
            for part in parts:
                part = part.strip()
                if part and part not in names:
                    names.append(part)

        for name in parse_field_list(self.by, self.options):
            add(str(name).split(","))

        tokens = list(self.fieldnames or [])
        # splunkd removes the double quotes from the arguments the SDK parses,
        # so a quoted name that holds a comma ("Region, Zone") would be split in
        # two here. Only raw_args still has the quotes. Here it says where a
        # comma separates names (the parser also reads it, for a quoted name
        # that holds "="), and only when it lines up with args word for word;
        # otherwise (None) every comma splits, as before.
        searchinfo = getattr(self._metadata, "searchinfo", None)
        raw = bare_field_tokens(
            getattr(searchinfo, "args", None),
            getattr(searchinfo, "raw_args", None),
            tokens,
            self._equals_fields,
        )
        # SPL reads better with the `by` keyword, but the SDK hands it over as
        # just another bare word, so drop a leading one.
        if tokens and tokens[0].strip().lower() == "by":
            tokens = tokens[1:]
            if raw is not None:
                raw = raw[1:]
        for position, token in enumerate(tokens):
            if raw is not None:
                add(split_field_token(raw[position]))
            else:
                add(str(token).split(","))

        # Grouping by _time would make every row its own series, and each
        # filled row would repeat a real row's time with zeros: rows that look
        # like data but close no gap. _time is always the bucket axis, so it is
        # dropped with a warning rather than refused.
        if "_time" in names:
            names.remove("_time")
            self.write_warning(
                "fillcontinuous ignored _time in the group-by list; it is always "
                "the bucket axis."
            )

        return names


dispatch(FillContinuousCommand, sys.argv, sys.stdin, sys.stdout, __name__)
