# MaximumPigs fillcontinuous Add-on

App ID `fillcontinuous`. Provides the `fillcontinuous` search command, aliased
as `fillgaps`.

Fills the missing time buckets that `timechart` and `makecontinuous` cannot,
across any number of group-by fields.

## The problem

`timechart` adds the missing time buckets for you (a count shows 0 there, an
average is left empty), but only for a single split-by field, because it pivots
that field into one column per value:

```
index=web | timechart span=1h count by host
```

Add a second dimension and that stops working. The usual fallback produces a
**sparse** table — rows simply do not exist for buckets where nothing happened:

```
index=web
| bin _time span=1h
| stats count by _time, host, sourcetype
```

`makecontinuous` is the built-in for densifying a series, but it cannot help
here either. It fills along a **single dimension** and has no concept of
group-by fields, so it does not know that one timestamp should now yield one row
*per group*.

The dangerous part is that it does not complain. Given the three sparse rows
above, `| makecontinuous _time span=1h` returns:

| `_time` | host | count |
| --- | --- | --- |
| 1767225600 | web01 | 5 |
| 1767225600 | web02 | 3 |
| 1767229200 | *(none)* | *(none)* |
| 1767232800 | web01 | 7 |

It inserted **one** row for the missing hour, belonging to no host, rather than
one row for each of the two hosts — and `web02` is still missing its
1767232800 bucket entirely. Four rows where the answer is six. Chart that and
you get a phantom hostless series plus a gap that only half closed.

The other common workaround — concatenating the fields into one synthetic
series with `eval series=host.":".sourcetype` and feeding that to `timechart` —
works, but it collapses the fields into a string you then have to pull apart
again, and it runs into `timechart`'s series limits.

## The fix

```
index=web
| bin _time span=1h
| stats count by _time, host, sourcetype
| fillcontinuous span=1h by host, sourcetype
```

Every combination of time bucket and observed `host`/`sourcetype` pair now has
a row. Missing ones get `count=0`.

`fillgaps` is registered as an alias, so `| fillgaps span=1h by host, sourcetype`
does exactly the same thing.

### What counts as a series

Only combinations that appear **at least once** in the results are filled, which
matches `timechart`'s behaviour of creating a column only for values it actually
saw. A `host`/`sourcetype` pair that never occurs is not invented, so the output
does not blow up into the full cross product of every field's distinct values.

A group-by field that holds several values (for example after
`stats values(host) as host by _time`) is one series made of all its values **in
their order**. Rows with the same values in the same order are filled together,
and the filled rows carry the same multivalue. `a` then `b` and `b` then `a` are
two series; add `| eval host=mvsort(host)` before the command if you want them
treated as one.

## Syntax

```
fillcontinuous [span=<span>] [fillvalue=<string>] [marker=<field>]
               [start=<epoch>|earliest] [end=<epoch>|latest]
               [maxbuckets=<int>] [maxrows=<int>]
               [by] <field>, ...
```

