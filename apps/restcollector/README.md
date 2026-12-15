# MaximumPigs REST API Collector Add-on

App ID `restcollector`. Provides the `restcollector` modular input: it calls one
HTTPS URL on a schedule and indexes the response, one event per record.

One collector is one input. Create it under **Settings > Data inputs > REST API
collector > New**, or with a `[restcollector://<name>]` stanza in `inputs.conf`
(in another app's `local/`; this app ships no stanza and nothing runs until you
create one).

This is the first release: one URL per collector, no authentication yet, no
paging, no retries. See "Out of scope" for what the app will not do at all.

## Settings

Every setting is checked when the input is saved, with a message that names the
setting, and again on every run (a stanza edited by hand skips the first check).
The form under **Settings > Data inputs** shows each setting's name in brackets
beside its label, so a message such as `request_timeout: must be a whole number
of seconds from 1 to 300` points at the field to correct.

| Setting | Default | Meaning |
| --- | --- | --- |
| `collect_url` | (required) | The URL to call. Must start with `https://`, name a host, and hold no user name, password, `#fragment` or space. Up to 8192 characters. |
| `collect_method` | `get` | `get`: GET, parameters in the query string. `post`: POST, parameters form-encoded in the body. `post_with_body`: POST with `collect_body`, parameters in the query string. `other`: the verb in `collect_verb`, with `collect_body` when set, parameters in the query string. |
| `collect_verb` | | For `other` only (required then, ignored otherwise): `GET`, `POST`, `PUT`, `PATCH`, `DELETE` or `OPTIONS`. |
| `collect_body` | | The body for `post_with_body` and `other`. Up to 65,536 characters. `Content-Type` is `application/json` when the body starts with `{` or `[`, otherwise `text/plain; charset=utf-8`, unless `collect_headers` sets one. |
| `collect_params` | | A JSON array of `{"name": "...", "value": "..."}` objects, in order; a name may repeat. Up to 100. |
| `collect_headers` | | A JSON array of `{"name": "...", "value": "..."}` objects. Up to 50. Values are printable ASCII. |
| `request_timeout` | `30` | Whole seconds, 1 to 300: how long to wait to connect and for each further piece of the response. A whole response is also cut off after about 10 minutes. |
| `data_field` | blank | The key, as a dotted path (`data.items`), that holds the records. A number in the path picks a list element (`pages.0.rows`). Blank: the body itself is the array of records, or the single record. |
| `interval` | `300` | Whole seconds, at least 1. A cron schedule is refused. |

Example `inputs.conf` stanza:

```
[restcollector://orders]
collect_url = https://api.example.com/v1/orders
collect_params = [{"name": "since", "value": "${earliest}"}, {"name": "until", "value": "${latest}"}]
data_field = data.orders
interval = 300
index = orders
```

A name that appears both in the URL's own query and in `collect_params` is sent
once, with the URL's value.

`collect_headers` refuses `Authorization`, `Proxy-Authorization` and `Cookie`,
the standard credential headers; authentication arrives with its own settings.
Any other header you set, an API key header included, is stored as plain text in
`inputs.conf`. It also refuses `Host`, `Content-Length`, `Transfer-Encoding` and
`Connection`, which the request sets itself.

## Time range

`${earliest}` and `${latest}` are replaced, in the URL, parameter names and
values, header values and the body, by whole **epoch seconds**. Each run covers
from the end of the previous successful run to now; the first run covers one
`interval` back from now. A run that fails does not move the range on, so the
next run covers the window again. The end of the last range is kept in a small
file in the input's checkpoint directory, written after the events. Any other
`${...}` is a template (see below); an unknown name is refused, never sent as typed.

## Templates and conditions

The URL, parameter names and values, header values and the body can hold
`${...}` placeholders. The app parses them itself; no code runs and nothing is
passed to an interpreter. A template that does not parse is refused when the
input is saved, naming the setting, the entry, the character position (counted
from 1 in the value you typed) and a fixed reason, for example
`collect_params: entry 2: the value: position 12: unknown filter; the filters are ...`.
The message never repeats your text. Header names stay literal.

**Placeholders.** `${earliest}` and `${latest}` (epoch seconds) work now;
they are numbers, so a field after them (`${earliest.ms}`) is refused.
`${token}`, `${id}`, `${state.<key>}` and `${secret:<name>}` are part of the
language, but the features that supply them are not built yet, so using one is
refused with a message saying what is missing. A literal `${` is written `$${`;
a `$` not followed by `{` is ordinary text.

**Filters** are chained after a `|`, left to right, and all times are UTC:

