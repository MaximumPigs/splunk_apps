# fillcontinuous - Splunkbase listing

Copy each section below into the matching field on the Splunkbase upload form.
See ../README.md for the field mapping and why this lives outside apps/.

## Two rules for editing this file

**ASCII only.** No characters above U+007F. Use "-" not an em dash, and
straight quotes. This text is pasted into a third-party web form, so it
survives at least one encoding round-trip outside our control.

**Mind the character limits.** The submission form caps SUMMARY at 3000
characters and SHORT DESCRIPTION at 380 - the summary is the longer of the two,
which is the opposite of what the names suggest. The headings of those two
sections state the limits.

**Markdown in the long fields only.** APP NAME is a short plain-text field;
markup there would appear literally. DETAILS, INSTALLATION and TROUBLESHOOTING
take Markdown. SUMMARY and SHORT DESCRIPTION are kept to plain prose, since it
is not confirmed whether those two render Markdown.

**Each field has a job.** Summary explains the purpose and the problem, and
becomes its own tab. Short description sits beside the title and on the app
card, so it has to stand alone. Details carries the syntax, options and
examples. Some overlap between summary and details is expected, since a reader
may land on either tab first.

The "Form guidance" line under each heading is Splunkbase's own description of
that field, kept so the next person editing does not have to go and find it.
Everything below the dashed rule is the content to paste.

Keep angle brackets inside fenced code blocks, where they are literal. In
prose, wrap them in backticks so no renderer mistakes them for a tag.

Tag search examples as ```spl - the listing page highlights it. Every code
block here is SPL; if you add a shell snippet, leave it untagged, since only
spl is confirmed supported and an unrecognised tag is a risk for no benefit.

Last reviewed against app version 1.1.51.


===============================================================================
APP NAME  (plain text)
===============================================================================

MaximumPigs fillcontinuous Add-on

This exact string must also appear as [ui] label in default/app.conf and as
info.title in app.manifest. Splunkbase requires the listing name to correspond
to the label shown in the Splunk user interface.

It follows the required Splunkbase pattern:

    (Company | Brand | Author) [solution name] (App | Add-on | Connector)

so the author comes first, and the Add-on suffix is mandatory. "Add-on" rather
than "App" because this ships no views. No "for [technology]" suffix, since
that form is only for interoperating with a third-party product.

This is the display name, not the app ID. The ID and directory stay
"fillcontinuous".


===============================================================================
SUMMARY  (plain text, max 3000 characters)
===============================================================================

Form guidance: "Explain the purpose of the app and clearly indicate the problem
or situation the app addresses. Splunkbase displays this content as the Summary
tab in your app listing."

-------------------------------------------------------------------------------

fillcontinuous is a custom search command that makes sparse time-series results
complete. It adds a row for every combination of time bucket and group-by
values that is missing from your results, so every series has a value in every
bucket.

The situation it addresses is a familiar one. Splunk fills time gaps for you
only when you group by at most one field: "timechart span=1h count by host" works
because timechart pivots that one field into a column per value. The moment you
need a second dimension - host and sourcetype, service and status, index and
source - you fall back to bin plus stats, and stats simply returns nothing for a
bucket in which nothing happened.

Those absent rows are not harmless. An average taken across the result is an
average over only the buckets that happened to contain data, which is not the
average you asked for. A threshold alert quietly skips the intervals with no
events, which are frequently the intervals worth knowing about. And how a chart
renders the hole is decided by the panel's null handling rather than by your
data, so the same result can read as a gap in one place and a drop to zero in
another.

makecontinuous, the built-in command for densifying a series, does not solve
this. It fills along a single dimension and has no concept of group-by fields,
so given multi-dimensional results it inserts one valueless row per missing
bucket rather than one row per series - and it reports no error while doing so,
leaving you with a result that looks plausible and is wrong.

fillcontinuous keys on the whole set of group-by fields at once. Add it after
bin and stats, and every combination that appears in your data gets a row in
every bucket, with 0 - or a value you choose - where there was nothing. It can
also mark which rows it added, extend the grid to cover an entire search window
rather than just the range that contained events, and infer the span from the
data if you would rather not state it.

The command is registered as fillcontinuous, with fillgaps as a shorter alias.
It runs on the search head only, collects no data, and needs no configuration.


===============================================================================
SHORT DESCRIPTION  (plain text, max 380 characters)
===============================================================================

Form guidance: "Provide a short overview of your app to display near the title
of the app listing and on the app card. If left empty, Splunkbase displays your
Summary instead." Must stand alone beside the title.

-------------------------------------------------------------------------------

A custom search command that fills missing time buckets across any number of
group-by fields. Where stats alone returns nothing for a quiet bucket,
fillcontinuous adds a row with 0, so every series stays continuous from the
first bucket in your results to the last.


===============================================================================
DETAILS  (Markdown)
===============================================================================

**fillcontinuous** makes sparse time-series results dense. It adds a row for
every combination of time bucket and group-by values that is missing, so every
series has a value in every bucket.

### The problem

`timechart` adds the missing time buckets for you (a count shows 0 there, an
average is left empty), but only across a single split-by field. Add a second
dimension and you fall back to `stats`, which returns nothing at all for buckets
where nothing happened:

```spl
index=web
| bin _time span=1h
| stats count by _time, host, sourcetype
```

Those absent rows distort whatever comes next: an average is taken over only the
buckets that happened to contain data, and a chart's appearance depends on how
the panel handles missing points rather than on your data.

> **makecontinuous does not solve this.** It fills along one dimension and has
> no concept of group-by fields, so it inserts a single valueless row per
> missing bucket instead of one row per series - and it does not warn you. On
> the three sample rows under Installation, "Verifying the install", it returns
> four rows where the answer is six, including one row belonging to no host at
> all.

### The solution

```spl
index=web
| bin _time span=1h
| stats count by _time, host, sourcetype
| fillcontinuous span=1h by host, sourcetype
```

Every combination of time bucket and observed host/sourcetype pair now has a
row, with `count=0` in the ones that were missing. `fillgaps` is registered as
an alias if you prefer the shorter name.

### Syntax

```spl
fillcontinuous [span=<span>] [fillvalue=<string>] [marker=<field>]
               [start=<epoch>|earliest] [end=<epoch>|latest]
               [maxbuckets=<int>] [maxrows=<int>]
               [by] <field>, ...