| Option | Default | Meaning |
| --- | --- | --- |
| `span` | inferred | Bucket width: `us`, `ms`, `cs`, `ds`, `s`, `m` (minutes), `h`, `d`, `w`, or a calendar span with `mon`, `q` or `y` (see Months, quarters and years). From 1.1.50 a unit may stand alone and means one of it, as in `bin`: `h` is `1h`, `d` is `1d` and `mon` is `1mon`. From 1.1.51 a snap such as `1w@w1` may follow (see A span with a snap). When omitted, it is the smallest gap between buckets where every other gap is a whole multiple of it, else the most common gap (see When `span` is left out); that is never a calendar span, and rows all in one time bucket need none. A span typed in `h` or a shorter unit, or as a bare number, is a fixed length however long: `24h` is not `1d` (see How the bucket grid is built). |
| `fillvalue` | `0` | Value given to every aggregate field on a synthesised row. Over events, Splunk's own event fields are left empty instead (see Behaviour worth knowing). |
| `marker` | none | Name of a field to add, set to `1` on synthesised rows and `0` on real ones. Letters, digits, `_`, `.` and `-`, not starting with a digit. A name the results already use (an aggregate such as `count`, `_raw`), a group-by field, `_time`, `_span` or a name starting with `__mv_` (Splunk's multivalue encoding) is refused with an error rather than overwritten. |
| `start` | none | Finite epoch seconds, or the word `earliest` for the search's own earliest time (some searches have none, such as a real-time one: see Examples). Extends the grid backwards, for leading buckets with no events at all. The bucket that holds `start` is included, even when `start` is not on a bucket boundary. `d` and `w` buckets stay on local midnight, `24h` buckets on `bin`'s fixed grid, and calendar buckets begin on the 1st (see below). Other relative times such as `-24h@h` are refused with an error that shows how to convert one (see Examples), and so are `inf`, `nan` and values too large to represent, such as `1e400`. |
| `end` | none | Finite epoch seconds, or the word `latest` for the search's own latest time (some searches have none, such as a real-time one: see Examples). Extends the grid forwards, with `d` and `w` buckets on local midnight, `24h` buckets on `bin`'s fixed grid and calendar buckets on the 1st. Exclusive, like a search's latest time: a bucket that starts at `end` is not added. Must be later than `start`; an `end` equal to or before it is refused, because the range would cover no time. Rejected in the same way as `start` otherwise. |
| `maxbuckets` | `100000` | Ceiling on grid size, guarding against a mistaken span. A whole number from 1 to 100000: it can be lowered, not raised. |
| `maxrows` | `1000000` | Ceiling on rows produced, which is buckets × series. A whole number from 1 to 1000000: it can be lowered, not raised. |

### Resource limits

Output is `buckets × series`, and the series count comes from your data, so
bounding the grid alone does not bound the result: a few hundred rows spread
over a few hundred high-cardinality values amplifies into millions. The command
therefore checks the product before materialising anything, and refuses with a
message naming both factors. Rows all in one time bucket, with `span=`, `start=`
and `end=` left out, are not checked, as none is added (see When `span` is left
out).

Both ceilings are capped at their defaults and can only be lowered. On a shared
search head a limit one search can switch off is not a limit.

With `span=` given, a row whose `_time` cannot be right, such as `1e300` from
a broken event or `eval`, is more than `maxbuckets` spans from the other rows,
so the search stops at once with the bucket limit's message (from 1.1.26). From
1.1.29 that message names the earliest and latest time of the range it measured,
so the row to look for is in the message:
`Filling this range at span=86400 would need more than 100000 time buckets from 0 (1970-01-01 00:00:00 UTC) to 1e300. Widen the span or narrow the time range.`
A time is written as epoch seconds without trailing decimal zeros, followed by
its UTC date. One before year 1 or after year 9999 has no date and is rounded to six significant digits
in scientific form (`1e300`), so look for a row close to it, not for that
exact value: the row may be a little above or below it. When `start=` or `end=` is what pushes an edge past the rows, the edge is
written `start=<time>` or `end=<time>`. When the message would pass the 256
characters splunkd shows, the dates are left out first; the times go only for an
inferred span under an hour, a lowered `maxbuckets` and long fractional times.

When you leave `span` out and the rows are not binned, the span is usually the
most common gap between rows (a smallest gap of a second or less does not take
its place, see When `span` is left out), which for events that each keep their
own second (or millisecond) can be tiny. If that span needs more than the bucket limit, or its
product with the series count passes the row limit, the error says the span was
inferred and where the fix goes. From 1.1.22, for rows 0.5 seconds apart:
`fillcontinuous inferred span=500ms from the gaps between rows, which needs more than 100000 time buckets from 1767225600.5 (2026-01-01 00:00:00 UTC) to 1767312000 (2026-01-02 00:00:00 UTC). Bin the rows first, for example bin _time span=1h, or give span=.`
(The times, from 1.1.29, are the first and last row here.)
Run `bin _time span=<span>` before `stats`, or give `span=`. When `maxbuckets` has
been lowered, raising it is offered as a third fix. An inferred span of an hour or
more means the rows were binned already, so binning is not offered: the error
advises a wider `span=` or a narrower time range instead. A `span` you gave keeps
the earlier wording.

The `by` keyword is optional — `fillcontinuous span=1h host, sourcetype` is
equivalent — and field lists may be separated by commas or spaces. In `by=`, a
field name may use letters, digits, `_`, `.` and `-`; list any other name (one
with a space, say) after the options instead, in double quotes:
`fillcontinuous span=1h by "Cost Center"`. A quoted name is one field even when
it holds a comma, and it may sit in a list with others:
`fillcontinuous span=1h by "Region, Zone", host`.

From 1.1.41 a name in double quotes may hold an equals sign too: `by "a=b"`
groups by the field `a=b`, where earlier versions stopped with
`Unrecognized option`. The quotes must take in the first equals sign, and when `by` is written the name goes
after it: `a="b"`, or `"a=b"` before `by`, is read as an option. One exception: a
name whose part before its first `=` is one of the command's options (`end=x`,
say), those every Splunk Python SDK command takes included (`record=x`,
`logging_level=x`), is read as that option, in double quotes or in none.
Rename such a field around the command:

```spl
| rename "end=x" as endx | fillcontinuous span=1h by endx | rename endx as "end=x"
```

When an option is refused, the error names it and says what it accepts, with an
example: the range of a whole number, the form of an epoch time, the characters
of a field name. If several are wrong, the first is reported.

An option the command does not take is refused the same way, with the closest
option name when there is one and the options the command does take:
`fillcontinuous span=1h maxbucket=10 by host` stops with `Unrecognized option:
maxbucket=10 (did you mean maxbuckets?). fillcontinuous takes these options:
span, fillvalue, marker, start, end, maxbuckets, maxrows, by.` Every unknown
option is named in the one message, as many as fit with the list (splunkd shows
255 bytes of it; the rest are counted), and a brace in an option's name or
value is shown as typed. From 1.1.43 advice on quoting can take the place of
the list, when what is refused is a single-quoted name that holds `=` (see
Behaviour worth knowing).

The options every Splunk Python SDK command takes are checked too, and say what
they take: `show_configuration=` takes true or false, and `logging_level=` a
level such as `DEBUG`. `logging_configuration=` takes only the name of a file in
the app's `local` or `default` folder: a path, absolute or with `..`, is refused
before anything is read, so a search cannot have the command read other files on
the search head.

The SDK's `record=` option is not supported: it takes only false, and from
1.1.27 `record=true` is refused. Earlier versions accepted it, and the SDK then
saved a recording on the search head, with an archive of the search's job folder
that can hold the search's session token. The add-on does not delete those
files. Someone with access to the search head's files can: their names start
with `FillContinuousCommand-`, in
`$SPLUNK_HOME/var/run/splunklib.searchcommands/recordings/`.

### Months, quarters and years

From 1.1.33 `span` also takes the calendar spans `bin` makes: 1, 2, 3, 4, 6 or 12
with `mon`, 1, 2 or 4 with `q`, or 1 to 70 with `y` (`month`, `quarter`, `year`
and the other spellings `bin` takes work too, and from 1.1.50 each may stand
alone: `mon` or `month` is `1mon`). `bin` refuses others, such as `5mon`, `3q` or
`1.5mon`, and so does the command:
`Span '5mon' is not a calendar span Splunk's bin makes. Use 1, 2, 3, 4, 6 or 12 with mon, 1, 2 or 4 with q, or 1 to 70 with y, for example span=1mon.`