| Filter | Example | Result |
| --- | --- | --- |
| `epoch` | `${earliest\|epoch}` | whole seconds, `1765792800` |
| `epoch_ms` | `${earliest\|epoch_ms}` | milliseconds, `1765792800000` |
| `iso8601` | `${earliest\|iso8601}` | `2025-12-15T10:00:00Z` |
| `strftime("<pattern>")` | `${earliest\|strftime("%Y-%m-%d")}` | `2025-12-15` |
| `urlencode` | `${'a b&c'\|urlencode}` | `a%20b%26c` |
| `base64` | `${'user:pw'\|base64}` | `dXNlcjpwdw==` |
| `default("<text>")` | `${state.x\|default("0")}` | the text when the value is empty |

The time filters need epoch seconds and fail the run with a clear message
otherwise. A `strftime` pattern is at most 64 characters and may use only
`%Y %y %m %d %j %H %I %M %S %f %p %a %A %b %B %z %Z %%`; others (`%s`, `%c`,
`%-d`) differ between platforms and are refused.

**Conditional values.** `${if <condition> then <value> else <value>}`, the
`else` part optional. A parameter or header whose value holds a placeholder and
comes out empty is not sent, which makes two parameters mutually exclusive:

```
[{"name": "since", "value": "${if state.position == null then earliest|iso8601}"},
 {"name": "streamPosition", "value": "${if state.position != null then state.position}"}]
```

(That pair needs saved state, which is not built yet; today a condition can
test `earliest` and `latest`.) A literal empty value (`"value": ""`) is still
sent as `name=`.

**Conditions** are comparisons (`==`, `!=`, `<`, `<=`, `>`, `>=`; `===` and `!==`
mean the same as `==` and `!=`) between a path and a literal or another path,
joined with `and`, `or`, `not` and brackets. Literals are `true`, `false`,
`null`, numbers and quoted strings. A path is dotted, a number picks a list
element (`foo.0.bar`), a missing part is `null`. A bool is never a number;
a number or flag compared with a quoted string compares its JSON text
(`false == 'false'`, `5 == '5'`); `null` equals only `null`; the ordering
operators compare numbers with numbers and strings with strings, anything else
is false. A bare value (`if x then`), a single `=`, a nested `if` and a secret
inside a condition are refused.

**Limits.** A placeholder is at most 4096 characters, 32 levels deep and 256
parts; a setting holds at most 256 placeholders. Names may not start with `__`.
A filter's result is at most 65536 characters; a longer one fails the run.
In a URL, `https://`, the host name and any port are typed out, followed by
`/` or `?`, before the first placeholder (`https://api.example.com/${...}`, not
`https://api${...}`), so no placeholder can choose where the request goes.
A header value that renders with a line break or a non-ASCII
character fails the run and nothing is sent.

## Results

* The response is parsed as JSON. With `data_field` set, the value at that path
  is used; otherwise the body. An array gives one event per element, anything
  else gives one event. Each event is the record as compact JSON, and its fields
  are extracted at search time.
* A response that is not JSON (or holds an integer of more than 4300 digits, which
  Python 3.11 and later refuse to parse) is indexed as one raw event, even when
  `data_field` is set.
* The event time is the time the run ended (`${latest}`). Time fields inside a
  record are not read.
* The source is `restcollector://<name>`; the sourcetype is `restcollector`
  unless the input sets another.
* A response larger than **16 MiB** is refused: nothing is indexed and the log
  says so. The limit is fixed.
* Control characters XML cannot carry are replaced with U+FFFD, so one odd
  response cannot make Splunk reject the whole stream.

## Security

* **HTTPS only.** A URL that is not `https://` is refused when the input is
  saved and again before the request is sent. Certificates and host names are
  always verified (TLS 1.2 or newer); there is no setting that turns that off.
* **Redirects** are followed only to `https://` (at most 5). When a redirect
  leaves the host or port, the headers you configured are not sent to the new
  place. A POST is never repeated on a redirect: a 307 or 308 is refused, and a 301, 302 or
  303 becomes a GET without the body. Only the first few KiB of a redirect's own body are read.
  A 304 or another 3xx that is not a redirect is reported as that HTTP status.
* **Calls go only to the URL you configure** and redirects from it.
* **Logging.** `restcollector.log` (searchable as
  `index=_internal source=*restcollector.log`) holds the collector name, method,
  record counts, durations and failures. It never holds any part of the URL, a
  parameter, a header or a body, and an error is described by what went wrong,
  not by the library's own text (which can hold the host name).
* Writes to the app's objects need `admin` or `sc_admin`.

## Out of scope

Running an external command on results, turning certificate checks off, plain
HTTP, user-supplied code, output throttling, and custom event-breaking rules
(use the sourcetype's own settings in `props.conf`).

## Deployment

Standalone and distributed Splunk Platform and Splunk Cloud, on a search head or
a heavy forwarder. Not supported in a search head cluster: every member would
run the input and index each record once per member.

## Licence

Apache-2.0, see `LICENSE`.