```

| Option | Default | Description |
| --- | --- | --- |
| `span` | inferred | Bucket width: us, ms, cs, ds, s, m (minutes), h, d, w, or a calendar span with mon, q or y (see How it works). From 1.1.50 a unit may stand alone and means one of it, as in bin: h is 1h, d is 1d and mon is 1mon. From 1.1.51 a snap such as 1w@w1 may follow (see How it works). When omitted, it is the smallest gap between buckets where every other gap is a whole multiple of it, else the most common gap (see Things worth knowing). An inferred span is never a calendar one, and rows all in one time bucket need none. A span typed in h or a shorter unit, or as a bare number, is a fixed length however long: 24h is not 1d. |
| `fillvalue` | `0` | Value given to every aggregate field on an added row. Over events, Splunk's own event fields are left empty instead (see Things worth knowing). |
| `marker` | none | Field to add, set to 1 on added rows and 0 on real ones. Useful for auditing what the command did. Must be a new field, named with letters, digits, _, . and -, not starting with a digit: a name the results already use is refused. |
| `start`, `end` | none | Finite epoch seconds, or the words earliest (for start) and latest (for end) for the search's own time range. Extend the grid beyond the observed data, for leading or trailing buckets containing no events at all. end is exclusive, like the search's latest time, and the bucket that holds start is included, so start=earliest end=latest give the buckets timechart shows when span is the one the search binned the rows at. An All time or real-time search has no earliest or latest to read, and a tstats or mstats where clause with only one of earliest= and latest= gives only that one: where there is none, the grid begins or ends at the first or last bucket with data, and an info message says so. end must be later than start. Other relative times such as -24h@h, infinity, nan and values such as 1e400 are rejected. |
| `maxbuckets` | `100000` | Ceiling on time buckets. A whole number from 1 to 100000: can be lowered, not raised. |
| `maxrows` | `1000000` | Ceiling on rows produced, which is buckets multiplied by series. A whole number from 1 to 1000000: can be lowered, not raised. |

The `by` keyword is optional, and field lists may be separated by commas or
spaces. A field name with a space, comma or equals sign goes in double quotes
(`by "a=b"`); one that starts like an option, such as `end=x`, has to be
renamed first.

### Examples

**Flag which rows were added, letting the span be inferred**

```spl
index=web
| bin _time span=5m
| stats sum(bytes) as bytes by _time, host, status
| fillcontinuous marker=was_filled by host, status
```

**Fill with something other than zero, where zero would be a lie**

```spl
index=web
| bin _time span=1h
| stats avg(cpu_percent) as cpu by _time, host
| fillcontinuous span=1h fillvalue="N/A" by host
```

A gap in a CPU reading means "not measured", not "zero", so the filled rows say
so. `fillvalue` writes the literal text you give it, so `fillvalue="null"`
produces the four characters `null` rather than an actual null - use `""` if you
want the field genuinely empty, with no value at all. From 1.1.31 spaces at
either end of the text are kept.

**Cover the whole window, including buckets with no events at all**

```spl
index=web earliest=-24h@h latest=@h
| bin _time span=1h
| stats count by _time, host, sourcetype
| fillcontinuous span=1h start=earliest end=latest by host, sourcetype
```

start=earliest and end=latest use the window the search ran over, from the time
picker or from earliest= and latest= in the search. A real-time search gives the
command no window, and an All time search has none: there filling begins and ends
at the data, an info message says so, and epoch seconds still work.

In the where clause of tstats or mstats, give both earliest= and latest=: a time
written there replaces the picker's whole range. With only earliest= there, the
search has no latest time (Splunk gives it as 2147483647, which is 19 January
2038), so from 1.1.47 end=latest ends at the last bucket with data and the search
shows:
`fillcontinuous end=latest: the search has no latest time, so filling ends at the last bucket with data. To fill further on, give the search a latest time (for tstats or mstats, latest= in the where clause).`
Earlier versions filled up to 19 January 2038 or stopped on the bucket or row
limit.

### How it works

- **Only combinations that actually occur are filled.** A host/sourcetype pair
  that never appears is not invented, so the output does not expand into the
  full cross product of every field's values. This matches how timechart
  creates a column only for values it saw.
- **The bucket grid is anchored on the timestamps in your results.** Filled
  buckets go between consecutive observed times and, with start= or end=, before
  the first or after the last. They are counted from a real row, never from a
  fabricated origin, so real rows are never moved or duplicated. When two of
  them are not a whole number of spans apart, filled rows cannot line up with
  them and a warning says so.
- **Day and week buckets stay on local midnight across a daylight-saving
  change** (for clocks that change at midnight itself, see 1.1.25 below). Splunk
  bins d and w spans in the timezone of the user running the search, so the day
  containing a transition is 23 or 25 hours, not 24. Filled d and w buckets,
  including those added by start and end, are placed in whole local days in that timezone,
  which the command reads from the search, so they line up with the real rows
  and a 25-hour day gets no extra row. When Splunk gives no timezone, the
  command, for day and week spans, falls back to counting the gap by rounding: some filled rows (at most
  half of a run of missing days, rounded up) may then be an hour from local
  midnight. Rows binned in another timezone, such as a daily summary written in
  UTC, keep their own time of day: when they lie on both sides of the change,
  the rows filled between them are 24 hours apart, not on your local midnight.
- **A span may carry a snap**, from 1.1.51, as in `bin` and `timechart`:
  `1w@w1` is weeks that begin on Monday. The command checks the snap and places
  no row by it: added buckets are counted from the real rows, so the real rows
  decide the weekday. Give `span=1w@w1` to `bin` and to this command; rows
  binned with `span=1w` that begin on another day stay on that day, with no
  warning. A span typed in w, week or weeks takes `@w0` (Sunday) to `@w6` (Saturday), and `@w`,
  `@week` or `@w7`, which are Sunday too. Any other span takes `@w0` to `@w7` or
  a unit of a second or more (`1d@d`, `1mon@mon`, `1q@q`); `24h@d` stays 24
  hours, not a local day. Write the snap in lower case. An offset (`1w@w1+6h`),
  an empty snap and other text are refused, as is a weeks' snap that names no
  weekday (`1w@mon`): `bin` runs these and ignores the snap without a word.
- **A day typed in hours is a fixed length**, not a local day. `bin` and
  `timechart` count `24h`, `48h`, `168h`, `1440m`, `86400s` or `86400` from
  1 January 1970 00:00 UTC in every timezone. From 1.1.36 the command fills them
  there too, when every real row is on that grid; earlier versions could put
  added buckets an hour off after a clock change. Rows binned at `1d` and filled
  with `span=24h` keep their local midnight where that is not 00:00 UTC. When
  every row is at a local midnight that is also 00:00 UTC (London in winter), the
  results cannot show which bin was used, and the unit you type decides, so type
  the span you binned at. A span you leave out names no
  unit: `24h` rows all on one side of a clock change are then extended in local
  days, and a gap that holds both changes of a year is filled in them, so give
  `span=24h`. The same happens to rows binned with `aligntime=` on a time off
  that grid.
- **Months, quarters and years**, from 1.1.33: the calendar spans `bin` makes,
  which are 1, 2, 3, 4, 6 or 12 with mon, 1, 2 or 4 with q, or 1 to 70 with y.
  Any other, such as `5mon` or `3q`, is refused. Buckets begin at local midnight
  on the 1st in the search's timezone (at 01:00 where a clock change skips that
  midnight). Quarters and other spans of several months carry on from the months
  the real rows are on; a span in years begins on 1 January. Real rows that do
  not begin a bucket (daily rows, or months binned in another timezone) stay
  where they are and a warning says so. Without the search's timezone, or for a
  range outside the years Splunk's timezone data covers (for London, before late
  1968 or after 2056), the search stops with an error. A span you leave out is
  never a calendar one, so type it:

```spl
index=web | bin _time span=1mon | stats avg(bytes) as bytes by _time, host
| fillcontinuous span=1mon fillvalue="" by host
```

  `fillvalue=""` leaves empty months blank; the default 0 would read as a real
  average of 0. For a count, leave it out.
- **Output is ordered by _time, then by the group-by values** as text, field by
  field, which is the order `stats by _time, ...` gives them: `10` comes before
  `2`, and upper case before lower case. Of two series that differ only in one
  having no value where the other has an empty string, the one with no value
  comes first. For numbers in numeric order, add
  `| sort 0 _time num(<field>)` after the command.

### Things worth knowing

- An added row writes `_time` as the real rows do, so that `stats ... by _time`
  and `xyseries` after the command see one bucket, not two (from 1.1.48). It takes
  the `_time` text of the first real row at the same time. At a time with no real
  row it has as many decimals as the real rows written as plain numbers all have
  (at most six), and more only where the time needs them; when they differ, no
  trailing zeros. A real row's `_time` is never changed, so one time that the
  input already writes two ways stays two groups. Before 1.1.48, after
  `bin _time span=250ms` or beside rows written `1767225600.000`, those searches
  could give two rows for one time.
- Rows are added when the search finishes, not in previews. While a search is
  still running, the preview on Splunk Web's search page shows the results
  without the added rows and without the `marker` column. That is not a fault,
  so let the search finish before you judge the result.
- A real-time search shows no added rows while it runs, on the search page or in
  a dashboard panel. It does not finish by itself, and Splunk leaves this command
  out of its previews (seen on Splunk Enterprise 10.6.1, also with
  `run_in_preview = true` in commands.conf). Once you stop the search, the added
  rows and the `marker` column are there. For a dashboard panel that shows them,
  use an ordinary time range, such as the last 5 minutes, and give the panel a
  refresh interval.
- Rows without a usable numeric `_time` are passed through unchanged, not
  dropped, and the command tells you how many. Nothing is silently lost.
- From 1.1.21, real rows that are not a whole number of spans apart (events never
  binned, or a span that differs from the bin) get one warning with the span, the
  first two rows that are off it and the advice to run `bin _time span=<span>`
  first (with a calendar span, the first row that does not begin a bucket). Rows
  are unchanged. A span finer than the bin is not detected.
- From 1.1.34, when no span is given and the span in that warning is as long as
  a month (28 to 31 days), a quarter (89 to 92) or a year (365 or 366), the
  warning names the calendar span first: `span=1mon`, `span=1q`, and for yearly
  rows `span=1y` when they begin in January or `span=12mon` when they do not.
  `bin _time` at the fixed width is then for rows that were never binned.
- From 1.1.22, when no span is given and the span the command works out from the
  gaps between rows needs too many buckets or rows, the error says the span was
  inferred and advises running `bin _time span=1h` first, or giving `span=`.
  An inferred span of an hour or more gets the advice to give a wider `span=`
  or narrow the time range instead.
- From 1.1.22, the span in the off-grid warning is written the way `bin` reads
  it, as `100us` for rows with microsecond timestamps, not as a decimal such as
  `0.0001s`, and `span=` takes `us`.
- From 1.1.23, when `bin` has no bin of that width (`1500ms`, or a part of a
  second that does not divide one), the off-grid warning names a span it does
  run, to use both in `bin` and in `span=`: `2ms` for `1500us`, `2s` for
  `1500ms`.
- From 1.1.24, when no span is given, a day or week that a daylight-saving
  change in your timezone made shorter or longer counts as a whole one, so
  daily and weekly rows are no longer read as 23 or 25 hour buckets there. Two
  rows alone, 23 hours apart across a change, are read as one day: give
  `span=23h` if that is your bin.
- From 1.1.35, when no span is given, it is the smallest gap between rows where
  every other gap is a whole multiple of it, so hourly rows that are mostly two
  hours apart are read as `1h`, not `2h`. The smallest gap takes the place of
  the most common one only when it is more than a second, needs no more than 100
  buckets for each distinct time in the results, and fits `maxbuckets` and
  `maxrows`. Otherwise the span is the most common gap, as before, and the
  off-grid warning may then name a wider span than your bin. Give `span=` then,
  and for rows binned at a second or less that have gaps in them, or rows whose
  gaps never include the bin itself.
- From 1.1.38, rows that are all in one time bucket, with no `span`, `start` or
  `end` given, come back with their values unchanged and an INFO message that no
  rows were added (with `marker`, each row with a numeric `_time` has 0).
  Earlier versions stopped with an error. `start` or `end` asks for buckets
  beyond the data, so `span` is still needed with them. A `start=earliest` or
  `end=latest` with no time to read (All time, real-time, or left out of a
  `where` clause) counts as not given. When neither `start` nor `end` is then in
  force, the message asks for epoch seconds.
- From 1.1.25, where the clocks change at midnight itself (Egypt, Chile, the
  Azores), filled day rows are where `bin` puts that day. A real row on a day
  whose midnight was skipped (it reads 01:00) no longer pushes the days filled
  next to it to 01:00, and a day with two midnights is filled at the second, not
  an hour early at the first.
- Duplicate rows are preserved. Real data is never deduplicated; rows are only
  added where a series has no row in a bucket.
- From 1.1.17 a group-by field that no row has (a misspelling such as `by hots`,
  or the wrong case) is refused with an error that suggests the closest real
  field, or lists the fields the rows have, instead of merging every series into
  one.
- From 1.1.37 the command works straight on events, for example after only bin:
  it asks Splunk for its group-by fields, so no other command has to name them.
  Over events, that error can suggest and list only the fields Splunk passed
  on, so a misspelt name may get no suggestion there.
- From 1.1.39 rows added between events leave Splunk's own event fields empty:
  `host`, `index`, `source`, `sourcetype`, `splunk_server`,
  `splunk_server_group`, `linecount`, `punct`, `eventtype`, `tag`,
  `timestartpos`, `timeendpos`, any `tag::` field and the `date_*` fields Splunk
  sets (`date_hour`, `date_mday`, `date_minute`, `date_month`, `date_second`,
  `date_wday`, `date_year` and `date_zone`). A field you group by still carries
  its value, and other fields, such as `status` extracted from the event, get the
  fill value. So `stats count by source` no longer reports a source called 0.
  `fillvalue` does not change this; to put a value there, add
  `| fillnull value=0 source` after the command.
- Events are recognised by the hidden fields Splunk puts on them (`_raw`,
  `_cd`, `_indextime`, `_bkt`, `_serial`, `_si`, `_sourcetype`), and one such
  row is enough. After `stats`, or `table` with the fields named, which leave
  them off, or once all seven are removed with `fields -`, added rows are filled
  as results, `source` included. `table *` and `table _time *` keep the hidden
  fields, so their rows count as events, as do those of a search that carries
  `_raw` through `stats`.
- A group-by field absent from some real rows stays absent on added rows for that
  series, rather than being invented as an empty string. A series whose value is
  an empty string gets the empty string.
- From 1.1.31, values come back as they arrived: the spaces and tabs at their
  start and end are kept, an empty string stays an empty string and an absent
  field stays absent. Earlier versions could trim the spaces, and returned an empty
  string as absent. Splunk itself turns a carriage return followed by a line feed,
  inside a value, into a line feed.
- From 1.1.46 a NUL character (as in a decoded `%00`) is kept too. Before, where
  Splunk runs the command on Python 3.9, one stopped the search with
  `line contains NUL`. Splunk itself cuts a multivalue field at a NUL: the value
  that holds it and the values after it are lost. To keep them all, use
  `eval m=mvjoin(m, "|")` before the command and `eval m=split(m, "|")` after it,
  with a separator character that is in none of the values. A field that was only an empty
  string comes back absent from that `split`.
- Group-by values that differ only by such spaces are separate series, and so are
  an empty string and an absent value. Before 1.1.31 the last two were one series,
  so a search with both can now return more rows. To make such values one series,
  use `eval host=trim(host)` or `eval host=coalesce(host, "")` before
  `stats`.
- A group-by field holding several values is one series made of all its values
  in their order, so `a` then `b` and `b` then `a` are two series. Use
  `eval host=mvsort(host)` first to treat them as one.
- Aggregate fields are collected across all rows, so a field present on only
  some rows is still given the fill value on every added row and the columns
  stay consistent. A real row that lacks it is not given one. Over events,
  Splunk's own event fields are the exception (above).
- start=earliest and end=latest fill nothing outside the data where the search
  has no time to give them (All time, real-time, or the side a tstats or mstats
  where clause leaves out): that bound falls back to the first or last bucket
  with data, and an info message says so.
- Every run over rows with a numeric `_time` that does not end in an error
  reports how many rows it added, across how many buckets and series. The one
  exception is rows all in one time bucket with no `span`, where the message
  says that no rows were added and why.
- From 1.1.26, with `span=` given, a `_time` far beyond any real date (such as
  `1e300`) among other rows stops the search at once with the bucket limit's
  message.
- From 1.1.29, the bucket limit's message names the earliest and latest time of
  the range it measured, each with its UTC date (one before year 1 or after
  year 9999 has no date and is rounded to six digits, as `1e300`), and writes
  `start=` or `end=` before an edge that option set. It leaves the dates out
  first, then the times, when the message would pass the 256 characters
  splunkd shows.

### Resource limits

Output is buckets multiplied by series, and the series count comes from your
data - so a few hundred rows spread over a few hundred high-cardinality values
amplifies into millions. The command checks that product before building
anything and refuses with a message naming both factors. Both ceilings can be
lowered but never raised, so one search cannot disable the protection on a
shared search head.

### Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
- Runs on Python 3.9 and Python 3.13. Splunk 9.3 is the floor because that is
  where Python 3.9 became the default interpreter; 9.0 to 9.2 default to Python
  3.7, which this add-on is not tested against.
- Search head only. No indexer or forwarder installation, and no configuration.
- Collects no data and opens no network connections.
- Reads its own search's info file (`info.csv`) for the search's time zone and,
  with `start=earliest` or `end=latest`, its time range. It also reads a logging
  configuration file from the add-on's own `local` or `default` folder, if one
  is there (none is shipped). `logging_configuration=` can name a file in those
  two folders and nowhere else.
- Writes no files of its own. One thing can make it write: such a logging
  configuration that sends the log to a file.
- From 1.1.27 `record=true` is refused. It is a debugging option of Splunk's
  Python SDK, and earlier versions saved a recording for it, with a copy of the
  search's job folder, on the search head. Someone with access to the search
  head's files can delete them: their names start with `FillContinuousCommand-`, in
  `$SPLUNK_HOME/var/run/splunklib.searchcommands/recordings/`.


===============================================================================
INSTALLATION  (Markdown)
===============================================================================

Install the app on your search heads, using whichever method you normally use.
No indexer or forwarder installation is needed, and there is nothing to
configure afterwards.

**Restart Splunk if it asks you to, or if the command is not found** once the
app is in place.

### Verifying the install

This search needs no indexed data. It should return exactly six rows - three
time buckets across two series - with `count=0` in the three that were filled.

```spl
| makeresults count=3
| streamstats count as row
| eval _time=case(row=1,1767225600, row=2,1767225600, row=3,1767232800),
       host=case(row=1,"web01", row=2,"web02", row=3,"web01"),
       sourcetype="access",
       count=case(row=1,5, row=2,3, row=3,7)