A monthly average for each host:

```spl
index=web | bin _time span=1mon | stats avg(bytes) as bytes by _time, host
| fillcontinuous span=1mon fillvalue="" by host
```

Every host gets a row for every month from the first to the last in the results.
`fillvalue=""` leaves the added months empty, as the default `0` would read as a
real average of 0; for a count, leave the option out.

Type the span. A `span` you leave out is still worked out as a fixed width from
the gaps between rows, such as 31 days for monthly rows, which does not fit the
months. If the search then warns that real rows are not a whole number of that
span apart, give the calendar span the rows were binned at. From 1.1.34 the
warning names it first where the width worked out is as long as a month (28 to
31 days), a quarter (89 to 92) or a year (365 or 366). At 31 days it ends:
`For monthly rows give span=1mon, else run bin _time span=31d before stats.`
A quarter's width gets `span=1q`. A year's gets `span=1y` for rows that begin in
January and `span=12mon` for rows that begin in another month, as `1y` begins on
1 January (see below). The `bin _time` that follows is for rows that were never
binned.

- Buckets begin at local midnight on the 1st, in the timezone the search ran in.
  Where a clock change skips that midnight the row is at `01:00`, as `bin` puts
  it (Asuncion, 1 October 2023). Where the rows carry `_span`, a filled row's is
  the length of its own month, quarter or year in seconds.
- The months follow the real rows. `bin` and `timechart` count quarters, and
  other spans of several months, from the month the search's time range begins
  in (on an All time search that gives January, April, July and October), so
  quarterly rows may be on February, May, August and November. Filled rows carry
  on from the months the real rows are on. A span in years begins on 1 January,
  while `12mon` and `4q` are counted like quarters.
- `start=` and `end=` add every bucket that overlaps the range, as `timechart`
  shows them, and never move the months the real rows are on.
- A real row that does not begin a bucket (daily rows with `span=1mon`, or months
  binned in another timezone) stays where it is, no filled row is added on the
  1st of a month that already holds a real row, and the search shows a warning:
  `fillcontinuous: the real row at _time 1767312000 (2026-01-02 00:00:00 UTC) does not begin a 1mon bucket in this search's time zone (57 such times), so filled rows miss it. Run bin _time span=1mon before stats, in this time zone.`
- A month begins at a local midnight, so there is no guessing without the
  search's timezone. When Splunk gives none, the search stops:
  `fillcontinuous span=1mon needs the search's time zone, and Splunk gave none it can read. For counts and sums, fill at span=1d, then add | bin _time span=1mon | stats sum(count) as count by _time host`
- A range that reaches outside the years Splunk's timezone data covers (for
  London, before late 1968 or after 2056) is refused too. Zones that no longer
  change their clocks, such as India or Japan, work.

## How the bucket grid is built

The grid is **anchored on the timestamps actually present in the results**.
Synthetic buckets go between consecutive observed times and, with `start=` or
`end=`, before the first or after the last. They are counted from a real row,
never from a fabricated origin. The grid assumes the real rows are a whole
number of spans apart (for a calendar span, that each begins a bucket), as they
are after `bin _time span=<span>` and `stats`.
When two of them are not, a filled row cannot line up with both, and the
command says so in a warning (see **Behaviour worth knowing**); no row is moved.

This matters more than it sounds. Splunk bins `d` and `w` spans (and multiples
of them) in the timezone of the user running the search, not the server's, so the
day containing a daylight-saving transition is 23 or 25 hours long, not 24 (the
week, 167 or 169). A grid generated by stepping 86400 seconds from a start time
would drift an hour out after that transition and stop lining up with the real
`1d` rows.

A span typed in `h` or a shorter unit, or as a bare number, is not aligned to
local time, however long it is. `bin` and `timechart` give `1h` and `12h`, and
also `24h`, `48h`, `168h` or `1440m`, buckets of exactly that length, counted
from 1 January 1970 00:00 UTC (unless `bin` is given `aligntime=`). So for a
New York user `bin _time span=24h`
labels its buckets `20:00` local in summer and `19:00` in winter, where
`span=1d` labels them `00:00`.

`d` and `w` buckets are placed on the local midnight of the timezone the search
ran in, the one Splunk binned it in, which fillcontinuous reads from the search
itself. A missing day is a whole local day after the last, so it lines up with the
real rows: for a London user, filled rows around the clocks going back on 25
October 2026 are all `00:00`, and a 25-hour day gets no extra row. That holds for
buckets between real rows and for those added by `start=` and `end=`. A week of
167 or 169 hours is handled in the same way. Spans under a day step exactly their
length, and a span of a day or more that is not a whole number of days (`36h`)
keeps the fixed-second rule below. Rows that were binned in
another timezone, such as a summary index written by a search in UTC and read by
a London user, show it: two of them a whole number of 24-hour days apart across
the change. Then the filled rows are stepped in fixed seconds, so they stay on
the same UTC midnight as the real ones. When every real row is on one side of the
change, or, where the change skips midnight, the last one is exactly on the
moment of the change, the results cannot show this, and buckets added past it by
`start=` or `end=` follow the search's timezone. So do those in a gap that holds
both changes of a year, when no other rows show it: the clock is back where it was
at its far end. A span typed in `h` or a shorter unit is the exception, when the
rows are on its fixed grid (below).

From 1.1.36 a day or more typed that way (`24h`, `48h`, `168h`, `1440m`,
`86400s`, `86400`) is filled where `bin` and `timechart` put it: when every real
row is a whole number of spans from 1 January 1970 00:00 UTC, the buckets added
between rows and by `start=` and `end=` step exactly that length, across clock
changes too. Earlier versions could put them an hour off.

- Rows binned at `1d` and filled with `span=24h` keep their local midnight, as
  their midnights are not on that grid where local midnight is not 00:00 UTC.
- Where local midnight is 00:00 UTC (London in winter), a `1d` row and a `24h`
  row are the same. When every real row is such a one, the results cannot show
  which `bin` made them, so the unit you typed decides: `1d` rows of a London
  winter filled with `span=24h` get added buckets at `01:00` local in summer.
  Type the span you binned at.
- A `span` you leave out names no unit, so `24h` rows that all lie on one side of
  a clock change are extended past it in local days, an hour from `bin`'s
  buckets, and a gap that holds both changes of a year is filled in them. Give
  `span=24h`.
- Rows binned with `aligntime=` on a time off that grid look like `1d` rows: when
  they all lie on one side of a change, or a gap holds both changes of a year,
  buckets past the change are placed in local days, where `bin` would keep
  stepping 24 hours.

Where the clocks change at midnight itself, filled rows still go where `bin` puts
each day's row (seen on Splunk for 2026):

- Going forward (Cairo on 24 April, Santiago on 6 September), that local midnight
  does not exist. The day's row, real or filled, is on the first moment after the
  change, `01:00`, and the days around it are on `00:00`.
- Going back over midnight (the Azores on 25 October), midnight happens twice and
  the day is on the second one.

Rows you keep at `01:00` every day, such as a report that runs at that hour, are
filled at `01:00` around a skipped midnight too. The other rows show it: when more
of them are at `01:00` than at `00:00`, the short day's row is not read as midnight.
A row on the short day alone cannot show it, and is read as midnight.

That holds from 1.1.25. Earlier versions could put the days filled next to a real
row on the skipped midnight's day at `01:00` too, and filled a day with two
midnights at the first one, an hour early.

From 1.1.24 a `span` you leave out allows for the clock change too. A gap that is
23 or 25 hours in seconds and a day on the search's local clock counts as one
day (167 or 169 hours as one week), so daily rows around a change give `1d` and
weekly rows `1w`. Earlier versions could take the odd length as the span and add
rows for days that do not exist. Rows binned with `bin _time span=23h` are
still read as `23h` in the usual case, but two rows alone, 23 hours apart across
a change, are read as one day: give `span=23h` if that is the bin. Without a
timezone from Splunk, a gap off whole days by a clock change's length is counted
in days only when it is the one such gap in its direction (short or long), so
two rows 23 hours apart are then read as one day wherever they fall. Rows binned
in another timezone with its own clock changes, such as New York days read by a
London user, are not corrected: give `span=` for those.

For day and week spans, when Splunk gives no timezone for the search, or a bucket
falls outside the years its list of clock changes covers, the older rule applies
instead (a calendar span is refused): a gap is
counted by rounding to a whole number of spans, so a 25-hour day still gets no
extra row, but in a gap of several missing days the results do not show on which
day the clocks changed. Each filled row is then placed from the nearer real row
(the middle one from the later), so some may be an hour from local midnight, and
buckets added by `start=` and `end=` step a fixed 86400 seconds (`bin`'s own
grid for rows binned at `24h`). A search with
no daylight saving is unaffected either way. A note is written to the command's
`search.log`; nothing is shown in Splunk Web.

### A span with a snap

From 1.1.51 `span` takes a snap after an `@`, as `bin` and `timechart` do:
`1w@w1` is weeks that begin on Monday. The command checks the snap and places
no row by it. Added buckets are counted from the real rows, as for any span, so
**the real rows decide the weekday**. Give `span=1w@w1` to `bin` and to this
command. Rows binned with `span=1w` that begin on another day stay on that day
when they are filled with `span=1w@w1`, and no warning says so.

- A span typed in `w`, `week` or `weeks` takes `@w0` (Sunday) to `@w6` (Saturday), and `@w`, `@week` or
  `@w7`, which are Sunday too.
- Any other span takes `@w0` to `@w7` or a unit of a second or more (`s`, `m`,
  `h`, `d`, `w`, `mon`, `q`, `y` and their longer spellings), as in `1d@d`,
  `1mon@mon` or `1q@q`. `12h@d` and `24h@d` are fixed lengths, as `12h` and `24h`
  are: `24h@d` is not a local day.
- Write the snap in lower case. An offset (`1w@w1+6h`), an empty snap and any
  other text are refused, and so is a weeks' snap that names no weekday (`1w@mon`,
  `1w@d`, `1w@W1`, `1w@week1`). `bin` runs these and ignores the snap without a
  word, so the weeks need not begin on the day meant. The search stops, for
  example with
  `Could not read span '1w@mon'. After the @, a span in weeks takes w or a day from w0 (Sunday) to w6 (Saturday), with no offset. Or give the span without the @ part.`

### When `span` is left out

The span is worked out from the gaps between the distinct times in the results,
counted in whole days across a clock change as above. From 1.1.35 it is the
smallest gap when every other gap is a whole multiple of it, else the most
common gap, as in earlier versions. So rows binned at 1h on hours 0, 2, 4, 5,
7, 10, 12 and 13 give `1h`, although they are mostly two hours apart, and daily
rows on days 0, 1, 3, 5 and 7 give `1d`. Earlier versions read `2h` and `2d`
there, and left those gaps open. A gap counted as whole days may be a multiple
in plain seconds instead, as 25 hours are of `50m`.

The smallest gap takes the place of the most common one only when

- it is more than a second, as events timed to the whole second often include
  two a second apart, which divides every other gap;