| fields _time host sourcetype count
| fillcontinuous span=1h by host, sourcetype
```

### Upgrading

Install the new version over the old one, and restart if Splunk asks you to.
There are no saved searches, lookups or configuration to migrate.


===============================================================================
TROUBLESHOOTING  (Markdown)
===============================================================================

**"Unknown search command 'fillcontinuous'"**

The command has not been registered. Restart Splunk. On a search head cluster,
confirm the bundle reached every member. Also check the app is enabled under
Apps > Manage Apps.

**Nothing is filled; the result looks identical to the input**

If the search is still running, wait for it to finish: the preview does not
show the added rows. A real-time search shows them only once it is stopped. If
the search has finished, the span was probably inferred
larger than you expected. When you give no `span`, it is taken from the gaps
between timestamps (see "Things worth knowing" in Details), so with only two
distinct timestamps the one gap between them is the span and no bucket is
added between them: unless `start` or `end` adds buckets outside them, only
a series missing from one of the two gets a row. Pass `span` explicitly.
Also confirm the results really are sparse - if every series already has a
row in every bucket, there is nothing to add.

With only one distinct time there is no gap to take a span from. The rows come
back and a message says they are all in one time bucket: to add buckets before
or after it, give `span=` with `start=` or `end=`. `span=` alone adds nothing
there.

**"Cannot infer a span from a single time bucket"**

All the rows are in one time bucket and `start=` or `end=` asks for buckets
beyond it, which only a span can place. Give `span=`. Before 1.1.38 the command
also stopped this way without `start=` and `end=`.

**"fillcontinuous needs at least one group-by field"**

The command was run without a by clause. It fills per series, so it needs to
know which fields identify a series:

```spl
| fillcontinuous span=1h by host, sourcetype
```

When the error goes on to say that a name "was read as" an option, a field such
as `end=x` was meant: rename it before this command and group by the new name.

**"Span '5mon' is not a calendar span Splunk's bin makes"**

`bin` does not take this many months, quarters or years, so the command refuses
it too. Use 1, 2, 3, 4, 6 or 12 with mon, 1, 2 or 4 with q, or 1 to 70 with
y, in both `bin` and `span=`.

**"fillcontinuous span=1mon needs the search's time zone"**

Splunk gave the command no timezone it can read, and a month begins at a local
midnight. For counts and sums, bin by day, fill at `span=1d`, then add
`| bin _time span=1mon | stats sum(count) as count by _time, host`.

**"Could not read span '...'" or "Unknown span unit '...'"**

The span was blank, was in no form the command reads (a number, a unit, or a
number followed by a unit, then perhaps `@` and a snap), had a snap the command
does not take, or named a unit the command does not have. Valid
examples: 30s, 5m, 1h, 12h, 1d, 1w, 1w@w1, 1mon, 1q, 1y. Supported units are us, ms,
cs, ds, s, m (minutes), h, d, w, mon, q and y. From 1.1.50 a unit alone means
one of it (h is 1h).

For a snap it does not take, the message says what may follow the `@`, as in
`Could not read span '1w@mon'. After the @, a span in weeks takes w or a day from w0 (Sunday) to w6 (Saturday), with no offset. Or give the span without the @ part.`
The command adds the same rows without the `@` part, so it can be left out here.
When `bin` was given the same snap, correct it there too: `bin` ignores it
without a word, so weeks binned at `1w@mon` need not begin on a Monday, and those
binned at `1w@w1` do. Earlier versions than 1.1.51 refused every snap: with one
of those, leave the `@` part out here only.

**"Filling N bucket(s) across M series would produce X rows, over the ... limit"**

The result would be too large to build in memory. The message names both
factors so you can see which is the problem. Widen the span, narrow the time
range, or group by fewer or lower-cardinality fields - grouping by something
like an IP address at a fine span is the usual cause.

**"Filling this range at span=... would need more than N time buckets"**

The time range divided by the span is too large. This almost always means the
span is smaller than intended.

From 1.1.29 the message goes on "... time buckets from <earliest> to <latest>":
the earliest and latest time of the range it measured. Two ordinary dates mean the
range really is that long for the span. A time written as a bare number such as `1e300`,
or far from the dates you searched, is a broken row (a bad timestamp or an `eval`)
and is the one to look for; the number is rounded to six digits, so do not search
for it by equality. `start=` or `end=` before a time means that option set the
edge: check its value.

A message whose range runs to `end=2147483647` (19 January 2038) after `tstats`
or `mstats` with only `earliest=` in the `where` clause, with `end=latest`, comes
from a version before 1.1.47: upgrade, or add `latest=` to the `where` clause.

**"fillcontinuous added no rows: it passed through N row(s) with no numeric _time", or "fillcontinuous passed through N row(s) with no numeric _time"**

Some rows had no finite number in `_time`. They are passed through unchanged, after the
other rows, rather than dropped. "added no rows" means that no row had one, so
nothing was filled. The rest of the warning says which of these it is:

- **No `_time`, an empty one, or several values in it** (left out of
  `stats ... by`, renamed, removed, or `stats values(_time) as _time`). Keep
  `_time` in the `stats` by list, as in `stats count by _time, host`, and rename,
  change or remove it only after this command. A time kept under another name,
  such as a lookup's `day` column, has to be put in `_time` before this command:
  `eval _time=strptime(day, "%F")` for dates like `2026-01-31`. When the format does
  not match the text, `strptime` leaves `_time` empty, which gives this warning too:
  `fillcontinuous added no rows: it passed through 3 row(s) with no numeric _time. Each row needs one _time: keep _time in the stats by list (stats count by _time, host), rename or remove it only after this command, and check any strptime format.`
- **`_time` is text** (made by `strftime` or `convert ctime`) **or not a finite
  number.** Format it only after this command, or turn text that came from
  elsewhere back into a time with `strptime` before it. A totals row labelled in
  `_time` (`addcoltotals labelfield=_time`) is text too: add it after this
  command. When no row has a numeric `_time`, the warning is:
  `fillcontinuous added no rows: it passed through 3 row(s) with no numeric _time. It is text or not a finite number there: format _time only after this command, or turn text back into a time with strptime first.`
  When other rows have a numeric `_time`, those are filled and the warning is:
  `fillcontinuous passed through 1 row(s) with no numeric _time. It is text or not a finite number there: format _time and add totals only after this command, or turn text back into a time with strptime first.`
  From 1.1.49 any value with an underscore counts as text, such as the date
  `2026_01_02` (turn it back with `strptime(_time, "%Y_%m_%d")`) or
  `1_767_225_600`. Before, both were read as numbers, so rows added around such
  a date were at wrong times. A date in digits only is still read as epoch seconds, as the two
  cannot be told apart: `20260102` is taken for a moment on 23 August 1970 (UTC),
  and no warning calls it text. Turn it back with `strptime(_time, "%Y%m%d")`
  before this command.
- **Only some rows have no `_time`**, such as the totals row of `addcoltotals`
  or `appendpipe`. The others are filled as usual. Add totals after this command:
  `fillcontinuous passed through 1 row(s) with no numeric _time. Each row needs one _time value to be filled around: keep _time in every stats by list, add totals or change _time only after this command, and check any strptime format.`
- **Some have no `_time` and others have text.** One warning gives both counts:
  `fillcontinuous added no rows: it passed through 3 row(s) with no numeric _time: 1 without one value, 2 not a number. Keep _time in every stats by list, format it and add totals only after this command, or use strptime on text.`

`fieldformat _time=...` changes only how `_time` looks, so it can come before
this command.

**Results are correct but the chart still shows gaps**

Charting commands need the results in a particular shape. After filling, pivot
for display with `xyseries`, or concatenate the group-by fields into a single
series field for timechart-style rendering.

**The command is not available from another app**

It is exported system-wide by default, so this usually means the export was
changed locally. Check `metadata/local.meta` on the search head.

**Errors mentioning Python or the interpreter**

The app requires Python 3 and supports 3.9 and 3.13. On Splunk 10.2 and later
the platform selects the highest available. Check
`$SPLUNK_HOME/var/log/splunk/splunkd.log` for ChunkedExternProcessor errors.

Before 1.1.46, a NUL character in the results could end the search with an error
ending in `line contains NUL`. Update the app to 1.1.46 or later.

**Getting more detail**

Errors appear in the job inspector and in
`$SPLUNK_HOME/var/log/splunk/splunkd.log`. Every run over rows with a numeric
`_time` that does not end in an error writes an INFO message saying how many
rows were added, across how many buckets and series - a quick way to confirm the
command did what you expected. For rows all in one time bucket with no `span`
it says that no rows were added, and why.