- filling from the first row to the last at that width takes no more than 100
  buckets for each distinct time, so that one job that ran twice a minute apart
  does not turn daily rows into minutes;
- the result then fits `maxbuckets` and `maxrows`, with `start=` and `end=`
  counted in.

Otherwise the most common gap is used, and the warning about rows that are not a
whole number of spans apart (below) may then name a wider span than the one the
rows were binned at: give `span=`. Give it too for rows binned at a second or
less with gaps in them, and for rows whose gaps never include the bin itself,
such as 1h bins that are only ever two or three hours apart: the results cannot
show the bin.

Rows that are all in one time bucket (one time, or times less than a
microsecond apart, as far as the stored `_time` can show it: at today's dates
0.9 microseconds can read as a whole one) need no span to be complete, as every
series already has its row there.
From 1.1.38, with `span=` left out and no `start=` or `end=`, they come back
with their values unchanged and no row added, `marker` set to `0` on each row
with a numeric `_time`, and this info message:
`fillcontinuous added no rows: all rows with a numeric _time are in one time bucket, so no span could be worked out. To add buckets before or after it, give span= with start= or end=.`
Neither `maxbuckets` nor `maxrows` refuses them, as nothing is added. Earlier
versions stopped with an error when the rows were all at one time. `start=` or
`end=` asks for buckets beyond the data, so the span is still needed there, and
without it the search stops with `Cannot infer a span from a single time
bucket`. A `start=earliest` or `end=latest` that has no time to read (an All
time or real-time search, or a `where` clause that leaves the time out, see
Examples) counts as not given. When neither `start` nor `end` is then in force,
the rows come back, and the message ends
`start= or end= in epoch seconds.`

## Examples

Flag which rows were manufactured, inferring the span:

```
index=web
| bin _time span=5m
| stats sum(bytes) as bytes by _time, host, status
| fillcontinuous marker=was_filled by host, status
```

Cover the whole search window, including leading and trailing buckets in which
nothing at all was logged:

```
index=web earliest=-24h@h latest=@h
| bin _time span=1h
| stats count by _time, host, sourcetype
| fillcontinuous span=1h start=earliest end=latest by host, sourcetype
```

Except in a real-time search (below), `start=earliest` and `end=latest` take
the window the search ran over: the time picker's range, or an `earliest=` and
`latest=` written in the search itself, as here (for `tstats` and `mstats` see
below). Every series gets the same
buckets that `timechart span=1h` shows for that window: `end` is exclusive,
like `latest`, and the bucket that holds an unaligned `start` is included.
Either keyword can be mixed with epoch seconds (`start=earliest
end=1767312000`), and the words are not case sensitive. `start=latest` and
`end=earliest` are refused.

`tstats` and `mstats` can take their times in the `where` clause, and a time
written there replaces the time picker's whole range. Give both `earliest=` and
`latest=` there:

```
| tstats count where index=web earliest=-24h@h latest=@h by _time span=1h, host
| fillcontinuous span=1h start=earliest end=latest by host
```

With only one of the two in the `where` clause, the search has no time for the
other. With only `earliest=` there, Splunk gives the latest time as 2147483647
(19 January 2038), and from 1.1.47 `end=latest` reads that as no latest time: it
ends at the last bucket with data, and the search shows
`fillcontinuous end=latest: the search has no latest time, so filling ends at the last bucket with data. To fill further on, give the search a latest time (for tstats or mstats, latest= in the where clause).`
Earlier versions took it for a date and filled up to 19 January 2038, or stopped
on the bucket or row limit. With only `latest=` there, `start=earliest` begins at
the first bucket with data. A search that really is set to end at 2147483647
looks the same to the command and also ends at the data; `end=2147483647` typed
as a number is still taken as that date.

A real-time search gives the command no earliest or latest time, although it has
a window: once it is stopped, `start=earliest` begins at the first bucket with
data, `end=latest` ends at the last one, and an info message says so.

A search over All time has no earliest or latest time, so there is nothing to fill
out to: `start=earliest` then begins at the first bucket with data, and
`end=latest` ends at the last one, and the search ends with an info message saying
which. A search with an earliest time and no latest time, such as `tstats` with
only `earliest=` in its `where` clause, falls back on `end` only.
The bucket and row limits apply to the window as they do to any other range.

Epoch seconds are still accepted, for a window the search does not have:

```
index=web earliest=1767225600 latest=1767312000
| bin _time span=1h
| stats count by _time, host, sourcetype
| fillcontinuous span=1h start=1767225600 end=1767312000 by host, sourcetype
```

Any other relative time, such as `-24h@h` typed into `start=`, is refused,
because the command cannot resolve it. A subsearch can turn one into epoch
seconds, and the error message shows this form:

```
index=web
| bin _time span=1h
| stats count by _time, host
| fillcontinuous span=1h [| makeresults | eval start=relative_time(now(), "-24h@h") | return start] by host
```

`start=[...]` does not work; the subsearch is placed where the option would be,
and `return start` writes `start=<epoch>` itself. Use `end` in the same way.

Fill with something other than zero, for a gauge where zero would be a lie:

```
index=web
| bin _time span=1h
| stats avg(cpu_percent) as cpu by _time, host
| fillcontinuous span=1h fillvalue="N/A" by host
```

A gap in a CPU reading means "not measured", not "zero", so the filled rows say
so. `fillvalue` writes the literal text you give it, so `fillvalue="null"`
produces the four characters `null` rather than an actual null — use `""` if you
want the field genuinely empty, with no value at all (`isnull` is true). From
1.1.31 spaces at either end of the text are kept, so `fillvalue=" - "` writes
them too.

## Behaviour worth knowing

- **Rows are added when the search finishes, not in previews.** While a search
  is still running, the preview on Splunk Web's search page shows the results
  without the added rows and without the `marker` column. That is not a fault,
  so let the search finish before you judge the result.
- **A real-time search shows no added rows while it runs**, on the search page
  or in a dashboard panel. It does not finish by itself, and Splunk leaves this
  command out of its previews (seen on Splunk Enterprise 10.6.1, also with
  `run_in_preview = true` in `commands.conf`). Once you stop the search, the
  added rows and the `marker` column are there. For a dashboard panel that shows
  them, use an ordinary time range, such as the last 5 minutes, and give the
  panel a refresh interval.
- **`start=earliest` and `end=latest` fill nothing outside the data where the
  search has no time to give them.** That is so on an All time or real-time
  search, and for the side a `tstats` or `mstats` `where` clause leaves out when
  it gives only `earliest=` or only `latest=` (see Examples). The bound falls
  back to the first or last bucket with data, and an info message says so. To
  fill the edges, give the search that time (in the `where` clause, for such a
  `tstats` or `mstats` search), use a time range that is not real-time, or give
  epoch seconds.
- **`end` must be later than `start`.** From 1.1.13 an `end` that equals or
  precedes `start` stops the search with an error, because the range covers no
  time. Earlier versions accepted it and added rows for a range nobody asked for;
  a search that relied on that now needs its two values swapped or one removed.
- **`end` is exclusive and `start` includes its bucket.** The command adds every
  bucket that overlaps `[start, end)`, labelled by its start as `bin` does. From
  1.1.12 a search that uses these options therefore changes by one row at each edge
  against earlier versions: one row fewer at the end when `end` falls on a bucket
  boundary, and one more at the start when `start` does not. Without a time zone
  the day fallback steps in fixed 86400-second buckets, so a `start` on a local
  midnight that sits off that grid also gets the bucket before it.
- **Rows that are not a whole number of spans apart get a warning.** From 1.1.21,
  when the real rows are not on the span's grid, the search shows one warning
  naming the span, the first two real rows that are off it and how many such gaps
  there are, and the rows come out exactly as before:
  `fillcontinuous: real rows at _time 1767225600 and 1767231000 are not a whole number of span=1h apart (1 such gap), so filled rows miss them. Run bin _time span=1h before stats, or match the span to the bin.`
  Two things cause it: `stats count by _time, host` with no `bin` first (each
  event keeps its own second, so with no `span` the command infers one, and the
  warning says `(inferred)`), and a `span` that is not the one the data was binned
  at. Real rows closer together than the span are off the grid too. The fix is
  `bin _time span=<span>` before `stats`, or a `span` that matches the bin. From
  1.1.34, when you left `span` out and the inferred one is as long as a month,
  quarter or year, the warning names that calendar span first (see Months,
  quarters and years). From 1.1.36 a span typed in `h` or a shorter unit is never
  written in `d` or `w` (`24h` stays `24h`, as `bin _time span=1d` makes other
  buckets). A weekday snap stays on a span the warning writes in `d` or `w`, so
  following `Run bin _time span=1w@w1 before stats` keeps the weeks on Monday.
  The span is written the way `bin` reads it (`1h`, `90m`, `2156s`, `250ms`, and
  `100us` for a span that is a whole number of microseconds but not of
  milliseconds, which an inferred span from rows with microsecond timestamps can
  be; `bin` refuses a decimal such as `0.0001s`). `bin` takes a part
  of a second only when it divides a second evenly (`250ms`, `400us`; not
  `1500ms` or `3ms`), nor a fraction over a second, and stops with an error for
  the rest. From 1.1.23, for such a span the warning names one `bin`
  does run, to use in both places: `Run bin _time span=2ms before stats; use span=2ms here.`
  Under a second it is the next wider span that divides a second, in whole
  milliseconds from `1ms` up (`2ms` for `1500us`, `4ms` for `3ms`, `1s` for
  `600ms`) and whole microseconds below that. Over a second it is the nearest
  whole second (`2156s` for an inferred `2156123457us`, `2s` for `1500ms`).
  With a
  span of a day or more, a gap of 23 or 25 hours (167 or 169 for a week) across a
  clock change is on the grid, so a London user's daily rows do not warn. When the
  search's timezone is known, two rows 23 hours apart at `span=1d` in a zone with
  no clock change that day are warned about. The limit: a span **finer** than the
  bin (hourly rows at `span=30m`) is not detected, because every gap is still a
  whole number of spans and the rows look the same as 30-minute data with buckets
  missing, as in the three-row example at the top of this README. The warning
  is not shown when the search stops on an error. With a calendar span the
  warning names the first real row that does not begin a bucket (see Months,
  quarters and years).
- **Rows without a numeric `_time` are passed through unchanged**, not dropped,
  after the other rows, so nothing is silently lost. One warning counts them. When
  no row has a numeric `_time`, nothing is filled and the warning begins
  `fillcontinuous added no rows:`. The rest of it names the fix:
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
- **Duplicate rows are preserved.** The command never deduplicates real data; it
  only adds rows where a `(series, bucket)` pair is absent.
- **Spaces and empty values come back as they arrived.** From 1.1.31 a value keeps
  the spaces and tabs at its start and end, an empty string stays an empty string
  and an absent field stays absent. Earlier versions could trim those spaces,
  and returned an empty string as an absent field. From 1.1.46 a NUL character
  (as in a decoded `%00`) is kept too: before, where Splunk runs the command on
  Python 3.9, one stopped the search with `line contains NUL`. Two things are not
  kept. Splunk turns a carriage return followed by a line feed, inside a value,
  into a line feed. And Splunk cuts a multivalue field at a NUL: the value that
  holds it and the values after it are lost, so a field whose first value holds
  one comes back with no value. To keep them all, join the values before the
  command with a character that is in none of them, and split them after it:
  `| eval m=mvjoin(m, "|") | fillcontinuous span=1h by host | eval m=split(m, "|")`.
  A field that was only an empty string comes back absent from that `split`.
- **Group-by values that look alike are separate series.** `a`, ` a` and `a ` are
  three, and each filled row carries its own series' value exactly. An empty
  string and an absent value are two more: before 1.1.31 those two were one
  series, so a search that has both can now return more rows, and they count
  towards `maxrows`. To make such values one series, change them before
  `stats`: `| eval host=trim(host)` removes the spaces and tabs, and
  `| eval host=coalesce(host, "")` turns an absent value into an empty string
  (`stats ... by host` drops a row whose `host` is absent and keeps an empty one).
- **A quoted group-by name that holds a comma is one field.** From 1.1.18
  `by "Region, Zone"` groups by the single field `Region, Zone`; 1.1.17 split it
  at the comma and refused both halves, and earlier versions merged every series
  and filled the real field with 0. A comma outside the quotes still separates
  names, so `by "Cost Center", host` is two fields. A name in double quotes that
  holds an equals sign is one field too, with one exception (see Syntax). Only double
  quotes group a name: single quotes are part of it. Splunk keeps them on the
  arguments, so `by 'Cost Center'` is read as the two names `'Cost` and
  `Center'`, which no row has. From 1.1.19 that refusal says so, with the name to
  type instead
  (`Single quotes do not group a name. Use double quotes: by "Cost Center".`),
  in place of the spelling advice. A single-quoted name that holds an equals
  sign is read as an option and refused, and from 1.1.43 the message says how to
  type it: `by 'a=b'` stops with `Unrecognized option: 'a=b'. Single quotes do
  not group a name. Use double quotes: by "a=b".` When the part before the
  first `=` is an option's name (`by 'end=x'`), the advice is to rename the
  field around the command (see Syntax). Otherwise, with a space or a comma in
  the name too, Splunk hands the command pieces of it, and the example is the
  general `by "Cost Center"`; a later piece that begins with an option's name
  and `=` (`'x end=y'`) is read as that option instead. With several such names,
  the advice is about the first. The list of options is still shown when the
  name stands before `by`, when another unknown option is refused with it, or
  for a `=` in a later word, with no quote of its own, after a single quote that is
  never closed.
- **A group-by field that no row has is refused.** From 1.1.17 `by hots` (or
  `by Host`) over results whose field is `host` stops the search with an error
  that names the field and, when one is close, the real one
  (`hots (did you mean host?)`). Every such field is named in the one message;
  when one has no close match, the error lists the fields the rows do have. A
  name that holds a comma, a space or an equals sign is shown in double quotes,
  as it has to be typed (`"Region, Zon" (did you mean "Region, Zone"?)`).
  Earlier versions ran, merged every series into one and filled the real `host`
  column with the fill value; a search that relied on that now needs its field
  name corrected. Only rows with a numeric `_time` count, as they are the rows
  that are filled, and input with none is passed through as before.
- **It works straight on events**, for example after only `bin`. Splunk can
  leave a field of the events, such as `host` or one it extracts, off the rows
  when no command in the search asks for it, so from 1.1.37 this command asks
  for `_time` and its group-by fields. From 1.1.17 to 1.1.36,
  `... | bin _time span=5m | fillcontinuous span=5m by component | tail 1`
  could fail, refusing `component` as a field no row has, because no other
  command named it. Over events, the errors above can name only fields Splunk
  passed on (a suggestion, the list, or the name to put in double quotes), so a
  misspelt name may get no suggestion there.
- **Rows added between events leave Splunk's own event fields empty.** From
  1.1.39, when the input is events, an added row has no value in `host`, `index`,
  `source`, `sourcetype`, `splunk_server`, `splunk_server_group`, `linecount`,
  `punct`, `eventtype`, `tag`, `timestartpos`, `timeendpos`, a `tag::` field, or
  the eight `date_*` fields Splunk sets (`date_hour`, `date_mday`,
  `date_minute`, `date_month`, `date_second`, `date_wday`, `date_year` and
  `date_zone`; a field of your own such as `date_of_birth` is not one of them).
  A field you group by still carries its series' value. So
  `| stats count by source` skips the added rows, where earlier versions
  counted them under a source called `0`. `fillvalue=` does not change this: to
  put a value there, follow the command with `| fillnull value=0 source`, naming
  the fields you want. Other fields, such as one extracted from the event's text
  or made by `eval`, get the fill value.
- **Events are told from results by their hidden fields**: `_raw`, `_cd`,
  `_indextime`, `_bkt`, `_serial`, `_si` and `_sourcetype`. When any row with a
  numeric `_time` has one of them, the event fields are left empty on every added
  row, also where `append` mixes events with results. `stats`, and `table` with
  the fields named, leave the hidden fields off, so after
  `stats dc(source) as source by _time, host`, or after
  `table _time source host`, added rows get the fill value in `source`. So do
  they once all seven are removed with `fields -`. Rows that still carry a hidden
  field count as events: `table *` and `table _time *` keep them all, and
  `stats values(_raw) as _raw` carries `_raw` on.
- **`_time` in the group-by list is ignored, with a warning.** `by _time, host`
  groups by `host` alone, wherever `_time` stands in the list, because `_time` is
  always the bucket axis. Grouping by it as well would make every row its own
  series, and each filled row would repeat a real row's time with zeros instead of
  closing a gap. The result is the same as for `by host`, and the search shows:
  `fillcontinuous ignored _time in the group-by list; it is always the bucket axis.`
  This is what happens when the by list of a `stats count by _time, host` is
  copied into the command.
- **A group-by field that is absent on some real rows stays absent** on the
  synthesised ones for that series, rather than being invented as an empty string.
  A series whose value is an empty string gets the empty string.
- **Aggregate fields are collected across all rows**, so a field that only
  appears on some rows is still given the fill value on every added row and the
  columns stay consistent. A real row that lacks it is not given one. Over
  events, Splunk's own event fields are the exception (above).
- **`_span` is carried through** with the span in seconds when the input had it
  (for a calendar span, the length of that row's own bucket).
  Other internal (`_`-prefixed) fields are omitted from synthesised rows, since
  there is no meaningful zero for them. Real rows always keep every field they
  arrived with, including `_raw` and other `_` fields, even when a synthesised
  row is the first one written.
- **An added row writes `_time` as the real rows do** (from 1.1.48). After
  `bin _time span=250ms`, Splunk writes every time with three decimals, a whole
  second as `1767225600.000`, and `stats ... by _time` and `xyseries` group by
  that text. An added row takes the `_time` text of the first real row at the same
  time, whatever its series. At a time with no real row it has as many decimals as
  the real rows written as plain numbers all have (at most six), and more only
  where the time needs them; when they differ in this, it has no trailing zeros,
  as in `1767225600.25`. A real row's `_time` is never changed, so one time that
  the input already writes two ways (two searches appended) stays two groups.
  Before 1.1.48 an added row's decimals never ended in zero, so after
  `bin _time span=250ms`, or beside rows written `1767225600.000`, a later
  `stats ... by _time` or `xyseries` could give two rows for one time, each
  holding only some of the series.
- **Output is ordered by `_time`, then by the group-by values** as text, field by
  field, which is the order `stats by _time, ...` gives them: `10` comes before
  `2`, and upper case before lower case. Of two series that differ only in one
  having no value where the other has an empty string, the one with no value
  comes first. For numbers in numeric order, add
  `| sort 0 _time num(<field>)` after the command.

## App icon

The app ships its own icon in `static/`: a clock, from the MaximumPigs brand set,
instead of Splunk's grey "App" placeholder. The four files carry Splunk's required
names and sizes: `appIcon.png` and `appIconAlt.png` at 36x36, `appIcon_2x.png` and
`appIconAlt_2x.png` at 72x72. They are opaque square tiles.

The app has no pages (`is_visible = false`), so Splunk Web draws the icon nowhere:
the Apps menu and the home page's app list show only apps with pages, and
**Manage apps** shows no icon for any app (seen on Splunk Enterprise 10.6.1).
Splunk still serves the files, at
`/splunkd/__raw/servicesNS/<user>/fillcontinuous/static/appIcon.png`, so they
are in place should the app gain a page. To change the icon, replace the files
with the brand set's files of the same names. There is no `appLogo.png`:
a square tile does not fit the 160x40 banner.

## Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
  9.3 is the floor because it is where Python 3.9 became the default
  interpreter. Splunk 9.0 to 9.2 default to Python 3.7, and `python.required`
  is only read from 10.2 onward, so those versions would run this on an
  interpreter it has never been tested against. The shipped code and the
  vendored splunklib do *parse* on 3.7, but parsing is not running.
- Runs on Python 3.9 (Splunk's LTS runtime, and the fallback on 10.2+) and on
  Python 3.13 (the opt-in runtime from 10.2). `commands.conf` declares both
  `python.version = python3` for 10.0/10.1 and `python.required = 3.9, 3.13` for
  10.2 and later.
- Bundles splunklib from splunk-sdk 3.0.0 in `lib/`, with the `ai/` subpackage
  removed. That subpackage is the only reason the SDK declares
  `requires_python >= 3.13` — it is the sole part using `match` statements — and
  a search command never imports it. Dropping it keeps the app working on the
  3.9 LTS runtime while still shipping a current SDK.
  The SDK's package metadata ships beside it as
  `lib/splunk_sdk-3.0.0.dist-info/` (`METADATA` and the licence, as published):
  the SDK reads it for its version whenever it makes a request to splunkd, and
  AppInspect reads it to identify the SDK. The command itself makes no such
  request.

## AppInspect

Passes `splunk-appinspect inspect` over the **full check set** (no tag filter),
which is what the Splunkbase upload is held to, with **0 failures, 0 errors and
no manual checks**, and three warnings. All three are deliberate:

- `check_for_python_script_existence` is a generic notice that Python files
  should work on Python 2 and 3 for Splunk 8.0. The app targets Splunk 9.3 and
  later, where Python 3 is the only runtime it supports.
- `check_for_updates_disabled` advises setting `check_for_updates = false` for
  apps that are not on Splunkbase. This one is, and Splunkbase rejects an upload
  that disables it, so the setting is left out on purpose (see the comment in
  `default/app.conf`).
- `check_python_sdk_version` is informational: it reports that the Splunk SDK
  for Python 3.0.0 was detected, found through the bundled metadata above, and
  says "No action required at this time".

## Installation

Install the `.spl` through **Apps → Manage Apps → Install app from file**, or
unpack it into `$SPLUNK_HOME/etc/apps/` and restart. The command is exported
system-wide, so it is usable from any app.

### Permissions

Every role can read the command and run it. Only `admin` and `sc_admin` can
change, re-permission or unexport it, or create objects in the app: other
roles, `power` included, see the command stanzas as read-only.

## Author

[MaximumPigs](https://github.com/maximumpigs)

Licensed under Apache 2.0. See [LICENSE](LICENSE).
