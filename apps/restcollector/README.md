# MaximumPigs REST API Collector Add-on

App ID `restcollector`. Provides the `restcollector` modular input: it calls one
HTTPS URL on a schedule, follows the API's pages, and indexes the response, one
event per record.

One collector is one input. Use the app's own pages to manage them (see "Pages"): **Inputs** lists
the collectors and **Configuration** holds the accounts and the log level. Collectors stay ordinary
inputs, so they are also visible under **Settings > Data inputs > REST API collector**, and a
`[restcollector://<name>]` stanza in another app's `local/inputs.conf` works too. This app ships no
stanza and nothing runs until you create one.

This release has two pages, **Inputs** and **Configuration** (see "Pages"), accounts (see
"Accounts": credentials defined once and chosen by name in each collector), basic authentication, API tokens, a
sign-in step, OAuth, Google service account authentication and HMAC request signing (see
"Authentication"), pagination (see "Pagination"), a discover step that collects once per item of a
list the app works out first (see "Discover"), retries (see "Retries"), saved state between runs
(see "Saved state") and a test run of a collector that indexes nothing (see "Test run"). It calls
only the HTTPS endpoints you configure, and always verifies their certificates. See "Not supported"
for what the app will not do at all, and "Privacy" for where data goes.

## Your first collector

This takes about five minutes and needs an HTTPS API that returns JSON, and an index to write to.
The steps use the app's own pages; no file is edited. The signed-in user needs `admin`, `sc_admin`
or the `admin_all_objects` capability (see "What a role needs").

1. If the API needs credentials, first open **Configuration**, the **Accounts** tab, and add an
   account (see "Accounts"). Skip this for an API that needs none.
2. Open **Inputs** and click **Add collector**.
3. Under **General**, type a **Name** (letters, digits, `_`, `.` or `-`; it cannot be changed later)
   and an **Interval in seconds**; `300` is a run every five minutes.
4. Under **Authentication**, choose the account from step 1, if any.
5. Under **Collect**, type the **URL** (it must start with `https://`) and, when the records are
   inside the response, the **Records field**: the dotted path of the list, for example `data.items`.
   Leave it blank when the response itself is the list.
6. Under **Results**, type the **Index** the events go to. Blank means the default index, and a name
   Splunk does not list only shows a warning.
7. Click **Save**. The page shows `Created "<name>".` and the new row. The collector is enabled
   and Splunk runs it as soon as it is saved, then at every interval.
8. Read the result. The row's last run shows `3 records` when it worked (a collector that pages also shows the
   page count, for example `120 records, 3 pages`), or `Failed:` and the reason when it did not; a collector that has not run yet shows `Not run yet`. A run that
   worked but stopped paging early adds why, for example `500 records, 50 pages. Incomplete: stopped at page_limit` (see "Troubleshooting"). Then search the
   events:

   ```
   index=<your index> source="restcollector://<name>"
   ```

   One event is one record. When a run failed, the log says why, one line per problem:

   ```
   index=_internal source=*restcollector.log "collector <name>:"
   ```

To try a collector before it indexes anything, press **Test** on the collector form (see "Test run"). If a step went wrong,
see "Troubleshooting".

## Pages

The app has two pages, in this order in its navigation; **Inputs** is the default. Both can be
used with the keyboard. A default or hint shown in an empty box is in the muted colour of the help
text, so it does not read as something typed. They call the app's REST endpoints with your own
session, so Splunk decides what you may do.

Both pages follow the theme set in your Splunk account preferences: **Light**, **Dark** or
**Default System Theme**. With **Default System Theme**, which is also what an account that has
never chosen a theme has, they take the light or dark setting of your operating system or browser.
Splunk does not do this for the app's pages by itself, so when it draws one in the other theme, the
page reloads itself once with `?theme=light` or `?theme=dark` in the address, *before* it loads any
data. If the operating system's setting changes while a page is open, the page keeps its theme, so
that nothing you have typed is lost, and takes the new one when it is next loaded.

The links between the app's own pages carry the same `?theme=`: the two pages in Splunk's app bar,
the app title and **Add an account** on the collector form. Moving between pages therefore needs no
reload (the first page you move to after the operating system's setting has changed reloads once).
The first page you open from elsewhere, such as a bookmark without `?theme=`, can still show a
light screen before it reloads in dark. A link is updated as the page loads and again when you
point at it, focus it or click it. Links to other apps and to Splunk's own pages are left alone, and
so are all links when the app cannot tell which theme you want: your preference cannot be read or
holds some other value, or the browser does not say which setting to follow.

**Inputs** (`/app/restcollector/inputs`) lists every `restcollector://` collector you can see, in
any app: name, URL host, interval ("Every 5 minutes"), index, account, app, whether it is enabled,
and the last run's time and result ("120 records, 3 pages", "Failed: ..." or "Not run yet"). A
run that worked but stopped paging early has a warning after its counts, which starts with
"Incomplete" or "Possibly incomplete" (see "Pagination"). A
filter box narrows the list by name, host, index or account. A name that is too long for its column
wraps after an underscore, hyphen, dot, colon, slash or at sign (or at a space), and breaks inside a
word only where a part between those is itself wider than the column; when the page is too narrow
for every column the list scrolls sideways in its own box.

* **Add collector**, **Edit** and **Clone** open the collector form in place of the list (see "The
  collector form" below), with a **Configure as JSON** view of the same settings. The address becomes
  `#add`, `#edit=<name>` or `#clone=<name>`, so reloading the page reopens the form.
* **Saved state** opens a collector's saved state in place of the list (see "Saved state" below). The
  address becomes `#state=<name>`, so reloading the page reopens it.
* **Enable toggle** turns a collector on or off.
* **Delete** asks first, then removes the collector, its last-run record and its time range, so a
  new collector with the same name starts as a first run (one interval). Its saved state is kept
  and is used again by a new collector with the same name.
* The list shows only the URL's host, never its path or query (a query can hold an API key); a
  collector whose URL starts with a template shows no host.
* A user without `admin`, `sc_admin` or the `admin_all_objects` capability sees the list with a note
  saying who can add, change or delete collectors (and that saved state is shown only to those
  roles, as it can hold an API cursor or token), and no controls. The endpoint refuses their
  changes too. If they open an `#edit=<name>` address they see the note and the values the list
  already shows (name, host, schedule, index, source type, account), and no other setting: a URL's
  query or a header can hold a key.

### The collector form

The form has nine sections, in the order a collector works: **General** (name, interval),
**Authentication** (the account), **Discover**, **Collect** (URL, method, verb, body, parameters,
headers, records field), **Pagination**, **Results** (index, source type, host, source, captured
response headers, added fields), **Retries**, **State** and **Advanced** (headers a test shows,
request timeout). Every setting shows its label, its setting name (the name used in the settings
table below and in messages) and its help text.

* Each section's heading is a button: click it, or press Enter or Space, to close or open the
  section. A closed section still shows its name and its one-line description, and closing it changes
  no setting. Every section is open when the form opens; what you closed is not remembered. A closed
  section opens again when **Save** or **Test** finds a problem in it, when a test fails with a message
  that names one of its settings, when the server refuses one of its settings, or when a bad value in it
  comes back from **Configure as JSON**. Typing elsewhere does not open it.
* Only the settings of the chosen types are shown: the verb for method `other`, the body for
  `post_with_body` and `other`, each pagination type's own settings, the discover settings of the
  chosen discover type (and, for `http_request`, its own pagination block), the retry settings
  unless the retry type is `disabled`, and the two state expressions when saved state is on.
  Settings you typed for a type you then switch away from come back if you switch back, but are
  not saved: a new collector is created without them, and a saved edit blanks them in the stanza.
* The two verb lists have no default. While no verb is chosen they show **Choose a verb** (**Choose a
  discover verb** for the discover request), and **Save** and **Test** ask for one before anything is
  sent.
* What you type is checked as you type, against the same settings file the input reads
  (`appserver/static/restcollector_collector_schema.json`), with the same words the server uses
  (`request_timeout: must be a whole number of seconds from 1 to 300`). Save with a problem sends
  nothing, marks every field and moves to the first. What only the server can judge (a template
  or condition, whether the account exists) comes back from the save and is shown beside its
  field and above the Save button, and nothing you typed is lost; a refusal by splunkd is shown
  above the Save button too, with its reason.
* A collector's name is fixed once it is created. A new name is 1 to 100 letters, digits, `_`, `.`
  or `-`, starting with a letter or digit, and must not match an existing name in any case.
* **Authentication** is a choice of account by name (each shown with its type), with **Add an
  account** (the Configuration page's Accounts tab, in a new tab) and **Reload** to refresh the
  list. There is no secret field on this form; credentials live in the account.
* The index field suggests the indexes you can see. A name that is not among them only shows a
  warning, because whether an index exists differs between search heads and indexers.
* A new collector (Add or Clone) is created in this app, enabled. Clone opens the form filled with
  the source's settings and a blank name; nothing of the source's saved state or last run is
  copied. A time range or last run left by a deleted collector of the same name is removed first,
  so the new collector's first run covers one interval. An edit leaves a collector enabled or disabled as it was.
* Leaving the form with unsaved changes (Cancel, Back, another address, closing the tab) asks
  first.
* **Test run** is the last section, under both views: press **Test** to try the settings as they are on
  the form, saved or not, without indexing anything (see "Test run"). It is there only for people who
  may add and change collectors.
* The page works by keyboard and in both themes.

#### Configure as JSON

Above the sections are two tabs, **Form** and **Configure as JSON** (Left and Right arrow, Home and End
move between them). The second shows the same collector as JSON, in a text area, and its Save button
is the form's: there is no separate Apply, and Save saves from whichever view is open. A user who may
not change collectors has neither tab: the read-only view shows the same few values as before.

```json
{
  "name": "orders",
  "settings": {
    "interval": "300",
    "account": "shop",
    "collect_url": "https://api.example.com/v1/orders",
    "collect_method": "get",
    "collect_headers": [{"name": "Accept", "value": "application/json"}]
  }
}
```

* The document is the whole collector: `name` and `settings`, with every setting the chosen types
  use (as the form shows them), in the form's order. A blank setting is `""`; a setting you leave
  out is blank, as an empty field on the form is, and a blank one uses its default where it has one
  (see "Settings"). A setting a chosen type does not use is not listed. Choosing another type in the
  JSON (`"pagination_type": "offset_limit"`) and listing its settings is how you use them.
* Above the text area, under "What a blank means for these settings:", the page lists the defaults of
  the settings the form offers as a list of words, taken from the same settings file:
  `discover_type` `none`, `discover_method` `get`, `discover_response_format` `json`,
  `discover_pagination_type` `none`, `collect_method` `get`, `pagination_type` `none` and
  `retry_type` `backoff`. All seven are listed whichever types you have chosen. The form's other two
  lists, `collect_verb` and `discover_verb`, have no default and are not listed: a blank verb is
  refused when its method is `other`. The list changes nothing in the JSON or in what Save sends.
* Every value is text, as on the server, so a number goes in quotes (`"interval": "300"`). The one
  exception is a setting that holds JSON: the parameters and headers (of the collect and of the
  discover request), the discover items list and the discover result are shown, and accepted, as a
  JSON array or object, not as a string with the JSON escaped inside it. A discover result that is a
  single value (`"42"`) stays text. A list you did not change is saved with exactly the text it had.
* Nothing secret is in it. A collector holds no secret: the account it names in `account` holds the
  credentials, and the collector refers to a named secret only as a `${secret:<name>}` template,
  which is shown as typed. The account's secrets are not listed, not even as "set", because they
  belong to the account's own form.
* Save reads the JSON first, with the checks the form makes (the same settings file, the same
  words), and sends nothing if anything is wrong. Each problem is listed with its path, at most
  20 and then "and N more": text that is not JSON (with the browser's own message), a top level
  that is not an object, a key other than `name` and `settings`, an unknown setting, a value that
  is not text, a setting the chosen types do not use (it says which setting decides, for example
  `pagination_type`; a blank one is accepted), a value the form would refuse, a name that is
  missing, in use or invalid, and a name other than the collector's own on an edit (on an edit the
  name may be left out). An unknown or unused setting is refused, never dropped, so a mistyped name
  cannot silently disappear. The server checks the same save again.
* The text is limited to 4,194,304 bytes, the most the server accepts in a save; a longer one is
  refused before it is read. A list nested more than 64 levels deep is refused.
* Choosing **Form** puts what you typed in the JSON into the form, without saving; a value the
  form would refuse is marked at its field, as if typed, and above the form "The JSON is in the
  form but not saved: one field needs attention. Each is marked below." says how many. If the
  JSON cannot be read, the switch is refused, the Configure as JSON tab stays open with your text,
  and the problem is shown. Choosing **Configure as JSON** again builds the text from the form.
  Cancel and leaving by address ask first when the text was edited, even if it was never read.

**Configuration** (`/app/restcollector/configuration`) has two tabs (the address ends in
`#accounts` or `#logging`):

* **Accounts**: the accounts of "Accounts" below. Add, edit and delete one; each type shows only its
  own settings, each with help text, checked as you type by the same rules the input uses. A
  password and a named secret are write-only: the page shows "set" or "not set", leaves a blank
  password field as it is to keep the stored one, and never receives a value. An OAuth account with
  a stored refresh token has a **Delete** button under that field: it shows "Will be deleted when
  you save" (**Keep** undoes it), and the token is removed when you save. Deleting an account
  that collectors use is refused, naming them. For a Google service account with a stored key, the
  list and the edit form show which one it is: its email address and key ID (see
  `google_service_account`).
* **Logging**: the log level (see "Logging").

## Settings

Every setting is checked when the input is saved, with a message that names the
setting, and again on every run (a stanza edited by hand skips the first check).
The form under **Settings > Data inputs** and the app's own collector form
(see "The collector form") show each setting's name beside its label, so a message such as `request_timeout: must be a whole number
of seconds from 1 to 300` points at the field to correct.

| Setting | Default | Meaning |
| --- | --- | --- |
| `collect_url` | (required) | The URL to call. Must start with `https://`, name a host, and hold no user name, password, `#fragment` or space. Up to 8192 characters. |
| `collect_method` | `get` | `get`: GET, parameters in the query string. `post`: POST, parameters form-encoded in the body. `post_with_body`: POST with `collect_body`, parameters in the query string. `other`: the verb in `collect_verb`, with `collect_body` when set, parameters in the query string. |
| `collect_verb` | | For `other` only (required then, ignored otherwise): `GET`, `POST`, `PUT`, `PATCH`, `DELETE` or `OPTIONS`. |
| `collect_body` | | The body for `post_with_body` and `other`. Up to 65,536 characters. `Content-Type` is `application/json` when the body starts with `{` or `[`, otherwise `text/plain; charset=utf-8`, unless `collect_headers` sets one. |
| `collect_params` | | A JSON array of `{"name": "...", "value": "..."}` objects, in order; a name may repeat. Up to 100. |
| `collect_headers` | | A JSON array of `{"name": "...", "value": "..."}` objects. Up to 50. Values are printable ASCII. |
| `safe_headers` | blank | Labelled **Headers shown in full**. Header names, separated by commas (`X-Request-Id, Retry-After`), whose values a test run shows (unless **Hide every value** is ticked) and `capture_response_headers` indexes; see "Test run" and "Results". Up to 50 names and 1,024 characters. |
| `request_timeout` | `30` | Whole seconds, 1 to 300: how long to wait to connect and for each further piece of the response. A whole request, its redirects and the answer included, is also cut off after 10 minutes. |
| `data_field` | blank | The key, as a dotted path (`data.items`), that holds the records. A number in the path picks a list element (`pages.0.rows`). Blank: the body itself is the array of records, or the single record. A key with a dot in its name can be typed as it is (see below the table). |
| `account` | | The name of an account that holds the credentials (its authentication type and secrets); see "Accounts". Blank: no authentication. 1 to 64 letters, digits, `_` or `-`, starting with a letter or digit. `${token}` and `${secret:<name>}` in the settings below read this account, and neither can be used without one. |
| `interval` | `300` | Whole seconds, at least 1. A cron schedule is refused. |
| `index` | blank | The index the events are written to. Blank: Splunk's default index. A name you cannot see only shows a warning on the collector form, because the index may exist on the indexers. |
| `sourcetype` | `restcollector` | The source type of every event. |
| `host` | blank | The host of every event. Blank: the host name Splunk gives the input. |
| `source` | blank | The source of every event. Blank: `restcollector://<name>`. |
| `capture_response_headers` | `false` | `true` adds the response's headers to each JSON event under `response_headers`; every value is `********` except the always-shown headers and those in `safe_headers`. See "Results". |
| `event_fields` | blank | A JSON array of `{"name": "...", "value": "..."}` objects, up to 50: a field added to each JSON event, its value a `${...}` template. A name is 1 to 128 letters, digits or `_`, starting with a letter. See "Results". |
| `pagination_type` | `none` | `none`, `response_body`, `response_header`, `rfc5988`, `offset_limit` or `page_size`. See "Pagination". |
| `response_attribute` | | `response_body`: the dotted path of the next-page value (`meta.paging.next`, or a key with a dot in its name such as `@odata.nextLink`; see below the table). `response_header`: the header name (`X-Next-Page`). Required for those two types. |
| `next_parameter` | blank | `response_body` and `response_header` only: the request parameter that carries a next-page value that is not a URL (`cursor`, for an API that returns `next` and reads `cursor`). Blank: named after the last part of `response_attribute`. See "Pagination". |
| `page_limit` | `50` | The most pages one run collects, 0 to 1000; `0` means every page up to the ceiling of 1000. Every type except `none`. |
| `last_page_expression` | blank | `response_body` only: a condition on the response body; when true the page is the last. |
| `next_relation` | `next` | `rfc5988` only: the `Link` relation to follow. |
| `current_relation` | blank | `rfc5988` only: the `Link` relation that names the page just fetched (`self`); a next link equal to it stops the run. |
| `offset_field` / `limit_field` | `offset` / `limit` | `offset_limit` only: the parameters that carry the offset and the page size. |
| `starting_offset` | `1` (`0` with `zero_based_index`) | `offset_limit` only: the first offset, 0 to 10^12. |
| `page_field` / `size_field` | `page` / `size` | `page_size` only: the parameters that carry the page number and the page size. |
| `starting_page` | `1` (`0` with `zero_based_index`) | `page_size` only: the first page, 0 to 10^12. |
| `record_limit` | `50` | `offset_limit` and `page_size`: records asked for per page, 1 to 100000. A shorter page is the last. |
| `total_record_field` | blank | `offset_limit` and `page_size`: dotted path of the total record count in the body. |
| `total_page_field` | blank | `page_size` only: dotted path of the total page count in the body. |
| `zero_based_index` | `false` | `offset_limit` and `page_size`: the API counts from 0. Accepts `1 0 true false yes no t f on off` in any case. |
| `stop_on_empty_results` | `true` | Every type except `none`: stop when a page holds no records. |
| `state_tracking` | `false` | `true` keeps values from the records between runs and makes `${state.<key>}` available; see "Saved state". Accepts `1 0 true false yes no t f on off` in any case. |
| `state_update_expression` | `latestTime=_time` | Comma-separated `key=path`: which value of each record is kept. |
| `state_merge_expression` | `latestTime=greatest` | Comma-separated `key=rule`: how a new value replaces the old one (`greatest`, `least`, `latest_written`). |
| `retry_type` | `backoff` | `backoff`, `static` or `disabled`; see "Retries". |
| `retry_interval_ms` | `1000` | The first wait before a retry, 0 to 20000 milliseconds; `0` retries at once. |
| `retry_limit` | `5` | The most retries of one request, 0 to 20; `0` means none. |
| `retry_multiplier` | `2` | `backoff` only: 1 to 10, at most 3 decimals. |
| `retry_max_interval_ms` | `20000` | The longest single wait, 0 to 900000 milliseconds; at least `retry_interval_ms`. |
| `retry_codes` | `429,503` | Comma-separated status codes (100 to 599, at most 50) that are retried. A 2xx code is refused. Blank means the default. |
| `honor_retry_after` | `true` | Wait as long as the server asks, up to 20 seconds. |
| `retry_after_header` | `Retry-After` | The response header that holds the wait. |
| `retry_connection_timeout` | `true` | Retry a request that timed out, once. |
| `retry_connection_reset` | `true` | Retry a connection that was closed before the response was complete. |
| `discover_type` | `none` | `none`, `item_list`, `json_response` or `http_request`; see "Discover". |
| `discover_items` | | `item_list`: a JSON array of text, numbers or objects. Required then. |
| `discover_result` | | `json_response`: a JSON value that holds the items. Required then. |
| `discover_data_field` | blank | `json_response` and `http_request`: the dotted path of the items. Blank: the value itself. |
| `discover_item_field` | blank | `json_response` and `http_request`: a dotted path taken from each record as the item. |
| `discover_url` | | `http_request`: the `https://` URL that lists the items. Required then. |
| `discover_method`, `discover_verb`, `discover_body`, `discover_params`, `discover_headers` | as `collect_` | `http_request`: the discover request, with the same values and limits as the `collect_` settings of the same name. |
| `discover_response_format` | `json` | `http_request`: `json`, `ndjson`, `xml` or `text`. |
| `discover_pagination_type` and its companions `discover_response_attribute`, `discover_next_parameter`, `discover_page_limit`, `discover_last_page_expression`, `discover_next_relation`, `discover_current_relation`, `discover_offset_field`, `discover_starting_offset`, `discover_limit_field`, `discover_record_limit`, `discover_total_record_field`, `discover_page_field`, `discover_starting_page`, `discover_size_field`, `discover_total_page_field`, `discover_zero_based_index` and `discover_stop_on_empty_results` | `none` | `http_request`: pages of the discover response, with the same types, defaults and rules as the collect setting of the same name without the prefix (see "Pagination"). |
| `remove_discover_fields` | blank | Comma-separated names (`*` matches any run of characters) of item fields that are not added to events. |

**A key with a dot in its name.** These settings hold a path into a response or a record:
`data_field`, `response_attribute` (with `response_body`), `total_record_field`,
`total_page_field`, their `discover_` copies, `discover_data_field`,
`discover_item_field`, the paths in `state_update_expression`, and an account's
`token_attribute` and `refresh_token_field`. Each is read level by level first:
`meta.paging.next` is `next` inside `paging` inside `meta`. Only when that finds
nothing are keys that hold dots tried, at each level, the longest name first, so
`@odata.nextLink` finds the key of that name and `meta.@odata.count` finds
`@odata.count` inside `meta`. A value found level by level is used even when it is
`null` and a key with the whole name is there too. The search for a key with a dot
stops when one read has tried 1,024 keys (enough for every way of joining the parts
of a path of up to 10 parts); the path then counts as not found. A name that starts
or ends with a dot, or has two dots in a row, cannot be typed: the setting is
refused when it is saved. Templates (`${...}`) and `last_page_expression` cannot
name a key with a dot in it.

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

`collect_headers` accepts `Authorization` only when its value holds a
`${secret:<name>}`, so a credential is never typed into `inputs.conf`; a literal
`Authorization`, `Proxy-Authorization` and `Cookie` are refused. Any other header
you set is stored as plain text in `inputs.conf`, so put an API key in a secret
(see "API keys"). It also refuses `Host`, `Content-Length`, `Transfer-Encoding`
and `Connection`, which the request sets itself.

## Time range

`${earliest}` and `${latest}` are replaced, in the URL, parameter names and
values, header values and the body, by whole **epoch seconds**. Each run covers
from the end of the previous successful run to now; the first run covers one
`interval` back from now. A run that fails does not move the range on, so the
next run covers the window again. The end of the last range is kept in a small
file in the input's checkpoint directory, written after the events. Deleting a
collector on the Inputs page, or adding or cloning one there, removes a range left
under that name, so the new collector starts with one `interval`. A collector deleted
and created again in Settings > Data inputs runs no app code, so the new one continues
from where the old one stopped, which can be days or weeks back; create it on the
Inputs page instead, or give it a new name. Any other
`${...}` is a template (see below); an unknown name is refused, never sent as typed.

## Templates and conditions

The URL, parameter names and values, header values and the body can hold
`${...}` placeholders. The app parses them itself; no code runs and nothing is
passed to an interpreter. A template that does not parse is refused when the
input is saved, naming the setting, the entry, the character position (counted
from 1 in the value you typed) and a fixed reason, for example
`collect_params: entry 2: the value: position 12: unknown filter; the filters are ...`.
The message never repeats your text. Header names stay literal.

Saving also builds the request once with sample values and refuses a template
that parses but could never be sent, with the same message the run would have
logged: a time filter on text (`${'abc'|iso8601}`), or a placeholder that puts
a space, a `#` or a non-ASCII character into the URL. Values that only exist
while a run is going (`${secret:<name>}`, `${token}`, `${state.<key>}` and the
fields of a discovered item) are sampled as `1`, which every filter and every
position accepts, so only a template that fails whatever those values turn out
to be is refused. A template that uses a field two levels deep of a discovered
item (`${item.meta.created}`), or one name both whole and by field, is not
checked this way, and a problem there still fails the run. The discover request
is checked the same way, and so are `login_body`, `auth_request_headers` and
`authorize_expression`, with your `username` and `1` for the password, the
secrets and the token. A branch of a condition that the sample does not take
is not rendered.

**Placeholders.** `${earliest}` and `${latest}` (epoch seconds) work now;
they are numbers, so a field after them (`${earliest.ms}`) is refused.
`${secret:<name>}` works everywhere a placeholder does in the collect settings
when the collector has an `account` (it reads a secret of that account, except one the account's
type keeps to itself, such as `client_secret` of `oauth`: see "Accounts"), and `${token}` when that
account's `authentication` is `token`, `login`, `oauth` or `google_service_account` (see "Accounts"); without an account, or with another type, it is
refused. `${id}` and the fields of an item work when a
`discover_type` is set (see "Discover") and are refused without one, with a message
that names `discover_type`. `${state.<key>}` is the saved state (see "Saved state") and
works in the collect settings when `state_tracking` is `true`; without it, it is refused with a
message that names `state_tracking`. `${secret}` needs a name (`${secret:<name>}`); without one it is refused
when the input is saved. `event_fields` (see "Results") has its own placeholders: `${record.<path>}`, `${response.status}`,
`${response.headers.<name>}`, `${earliest}`, `${latest}` and, with a discover type, `${item.<field>}`; it refuses
`${secret:...}`, `${token}`, `${username}`, `${password}`, `${state...}` and a bare `${id}`. A literal `${` is written `$${`; a `$` not followed by `{` is
ordinary text.

**Filters** are chained after a `|`, left to right, and all times are UTC:

| Filter | Example | Result |
| --- | --- | --- |
| `epoch` | `${earliest\|epoch}` | whole seconds, `1765792800` |
| `epoch_ms` | `${earliest\|epoch_ms}` | milliseconds, `1765792800000` |
| `iso8601` | `${earliest\|iso8601}` | `2025-12-15T10:00:00Z` |
| `strftime("<pattern>")` | `${earliest\|strftime("%Y-%m-%d")}` | `2025-12-15` |
| `urlencode` | `${'a b&c'\|urlencode}` | `a%20b%26c` |
| `base64` | `${'user:pw'\|base64}` | `dXNlcjpwdw==` |
| `json` | `{"p":"${'a"b'\|json}"}` | `{"p":"a\"b"}` |
| `default("<text>")` | `${state.x\|default("0")}` | the text when the value is empty |

A secret, `${token}` or `${password}` sent through `base64` (or `urlencode` or `json`, in any chain)
is masked in logs, events and the test run like the secret itself: base64 hides nothing. So is
that base64 written back without its `=` padding, or in the URL-safe alphabet (`-` and `_` for
`+` and `/`).
The time filters, and `default` when it gives its own text, make other text, so what follows them is not masked.

`json` is for a value placed inside a JSON string in `login_body` or `collect_body`: it
escapes `"`, `\` and control characters (a line break becomes `\n`) and leaves other
characters as they are. It does not add the quotes, so write them yourself, which also lets you
join the value with other text inside one string. A number, `true` or `false` in a response
gives its text; an object or list gives its JSON text, escaped.

A value with an unpaired surrogate (a JSON `\ud800` with no partner) cannot be sent as UTF-8,
so it is refused before the request: the run fails naming the setting and the position of the
placeholder (for a discovered item, only that item fails). Inside a JSON string `|json` writes
it as `\ud800` instead, so it is sent.

A parameter or header whose own name or value holds one, for example as the escape `\ud800` in
the JSON you type, is refused when the collector is saved: `collect_params: entry 1: the value
must not contain an unpaired surrogate (a character that cannot be encoded)`. A paging
parameter's name (`offset_field`, `limit_field`, `page_field`, `size_field` and their
`discover_` copies) that holds one is refused too.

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

(That pair uses saved state: set `state_tracking = true` and `state_update_expression =
position=<path>`; see "Saved state".) A literal empty value (`"value": ""`) is still
sent as `name=`.

**Conditions** are comparisons (`==`, `!=`, `<`, `<=`, `>`, `>=`; `===` and `!==`
mean the same as `==` and `!=`) between a path and a literal or another path,
joined with `and`, `or`, `not` and brackets. Literals are `true`, `false`,
`null`, numbers and quoted strings. A path is dotted, a number picks a list
element (`foo.0.bar`), a missing part is `null`. Each dot of a path goes one level
down, here and in a `${...}` placeholder: a key with a dot in its name cannot be
named, unlike in the path settings (see "Settings"). A bool is never a number;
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

## Pagination

`pagination_type` says how the next page is found. With `none` (the default) a
run is one request. Every other type collects pages until a stop rule below
applies. A setting that belongs to a type other than the one chosen is ignored.

| Type | The next request is |
| --- | --- |
| `response_body` | built from the value at `response_attribute` in the response body |
| `response_header` | built from the response header named `response_attribute` (the name is matched without regard to case) |
| `rfc5988` | the `Link` header's `rel="next"` link (`next_relation`), as RFC 8288 describes it |
| `offset_limit` | the same request with `offset_field` and `limit_field` set: `starting_offset`, then plus `record_limit` for each page |
| `page_size` | the same request with `page_field` and `size_field` set: `starting_page`, then plus 1 for each page |

Example stanzas:

```
[restcollector://orders_by_link]
collect_url = https://api.example.com/v1/orders?limit=100
data_field = items
pagination_type = rfc5988

[restcollector://orders_by_cursor]
collect_url = https://api.example.com/v1/orders
data_field = data
pagination_type = response_body
response_attribute = meta.paging.next
last_page_expression = meta.paging.has_more == false

[restcollector://users_by_odata_link]
collect_url = https://api.example.com/v1/users
data_field = value
pagination_type = response_body
response_attribute = @odata.nextLink

[restcollector://orders_by_cursor_parameter]
collect_url = https://api.example.com/v1/orders
data_field = data
pagination_type = response_body
response_attribute = next
next_parameter = cursor

[restcollector://orders_by_offset]
collect_url = https://api.example.com/v1/orders
data_field = items
pagination_type = offset_limit
zero_based_index = true
record_limit = 100
total_record_field = total

[restcollector://orders_by_header]
collect_url = https://api.example.com/v1/orders
data_field = items
pagination_type = response_header
response_attribute = X-Next-Url

[restcollector://orders_by_header_cursor]
collect_url = https://api.example.com/v1/orders
data_field = items
pagination_type = response_header
response_attribute = X-Next-Cursor
next_parameter = cursor

[restcollector://orders_by_page]
collect_url = https://api.example.com/v1/orders
data_field = items
pagination_type = page_size
record_limit = 100
total_page_field = total_pages
```

Each type was run against the mock API of this app's live tests, which holds 12 records and pages
them five at a time: `response_body` (a next URL, and a cursor), `response_header` (a next URL, and a
cursor), `rfc5988`, `offset_limit` (with a total, and without one, ending on the short last page) and
`page_size`. Each indexed ids 1 to 12 once, in three requests, with no warning or error.

**A cursor or a URL.** For `response_body` and `response_header`, a value that is a
full URL (it starts with a scheme and `://`), or that starts with `/` or `?`, is
followed as a link; a relative one is resolved against the URL just requested.
This means an opaque cursor that itself starts with `/` or `?` cannot be used.
Any other value is a cursor: it is sent as a URL-encoded parameter named by
`next_parameter`, or, when that is blank, after the last part of
`response_attribute` (`meta.paging.next` sends `next=<value>`; a header named
`X-Next-Cursor` sends `X-Next-Cursor=<value>`). For `response_body` the last part
is the text behind the last dot, also in a key with a dot in its name:
`@odata.nextLink` sends `nextLink=<value>` for a value that is not a URL (set
`next_parameter` for any other name). It replaces a parameter of that name
in `collect_url` and `collect_params`, so a name that `collect_params` uses for
something else (an API key, say) is overwritten on the next page. Many APIs return
a cursor under one name and read it under another: with `response_attribute = next`
and `next_parameter = cursor`, a response of `"next": "5"` makes the next request
carry `cursor=5`. `next_parameter` has no effect on a value that is a URL, which is
followed as above. A name has at most 256 characters and no spaces or other
whitespace, `=`, `&` or control characters (brackets, as in `page[cursor]`, are
fine); a bad one is refused when the input is saved, naming the setting. A cursor goes wherever
`collect_params` go for the method (the form body for `post`). A text or whole
number is accepted; a value that is `true`/`false`, a fraction, an object or a list,
a cursor over 8192 characters, or one with an unpaired surrogate (a JSON `\ud800`
with no partner), fails the run. The paging parameters of
`offset_limit` and `page_size` also replace same-named parameters, and are sent on
the first request too. A followed URL is used as given: the method, headers and
body stay those of the first request.

**When paging stops.** The run succeeds and the time range moves on when:

* the attribute (or the header, or the `next` link) is missing, `null` or empty. A
  page that is not JSON, or an error object, has no attribute, so it ends the run
  as the last page (its records, if any, are indexed). A scheduled run logs nothing
  about a next-page value that was not there, so a mistyped `response_attribute`
  can look like a last page. **Test** can say so (see "Test run");
* `last_page_expression` is true. It is a condition in the app's language (see
  "Templates and conditions"), evaluated against the parsed response body, whose
  top-level fields are the names: `more == false`, `meta.paging.next == null`. A
  body that is not a JSON object makes every name `null`. It is checked when the
  input is saved, with the position of a mistake;
* a page holds no records (`stop_on_empty_results`, on by default);
* for `offset_limit` and `page_size`, a page holds fewer than `record_limit`
  records, or `total_record_field` / `total_page_field` says the last record or page
  was asked for. Set `record_limit` to what the API really returns: if it caps pages
  below `record_limit`, the first page looks short and the run stops there.

**Limits.** `page_limit` (default 50) caps the pages of one run; `0` means all pages
up to a hard ceiling of **1000 pages per run**, which no setting raises. When a
run stops at either and the API has not shown that the page was its last, `restcollector.log` gets
a `WARNING` (`stopped after 50 pages (page_limit); the API had more pages, which
this run did not collect`); the run still succeeds, and the range moves on, so
those pages are not collected later (but see the exception below). The Inputs page says it too, after the
run's counts: `Incomplete: stopped at page_limit`, or `Incomplete: stopped at the
1000-page ceiling per run`. It says `Possibly incomplete` instead of `Incomplete`
where nothing the API sent shows that there was more: for `offset_limit` and
`page_size`, when that page was full and no total was read from it
(`total_record_field`, `total_page_field`), and when it named a next-page value
already sent (see "Loops"). The log line is the same for both words.

The exception is a collector that asks for what comes after a saved value read from the records
themselves, such as a unique id or a sequence number kept by `greatest`, of an API that lists the
oldest first over all its pages (see "Saved state"). Its next run goes on after the last record
indexed, so it reaches the pages left. A record left behind that has the same value as that last one
is skipped. The default saved value, `latestTime`, does not reach those pages: it is the end of the
run, not a value of the last record. Nor does any such value when the API lists the newest first.

**Paging time limit.** A run also stops asking for pages once it has run for 3 times
`interval`, but not under 600 seconds and not over 3600 seconds. The limit is fixed (no
setting), counted from the start of the run (sign-in and discover included), and checked
before each next page is requested: a page already being received finishes. A slow API
therefore cannot keep one run, and the time range, going for hours. The run stops like
`page_limit` does: a `WARNING` (`stopped after 6 pages, 600 s into the run (the 600-second
paging limit per run); the API had more pages, which this run did not collect`), the run
still succeeds and the range moves on. The Inputs page says `Incomplete: stopped at the
600-second paging limit per run`, with the run's own number of seconds, or `Possibly
incomplete` as above. If `page_limit` is reached at the same time, it is the one logged
and shown. This is separate from the retry limit in "Retries", which only
decides whether a failed request is tried again. A test run has no paging limit of its own
(it has its own limits, see "Test run").

**Loops.** Every URL and cursor a run sends is remembered. A next-page value that
was already sent in the run (including `A, B, A`, and the first request's own value
of the cursor parameter) stops the run with a `WARNING` and the run succeeds, so the
same pages are not indexed again on every interval. For `rfc5988`, a next link equal to
the current request, or to the link named by `current_relation`, is a repeat too. The
Inputs page says `Possibly incomplete: stopped at a repeated next-page value`: some APIs
send such a value on their last page, and then nothing is missing; if there were more
pages, they are not collected later (with the exception under "Limits"). A repeat on the page that also reaches `page_limit`
or the paging time limit is shown as that limit, still `Possibly incomplete`.

**Next-page URLs are checked.** A followed URL must be `https://` and on the same host
and port as the first request, so a response cannot send your configured headers (an
API key, say) anywhere else. Any other URL fails the run with an `ERROR` that
says which rule refused it and never shows the URL; nothing more is requested.

**Page by page.** Events are written, and flushed to Splunk, after each page, and
only one page is held in memory at a time. If a request fails part-way (an HTTP
error, a timeout, a refused URL, a response that cannot be read), the pages already
indexed stay, the log has one `ERROR` that says which page failed (`failed on page
2: ...`), and the time range does **not** move: the next run starts the same window
again. A window may be repeated but is never lost. The records already indexed are
indexed again, on every interval for as long as the failure lasts, unless the request
asks by `${state.<key>}`, which can ask for less than the window: see "When it is
written" under "Saved state" for what a failed run saves. The end-of-run line gives the page count: `collector orders: GET 12 records,
3 pages in 1.2 s` (a run of one says `1 record, 1 page`).

## Results

* The response is parsed as JSON. With `data_field` set, the value at that path
  is used; otherwise the body. An array gives one event per element, anything
  else gives one event. Each event is the record as compact JSON, and its fields
  are extracted at search time.
* A response that is not JSON (or holds an integer of more than 4300 digits, which
  Python 3.11 and later refuse to parse) is indexed as one raw event, even when
  `data_field` is set.
* An answer that was cut off (fewer bytes than its `Content-Length`, or a
  chunked one without its end) is not indexed, not even the part that arrived:
  it fails as a closed connection does (see "Retries"). An answer that declares
  no length and is not chunked ends where the server closes the connection, so
  a cut in one cannot be seen.
* The event time is the time the run ended (`${latest}`). Time fields inside a
  record are not read.
* The source is `restcollector://<name>`; the sourcetype is `restcollector`
  unless the input sets another.
* A response larger than **16 MiB** is refused: nothing is indexed and the log
  says so. The limit is fixed.
* Control characters XML cannot carry are replaced with U+FFFD, so one odd
  response cannot make Splunk reject the whole stream.

### Response headers and event fields

Two settings add to each event. Both add only to a record that is a JSON object: a response that is
not JSON, and a record that is a number, text or an array, is indexed as it always was, and the run
logs one `WARNING` (`collector orders: 3 record(s) are not JSON objects, so event_fields and
response_headers were not added to them`). With both off, which is the default, events are exactly
what they were.

**`capture_response_headers`** (`true`) adds the headers of the response each record came from, as
an object under the reserved key `response_headers`, named in lower case:

```
{"id":"1","response_headers":{"content-type":"application/json","cache-control":"********","x-next-cursor":"c3"}}
```

* The value of a header is shown only for `Accept`, `Content-Length`, `Content-Type`, `User-Agent`,
  `Host` and the names in `safe_headers` (**Headers shown in full**). Every other value is the text
  `********`, whatever its name, so a `Set-Cookie` or a token header never reaches an index unless an
  administrator lists it in `safe_headers`. This is the same rule a test run applies without **Hide every
  value** (see "Test run", rules 1 and 2), run by the same code: a stored secret is replaced even in a shown header.
  List only headers that hold nothing private.
* A header that repeats has its values joined with `, `. At most 50 headers are added, and a value is
  cut to 1,024 characters.
* A key `response_headers` that the record already has is replaced.
* Search it with `| spath` or, as `KV_MODE = json` extracts it, by its path:
  `index=main sourcetype=restcollector | stats count by response_headers.content-type`.

**`event_fields`** adds a field to each event for each entry of a JSON array, for example
`[{"name": "region", "value": "${item.region}"}, {"name": "window_end", "value": "${latest|iso8601}"}]`.

* A name is 1 to 128 letters, digits or `_`, starting with a letter, so `_time`, `_raw` and the like
  cannot be overwritten. A name used twice, and `response_headers`, are refused. A field the record
  already has under the same name is replaced by the configured one.
* A value is a template (see "Templates and conditions"). It can use `${record.<path>}` (the record
  as it is indexed, with a discovered item's fields), `${response.status}`,
  `${response.headers.<name>}` (the header's name in any case, with the same hidden values as above,
  whether or not `capture_response_headers` is on), `${earliest}`, `${latest}` and, with a discover
  type, `${item.<field>}`. `${secret:...}`, `${token}`, `${username}`, `${password}` and
  `${state...}` are refused when the collector is saved, because anyone who can search the index can
  read an event.
* The value is always text (`"200"`, not `200`) and at most 8,192 characters.
* A template that fails for one event (a time filter on a value that is not a time, or a value over
  the limit) leaves that field out of that event only; the event is still indexed. The run logs one
  `WARNING` for each such field: `collector orders: event_fields: region was left out of 3 event(s):
  position 1: ...`. The message holds the reason and never a value.
* A bad template is refused when the collector is saved, naming `event_fields`, the entry and its
  field name, for example `event_fields: entry 1 (region): the value: position 3: ...`.

The **Test** button's sample shows both as they would be indexed, apart from what a test run hides
(see "Test run", "What is hidden").

## Saved state

With `state_tracking = true` a collector keeps a few values from the records it indexed and
reads them back on its next run, so it can carry on from where the last run stopped. It is off by
default, and with it off no call is made to the KV store and nothing about a run changes.

**Where it is kept.** In the KV store collection `restcollector_state` of this app: one record
per collector, and with a `discover_type` one per discovered item. The KV store survives
restarts; the collector's checkpoint file (which holds
only the time range, see "Time range") is local to one node and cannot be read by an endpoint.
The KV store has to be running where the input runs: a heavy forwarder with the KV store disabled
cannot use state tracking, and each run says so in `restcollector.log` and collects nothing.

**What is kept.** `state_update_expression` is comma-separated `key=path`. For each record that was
indexed, the key takes the value at the dotted path into the record, read as the path settings are
(see "Settings"): a number picks a list element (`items.0.id`), and a key with a dot in its name
(`@odata.etag`) can be typed as it is. The
record is what is indexed, so a discovered item's fields count (a discovered item without a plain
`id` is known by its whole text, or by a hash of it when that is over 512 characters). The path `_time` is the event's
time, which today is the end of the run for every event (see "Results"); a record field that is
itself called `_time` cannot be reached. The default is `latestTime=_time`: the end of the last
collect that finished with at least one record. A record without the path adds nothing. Values are text of at most 2048
characters (no control character but tab, and no unpaired surrogate such as a JSON `\ud800` with
no partner) or finite numbers; a boolean, object, list, longer text or text with an unpaired
surrogate is skipped, and the run logs one warning per key with the count. A collector keeps at most
24 keys, named with letters, digits, `_` or `-`, starting with a letter or `_`. A record holds at
most 24 keys and 64 KB, keys set through the endpoint included: a value that would put it over is
not saved, that key keeps its old value, the rest are saved, and the run logs a warning naming the
key (`state key cursor was not saved: it would put the saved state over 24 keys or 64 KB`).

**How a new value replaces the old one.** `state_merge_expression` is comma-separated `key=rule`,
and every key must be one of the update expression's. `greatest` and `least` keep the larger or
smaller of two numbers, or of two texts by code point; a value of the other kind (a number
against text) replaces the old one. `latest_written` keeps the newest value, and is the rule of a
key with no rule. The default is `latestTime=greatest`. Within a run the values merge record by
record; at the end the run's values merge into the record *as it is then*, not as it was read, so a
change or delete made through the endpoint while the run was going is respected (one that lands
between the run's last read and its write is overwritten).

A key read from the records with `greatest` or `least` needs an API that lists its values in order
over all the pages, not only inside one: the smallest (oldest) first for `greatest`, the largest
first for `least`. A run that succeeds saves the key whatever the order was; a run that fails
part-way does not always (see "When it is written").

Press **Test** to check: it says when values it read were not in that order (see "Test run"). If
the API has no way to list them so, do not ask it for records by that key. Ask by the run's time
range, `${earliest}` and `${latest}`, instead: the range does not move on after a run that fails.
(It does after a run that stops paging early, at a limit or a repeated next-page value, as that run
succeeds: see "Pagination".) Ids sent as text (`"9"`, `"10"`) are compared as text, so name a
field that holds a number. `latest_written` is for a cursor or token that the API itself hands
out, not a way round the order: with ids listed newest first it saves the last one the run read,
the oldest of them.

**Using it.** `${state.<key>}` is the saved value in the URL, parameter names and values, header
values and the body of the collect request, the same for every page of that collect, and empty on
the first run (`${state.cursor|default("0")}` supplies a first value). `${state}` without a key and
`${state.a.b}` are refused when the input is saved, and so is `${state.<key>}` with
`state_tracking` off. It is not available in the discover request or the sign-in settings: they
run before any item exists, and discovered items each have their own state. A value from a
response is sent as it is: put `|urlencode` on it in a URL, and `|json` on it inside a JSON
string in a body.

**When it is written.** After the events it describes were handed to Splunk, and only those: the
state is updated page by page as each page is flushed, and written when the collect ends. A run
that failed part-way (a page that answered an error, a stop) still writes what its earlier pages
indexed, and says so (`state saved for what was indexed before the failure`); the time range does not
move, so the next run covers the window again. A run that collected nothing writes nothing.
With discover each item has its own record, keyed by its `id` when it has a plain one (text, a
number or a boolean) and otherwise by the whole item, so an item whose other fields change keeps
its state; items never write each other's records, and one item failing does not stop the others'
state being saved.

**What a failed run does not save.** This is judged for each collect: with discover, an item that
finished saves all its keys, even when another item failed. For a collect that failed part-way, a key
read from `_time` is not saved, as it is the end of the whole window. A `greatest` key is saved only if the values indexed before the failure
rose at least once and no value read fell, and a `least` key only if they fell at least once and none
rose. A value that changed between number and text counts as out of order, and one record, or equal
values only, show no order. The reason: an API that lists the newest first has its highest value on
page 1, and after saving that, a request for what comes after it would skip everything the failed
pages held. A key that is
not saved keeps its old value (or stays unset), and the log has one line for it: `collector orders: state key newest was not saved after the
failure: the records read before it do not show that the API lists the smallest value first, which
greatest needs; the saved value is left as it was, so records may be collected again` (with discover,
one line per key, with the number of items when there is more than one). A `latest_written` key, a cursor for example, is saved
(unless it is read from `_time`). While the failure lasts, each run that asks from the old value
indexes the pages before it again.

The app can judge only the records it read, so records can still be lost when a run fails part-way
and what was read only happened to be in order. An API that sends the newest page first but sorts
each page oldest first looks in order until a second page is read: a failure on page 2 saves the
highest value of page 1, and the older pages are skipped. Do not use `greatest` with such an API (nor
`least` with the opposite). Two records that share a value, one on each side of the page break, look
in order too: an API that is then asked for what comes after that value never sends the second one.
Prefer a value that is unique, such as an id.

**When the store fails.** If the state cannot be read the run fails before sending any request
(`the saved state could not be read (the KV store answered HTTP 503); nothing was collected`, or,
before the restart that follows an install, that the KV store has no `restcollector_state`
collection yet). If
it cannot be written the run fails and the time range does not move (`the saved state could not be
written (...); the next run may collect this run's records again`). With discover either ends
the run. The log shows the HTTP status and never a key or a value.

**View, change and delete on the Inputs page.** An administrator opens **Saved state** on a
collector's row. The panel shows the record as JSON in a text box (with a discover type, one box for
each discovered item, 100 items at a time with **Show more**), when it was last written, and the keys
the collector keeps (the keys of `state_update_expression`). **Save** replaces the record with the
JSON in the box: it must be a JSON object of at most 64 KB, with keys the collector keeps, and the
page says what is wrong before anything is sent, and shows the server's reason when the server
refuses. **Delete saved state** (with discover, or when records are left over from another `discover_type`
setting, **Delete** for one record and **Delete all saved state**) asks first and says what it does: the
next run starts as a first run, so every `${state.<key>}` is empty (or its `|default`) and it may
collect again data it already indexed (for a record no run reads, see below: it says that deleting it
does not affect the next run). It cannot be undone, and it does not reset the time range (see "Time range"). **Refresh** reads the
state again; **Back to collectors** returns to the list. Typed changes that were not saved are asked
about before Back, Refresh or closing the page.

* A collector with no state yet shows an empty `{}` to type a first value into, and so does one that
  has only item records left over (see the next point); one with discover and no state says so and has
  no box, since an item's record needs the item.
* A run reads only the collector's own record when `discover_type` is `none`, and only each discovered
  item's record otherwise. A record the other setting left behind (an item's on a collector whose
  `discover_type` is now `none`, the collector's own on one that now has a discover type) is shown with
  "Not used by a run" and why. It can still be changed and saved (it counts again if the setting is
  changed back, for an item only if that item is discovered again), and each record then has its own
  **Delete**. For a record no run reads it asks first and says that runs do not use it, so deleting it
  does not affect the next run (also while state tracking is off or the settings do not parse); for the
  record a run does read it gives the usual first-run warning. With several records **Delete all saved
  state** appears, with its usual warning. A record is marked only while state tracking is on and its
  settings are valid, and only when the setting proves it unused: an item the API no longer returns is
  not marked. A reader without write access sees the note without the sentence about **Delete**.
* With `state_tracking` off, or state settings that do not parse, the panel says so, lists any state
  left over read-only, and lets you delete it; nothing can be saved, as a run would not use it.
* Saving or deleting is refused while a run of the collector is going (see below), because the run
  writes its values into the record when it ends and would overwrite a change, or bring a deleted
  record back. The panel shows a note when it sees a run.
* Saving is refused if the record changed after the page read it (a run, another person or a call to
  the endpoint wrote it): nothing is overwritten, and Refresh shows the current values.
* A user who can read the state but has no write access to the collector's input sees the panel
  read-only, with a note saying why; the endpoint refuses their changes with 403. Reading state
  stays limited to `admin`, `sc_admin` and `admin_all_objects` (see below), so a user with neither
  sees no **Saved state** action.

**The endpoint.** `/services/restcollector/state` (exposed through Splunk Web's proxy, `web.conf`), as the
signed-in user:

* `GET ?collector=<name>[&skip=N]` answers `{"collector", "records": [{"key", "item", "state",
  "updated"}], "more", "exists", "can_edit", "tracking", "discover", "keys", "running", "problem"}`,
  at most 100 records a call, `"records": []` when there is none. `item` is
  empty for a collector without discover and the item's text (a JSON string for a plain id) with it.
  `exists` is false for a name that is no collector (its leftover records are still listed), `can_edit` is
  true when the caller has write access to the collector's input, `tracking` is whether
  `state_tracking` is on and valid, `keys` the sorted keys of its update expression, `running` whether a
  run is going, and `problem` the text of an invalid state setting, or null.
* `POST {"action": "set", "collector": "<name>", "state": {...}[, "updated": <number>]}` replaces the
  collector's state (no merge: what you send is what is kept). With discover, add `"key": "<64 hex from
  GET>"` to change one item's record; without a key a collector that uses discover is refused, and so
  is a collector that does not exist. The values follow the limits above, and every key must be one
  the collector keeps: a stored key that an edited `state_update_expression` no longer keeps has to be
  removed before the next save. `updated` is the record's `updated` from the GET (or `null` when it had
  no record): the save is refused with 409 when the record has changed since. A caller that does not send
  `updated` is not checked.
* `POST {"action": "delete", "collector": "<name>"[, "key": "..."]}` deletes one record or all the
  collector's, and answers `{"deleted": n}`. The next run then starts as a first run: every
  `${state.<key>}` is empty. The collector's time-range checkpoint is not reset.

A wrong request answers 400 naming the key or field (never echoing a value), a key that is not the
collector's 404, a body over 128 KiB 413, and another method 405. A caller without write access to the
collector's input gets 403 on `set` and `delete`, and a change or delete while the collector is running
gets 409. Only `admin`, `sc_admin` and a role with `admin_all_objects` may read or change state (it can
hold an API cursor): any other role gets 403. The endpoint uses the
caller's own session, never a stronger one. Deleting a collector leaves its state record behind
until you delete it here.

**How a run in progress is seen.** With `state_tracking` on, each run leaves a small marker file
(three numbers: when it began, the latest it could still be going, and its process id) beside its
checkpoint under `$SPLUNK_HOME/var/lib/splunk/modinputs/restcollector`, and removes it when the run
ends. The latest time is the run's time limit (see "Retries"), or for a paged run its paging time
limit (see "Pagination") when that is longer, plus 600 seconds for a response still being received
and a minute of slack. Before each request that could still be going after that time (for example
one item of a collector with many discovered items, a request after a slow sign-in, or a request of
a collector with a long `request_timeout`), the run moves the time on to cover that request: the 600 seconds a request may take in all
(connecting, every redirect and the whole answer), plus three times the collector's `request_timeout`
or a minute, whichever is longer, for looking up the host name, which that limit does not hold, and
to spare. The endpoint treats a collector as running only while that file is there, before that
time, its process still exists, and the collector is enabled. Only the Splunk instance that runs the
input can see it: from a search head that does not run the input (a forwarder runs it), the endpoint
cannot tell that a run is going.

The example below asks for `order=asc`, the oldest first, because `newest` is kept by `greatest`: a
run that fails part-way can then save how far it got.

```
state_tracking = true
collect_url = https://api.example.com/events?order=asc
collect_params = [{"name": "after", "value": "${state.newest|default(\"0\")}"}]
state_update_expression = newest=sequence
state_merge_expression = newest=greatest
```

## Retries

Every request of a collector is retried by the same rules: the collect request and
each of its pages, the discover request and each of its pages, and the sign-in
request. They are set by the ten retry settings in the table above (`retry_type` to `retry_connection_reset`); each is
checked when the input is saved (a message that names the setting) and on every run.

* **What is retried.** An answer whose status is in `retry_codes` (`429` and `503` by
  default), a request that timed out (once, whatever `retry_limit` is), and a connection that
  was closed or reset before the response was complete (a cut-off answer, see "Results",
  included). A 2xx answer that arrived whole is never retried, and a 2xx code in `retry_codes`
  is refused when the input is saved. Every other status (a 400, 401, 404 or 500, for example)
  is an error at once.
* **What is never retried**: a TLS or certificate error (retrying cannot fix it, and it may
  mean someone is intercepting the connection), a host name that does not resolve, a refused
  connection, a redirect that is refused, and a response over the size limit.
* **The wait.** `backoff` waits `retry_interval_ms` before the first retry and multiplies by
  `retry_multiplier` for each later one (1, 2, 4, 8 seconds with the defaults), never more than
  `retry_max_interval_ms`. `static` waits `retry_interval_ms` every time. `disabled`, or
  `retry_limit = 0`, retries nothing (a timeout and a reset included).
* **Retry-After.** With `honor_retry_after` on, an answer in `retry_codes` that carries the
  header named by `retry_after_header` is waited for as long as it says, in whole seconds or as an
  HTTP date, instead of the computed wait. A server that asks for more than 20 seconds is not
  waited for: the run ends with an error that says how long it asked for, and the next scheduled
  run tries again. A value that cannot be read, or a date that has passed, is ignored and the
  computed wait is used. With `honor_retry_after` off the header is ignored.
* **The run's time.** A run, retries included, may take at most 90% of `interval`, and never more
  than 3600 seconds, so runs cannot pile up. A retry is made only if its wait plus one more
  `request_timeout` still fits; otherwise the run ends with an error that names the limit. With a
  short `interval` and the default `request_timeout` of 30 seconds there may be no room for any
  retry: raise the `interval` or lower `request_timeout`.
* **When it gives up.** A request that still fails is one ERROR line that names the request by
  its setting, never its address: `the server answered HTTP 503 to the collect_url request;
  gave up after 5 retries`. No event is written from an error answer's body, and the time range
  does not move, so the next run covers it again. Pages already indexed stay indexed.
* **In the log.** Each retry is one INFO line, for example `the collect_url request was answered
  HTTP 503; retry 1 of 5 in 1.0 s` (or `timed out`, or `lost its connection`; the request is
  `discover_url` or `login_url` for those). A run that succeeded after retries says so in its
  summary line (`GET 3 records, 2 retries in 5.1 s`).
* **A POST may be sent twice** when its connection is lost: the server may have acted on the
  first one (after a cut-off answer it has at least received it). Set
  `retry_connection_reset = false` for an API that cannot take that.
* **Stopping.** When the input process receives SIGTERM it stops: a wait ends at once, a request
  that is on the wire is abandoned, no further request is made and the page being written is
  finished. The run logs one WARNING (`stopped: Splunk asked the input to stop; the time range was
  not moved`) and the next run covers the range again.

The 401 that signs in again (see "Authentication") is separate: it is not a retry and does not
count against `retry_limit`.

## Discover

Discover works out a list of items first, then runs one collect per item, one after
another. `discover_type` chooses where the list comes from; with `none` (the default)
nothing changes and the collector makes the one collect it always did.

| `discover_type` | The items are |
| --- | --- |
| `item_list` | The entries of `discover_items`, a JSON array of text, numbers or objects: `["a", "b"]` or `[{"id": "x", "region": "eu"}]`. A list that is not valid JSON, has more than 1000 entries, or holds `true`, `false`, `null`, an empty text or a list is refused when the input is saved, naming the entry. |
| `json_response` | The records found in `discover_result`, a JSON value you type in, at `discover_data_field`. Everything about it is checked when the input is saved. |
| `http_request` | The records found in the response to `discover_url`. It is an ordinary request: the same URL rules (`https://` only, certificate verified), the collector's authentication, `request_timeout`, and `discover_method`, `discover_verb`, `discover_body`, `discover_params` and `discover_headers` that work as their `collect_` namesakes. `${earliest}`, `${latest}`, `${secret:<name>}` and `${token}` can be used in it; item fields cannot, because no item exists yet. |

**From a response to records.** `discover_data_field` is the dotted path of the
records in the response (blank: the response itself). A list gives one record per
element, an object or a single value gives one record, and `null` gives none.
`discover_response_format` says how the response is read and is checked against the
body alone, whatever the `Content-Type` says (only its character set is used); a body
that is not in that format fails discover:

* `json` (default): one JSON value.
* `ndjson`: one JSON value per line; blank lines are skipped, and a bad line fails discover naming its number. `discover_data_field` must be blank.
* `xml`: well-formed XML with no `DOCTYPE` (one is refused, which also rules out entities). The root element becomes an object: each child element becomes a field named after its tag, a repeated child becomes a list, an element that holds only text becomes that text, and an attribute becomes a field of the same name (a child element of that name wins). Namespaces are dropped from names. The text of an element that also has attributes or child elements is not kept. Walk to the records with `discover_data_field`: for `<items><item><id>a</id></item></items>` it is `item`. Nesting is limited to 64 levels and 200,000 elements.
* `text`: one item per line, trimmed; blank lines are skipped. `discover_data_field` and `discover_item_field` must be blank.

An `http_request` discover pages with `discover_pagination_type` and its 17 companions
(`discover_response_attribute`, `discover_page_limit`, and so on), which mean what the
collect settings of the same name mean (see "Pagination"). The collect pagination is
never used for discover, and a `discover_` setting left out is not copied from its collect
twin: it takes the default the setting's own entry in `inputs.conf.spec` gives (none for
`discover_pagination_type`, so a collector that pages its collect requests still makes one
discover request until `discover_pagination_type` is set). The next-page URL must be on
the host and port of `discover_url`.

**Items.** `discover_item_field` is a dotted path (`LogFile`, `log.file`) taken from
each record as the item; blank, the record is the item. A record whose item is missing,
`null`, an empty text or a list is skipped, and one `WARNING` per run says how many.
Items that are identical are collected once. An item is text, a number or a boolean
(a *scalar*), or an object. In the collect settings:

* a scalar item is `${id}`;
* an object item gives `${<field>}` for each of its top-level fields, and `${id}` is its
  `id` field.

Use `${id|urlencode}` for an item that goes in a URL path or query: an item is
whatever the API sent, and `../` or `&` in it would otherwise change the request.
It can only change which path on the host you typed, never the host. The URL needs
`https://`, the host and the port typed out before the first placeholder, as always. A
discovered value is not escaped for JSON by itself: put `|json` on one inside a JSON string
in a body (`{"id":"${id|json}"}`).

The names `earliest`, `latest`, `secret`, `token`, `state`, `username` and `password` always
mean the built-in value, never a field of an item of the same name. A collect setting that
uses a field an item does not have fails that item: `collect_url: uses ${region}, which this
discovered item does not have`. A field that is present but `null` comes out empty. With
`item_list` and `json_response` this is checked when the input is saved, for every item.

**Fields in events.** The top-level fields of an object item are added to every event of
that item's collect whose record is a JSON object, after the record's own fields: a field the
record has keeps the record's own value. A scalar item adds nothing, and neither does a
record that is not an object. `remove_discover_fields` lists the names (`*` matches any run
of characters, names are case-sensitive, at most 100) that are not added; they can still be
used in templates.

**Limits.** A run collects at most **1000** items (after skipping and removing repeats),
and each item is at most 65,536 characters as JSON; `discover_items` and
`discover_result` are at most 262,144 characters. More than 1000 items fails the run
before any collect, with the count and the cap:
`discover failed: found 1001 items, more than the 1000 a run can collect; nothing was collected.`
(For a paged discover the count is `at least` and discover stops asking for pages.) An item over the size
limit fails discover and says to take one value with `discover_item_field`.

**One after another.** The collect tasks run in order, one at a time; every task shares
the run's `${earliest}` and `${latest}`, every event's time is `${latest}`, and the collect
pagination applies to each item on its own (its own `page_limit`).
The paging time limit (see "Pagination") is the run's, not each item's: once it has passed, each
later item collects its first page only and, unless that page shows it is the last, logs a
`WARNING`.

When items stopped early, the Inputs page shows one warning for the whole run, with the number of
those items and each cause once: `Incomplete: 3 of 12 discovered items stopped at page_limit`, or, with two
causes, `... stopped at page_limit or the 600-second paging limit per run`. A discover request that
stopped early comes first: `Incomplete: discover stopped at discover_page_limit`. The word is
`Possibly incomplete` only when none of the stops shows that pages were left (see "Pagination"). A
run with a failed item shows its failure instead.

**When something fails.** A discover failure fails the run: one `ERROR`, no collect, the time
range not moved (`discover failed on page 2: ...` when it was paging). One failed collect task
does not stop the others: it logs one `ERROR` naming the item and the cause,
`collector orders: item 2 of 3 (id b): failed: the server answered HTTP 500 to the collect_url request` (the label is the
item's `${id}` when it has a plain one, printable ASCII, at most 64 characters, secrets masked;
otherwise only its number). Authentication that is refused, or an output that cannot be written,
ends the run instead, because every item would fail the same way. At the end:

| Outcome | Log line |
| --- | --- |
| Every item collected | `INFO collector orders: GET 6 records from 3 discovered items in 1.4 s` (`, 9 pages` before `in` when collect pages) |
| Some failed | `ERROR collector orders: 2 of 3 discovered items collected, 1 failed; 4 records; the time range was not moved, so the next run covers it again for every item` |
| No items | `INFO collector orders: discover found no items; nothing to collect` (the run succeeded and the range moves on) |

When any item fails the range does **not** move, so the next run covers the same window again
for every item, including the ones that worked: a window may be repeated but is never
lost. Only the first 50 failed items are listed; the summary says so.

Examples:

```
# Items from an API, one collect per item:
discover_type = http_request
discover_url = https://api.example.com/v1/logs
discover_data_field = files
discover_item_field = name
collect_url = https://api.example.com/v1/logs/${id|urlencode}/entries

# Objects from a fixed list; ${region} reaches the URL and, as a field, every event:
discover_type = item_list
discover_items = [{"region": "eu"}, {"region": "us"}]
collect_url = https://api.example.com/v1/${region}/orders
```

## Test run

A test run tries a collector without indexing anything and shows what was sent and received, so a
wrong URL, header or credential is found before the collector's first scheduled run. It is
available at `POST /services/restcollector/testrun` (through Splunk Web: `restcollector/testrun`) and
from the **Test** button on the collector form.

### On the collector form

The **Test run** section is under the Form and Configure as JSON views of the Add, Edit and Clone
forms, above Save and Cancel. It is not there for a person who may only see the collectors (the
endpoint refuses them too, with HTTP 403).

* **Earliest** and **Latest** are optional. Each takes a Splunk relative time (`-1h`, `-7d@d`,
  `-1mon@mon`, `now`; the units are seconds, minutes, hours, days, weeks, months and years, and `@`
  snaps back to the start of a unit; `@w` is a Sunday, as `@w0` is, and `@w1` is a Monday), an ISO 8601 time
  (`2026-12-01`, `2026-12-01T09:00`, `2026-12-01 09:00:00+02:00`, `2026-12-01T09:00Z`) or epoch seconds.
  A time with no `Z` or offset, and every snap, is in the time zone of your browser. A hint under each field shows
  the time it means as you type. Times before 1970 or after 2100-01-01 are refused, as is an Earliest that
  is not before Latest or, when Latest is blank, not in the past. A month
  or year step that lands on a day the month does not have carries over (31 March minus `1mon` is
  3 March), and `@q` is not supported. Blank fields test the range the next run would cover. The page turns what you
  typed into epoch seconds before it calls the endpoint.
* **Hide every value** is a tick box, off each time a form opens and not saved with the collector. Tick
  it to see what a test sends and receives without its values, for an API whose answers may hold secrets
  that the rules below do not recognise (see "Hide every value" for what is still shown). A result made
  with it says "Values are hidden in this result" above the requests.
* **Test** sends the settings as they are now, with the collector's name too when you are editing
  (so its saved checkpoint and state are read). Nothing is saved, the form stays open with what
  you typed, and a test does not make the form count as changed. While it runs the button is off and
  the page's status line says "Testing...". When it ends, the status line gives a finished test's
  outcome and the page's alert gives a failed one's; a new test or closing the form clears them.
* The form is checked first, as Save checks it: with a problem nothing is sent, each field is marked,
  and focus goes to the first (a missing name does not matter to a test). In the JSON view,
  JSON that cannot be read is listed as Save lists it, and valid JSON is tested as it says, without
  leaving the view.
* The result appears under the button and focus moves to its heading. It always starts with "Test
  run: nothing was indexed." When a cap or the 25-second limit ended the run early a second banner,
  "The test was cut short:", lists each cut. Then come the outcome ("Test finished: 3 requests, 57
  records." or "The test failed: ..." with a **How to fix** line), the range tested (in your browser's
  time), and every request. Each request has a summary line (what it was, its page and discovered item,
  "Retry #N" for a retry, the method, URL, status and time) and opens to show the request's URL, headers and body
  and the response's status, time and headers. The first request and every failed one start open.
  What the server cut is marked "(truncated at 1,024 characters)" or "(more headers not shown)". Last
  are the records that would be indexed ("20 of 57 shown"), the other notes and the run's warnings.
* What is shown is what the server hid secrets in (see below), drawn as text. How to fix names the
  section of the form to look at: the one holding the setting a message names, the account on the
  Configuration page for a failed sign-in, Retries for a busy API, Pagination from the second page on.
  For a connection that closed before the whole answer arrived it names no section: it says to check
  the API, and any proxy or load balancer between it and Splunk.
* When a setting changes, or **Hide every value** is ticked or unticked, after a result is shown, a note over the
  result says it is out of date.


The request is a JSON object with at least one of:

* `name`: a saved collector, tested with its stored settings and its account's secrets.
* `settings`: the settings of a collector as the form sends them (names and text values, as for a
  save), for one that is not saved yet. With a `name` too, these settings are tested instead of the
  stored ones, and the collector's saved time range and saved state are the ones read.

and optionally `earliest` and `latest` (epoch seconds, as numbers or as digits in text, 0 up to
2100-01-01). Both: that range. Only `earliest`: up to now. Only `latest` (after 0): one interval
back from it. Neither: the range the collector's next run would cover (from its checkpoint, which is only
read), or one interval ending now for a collector that is not saved.

It may also hold `hide_values`, `true` or `false` (the default): `true` asks for an answer that hides values
(see "Hide every value"). Anything else, `"true"`, `1` and `null` included, is refused with HTTP 400 and nothing is
sent to the API.

The test runs the same code as a real run: it signs in, runs discover and the first collect
requests, with the same templates, pagination, retries, redirects and the same HTTPS-only and
endpoint rules. It differs in what it limits and what it does not do:

* **Caps.** At most 3 discovered items (the first 3), 2 pages of each discover or collect task and
  20 sample records. Each cap that stopped something is said in `notes` ("Discover found 12 items;
  the test collected the first 3.", "Stopped after 2 pages of collect_url: the run would ask for
  page 3.", "20 of 57 records are shown."); no request is sent only to find out that another page
  exists.
* **Nothing at the next-page attribute.** With `response_body` or `response_header`, a first
  response that has nothing at `response_attribute` may be the only page, or the name may be wrong.
  This does not fail the test. `notes` says: "Paging stopped after page 1 of collect_url: the first
  response had nothing at response_attribute. This may be the only page; if the API has more, check
  response_attribute." "Nothing" means that the key or the header is not there. With
  `response_body`, a `null` higher up the path (`"meta": null` for `meta.paging.next`) counts as not
  there, and so does a body with no names to look in (a list, a single value or, for the collect
  request, anything that is not JSON). A discovered item is named (`... of collect_url for item 2 of
  3 (id b): ...`; by number alone with **Hide every value**), and the discover request gets the same
  note, naming `discover_url` and `discover_response_attribute`. It is not a cut, so it is not in
  `cut_short`. There is no note when the value is there but `null` or empty, when page 1 ends paging
  for another reason (`last_page_expression` is true, or the page holds no records and
  `stop_on_empty_results` is on), or with the other pagination types. A scheduled run logs nothing
  of this.
* **Records against a key's order.** A `greatest` or `least` key read from the records needs an API
  that lists the values in order over all pages (see "Saved state"). When values the test read went
  against that order, `notes` says, for a key `newest` kept by `greatest`: "State key newest: the
  records are not in the order greatest needs: the smallest value first, over all pages. In another
  order, a run that fails part-way or stops at a page limit can make the next run skip records or
  collect some again. Ask the API for that order, for example with a sort parameter." A `least` key
  asks for the largest value first. When the values out of order were text, it adds "Text is
  compared character by character, so the text 10 comes before the text 9. For numbers sent as
  text, name a field that holds a number in state_update_expression instead." When the values change
  between number and text, it says "State key newest: its values change between number and text,
  which greatest cannot compare, so the saved value can be the wrong one. In
  state_update_expression, name a field that is always a number or always text." (after the words
  about order, when a test found both). There is one line for each key. With discover it gives the
  number of items it happened in (`State key newest (2 discovered items): ...`), and each item's
  records are judged on their own. The saved value is not compared with the records. There is no
  note when no value read went against the order or changed its kind (one record, or equal values,
  cannot), for a key read from `_time`, for a `latest_written` key, or with `state_tracking` off. It
  does not fail a test, a test that failed keeps it, and it is not a cut, so it is not in
  `cut_short`. A test reads at most 2 pages of each collect task, for at most 3 discovered items, so
  no note does not prove that the API keeps the order. A scheduled run that succeeds logs nothing of
  this; for one that fails part-way, see "Saved state".
* **Time.** The whole test, secrets read included, has 25 seconds, because Splunk Web gives up on
  a call to splunkd after about 30. Each request's timeout is cut to the time left, a retry wait
  that would end past the limit is not made, and a test that runs out says "The test stopped at its
  25-second limit." with the requests made so far. A request the limit ended says "the server did not
  answer before the test's 25-second limit"; one that reached its own `request_timeout` first says
  "the server did not answer in time (see request_timeout)", as a run does.
* **Nothing is written.** No event is indexed, no checkpoint or last-run record is written (the
  Inputs page's "last run" does not change), saved state is read and never saved, and the run's
  log lines are not written to `restcollector.log`: its warnings and errors are returned as
  `messages`. The endpoint writes one audit line there, with the caller, the collector's name
  and the counts, never a setting or a value. One exception is the same as a real run's: an OAuth
  account with Rotate refresh token saves the new refresh token, because the server may have
  invalidated the stored one.

The answer holds `ok`, `message` ("Test finished: 4 requests, 57 records." or why it failed),
`range`, `exchanges`, `records` (the first 20, each with `text` and `truncated`), `records_total`,
`notes`, `cut_short` (the notes that say a cap or the time limit ended the run early; each is also in `notes`), `messages`
and `values_hidden` (`true` when the request's `hide_values` was `true`). The **Test** button draws no result from an
answer, and says it cannot read it, when it asked for hidden values and `values_hidden` is not `true`. Each exchange is one request: its `stage` (`authentication`, `discover` or
`collect`), `setting` (`login_url`, `token_uri`, `refresh_url`, `discover_url` or `collect_url`),
`item` (`item 2 of 3` while collecting a discovered item), `page`, `retry` (0, or N for "Retry #N"),
the `request` (`method`, `url`, `headers`, `body`, and `truncated` naming what was cut), the
`response` (`status`, `elapsed_ms` and `headers`; none when no whole answer came) and an `error` in the
same fixed words as the log, except for a request the test's limit ended (see Time). A 4xx or 5xx
answer has both its response and an error.

**What is hidden.** It is done on the server, in this order, and then each URL, header value, body
and record is cut to 1,024 characters (so a secret cut in half by the limit is never shown in part).
These are the rules of a test without **Hide every value**. With it, rule 1 still applies, and each text is
then shown as "Hide every value" (below) says in place of rules 2 and 3:

1. Every secret of the collector's account (every one it stores, whether the run used it or not)
   and every token, refresh token, Basic credential, assertion and signature the run learned is
   replaced by `********` wherever it appears: in the URL and query, headers (even a shown
   one), request body, response headers, sample records, notes and messages, including its
   URL-encoded, JSON-escaped, XML-escaped (`&amp;`, `&#38;`, `&#x26;`), base64 and hex forms. Whichever
   characters the server escapes, each is read, also when one escape stands inside another (XML in
   a JSON field, say), up to two deep. Base64 is found with its `=` padding or without it, in the
   standard alphabet (`+` and `/`) or the URL-safe one (`-` and `_`). The base64 is also that of the
   URL-encoded and JSON-escaped forms and of its own base64, and hex is found in lower or
   upper case. So is a chain of
   `urlencode`, `base64` and `json` that a template applies to a secret, `${token}` or
   `${password}`, as in `${secret:key|base64|base64}`. The lines of a Google service account's
   private key, which is never sent, are looked for only as they are (in either alphabet, as each
   line is itself base64), URL-encoded, JSON-escaped and in base64. Not looked for: base64 that is
   broken over several lines, and, other than a Basic credential, the base64 of a longer text that
   holds a secret (a whole request body, say). A secret of any length is
   hidden, even one to three characters, so a test of an account with a very short secret may show a lot of `********`.
2. Every header value is `********` except `Accept`, `Content-Length`, `Content-Type`,
   `User-Agent` and `Host` (any case) and the names in the collector's `safe_headers`. `safe_headers`
   cannot show a value that holds a secret: step 1 still applies. `capture_response_headers` uses this
   rule for the headers it indexes (see "Results"). With **Hide every value**, `safe_headers` shows
   nothing more in a test run.
3. A field of a JSON or form-encoded body, of a query string, or of a sample record whose name,
   ignoring case, contains `password`, `passwd`, `secret`, `token`, `api_key`, `apikey`,
   `authorization`, `private_key` or `privatekey` (a `-` reads as `_`, and so do one or more spaces or
   tabs between the two words of `api_key` or `private_key`, as in `API key`) is `********`, however
   deeply it is nested, so `access_token`, `client_secret`, `next_token` and `privateKey` are hidden
   too, also in JSON that a URL or a form holds as a parameter (see "JSON in a parameter" below). So
   is `private_key_id`, though it only says which key it is. In text that is neither JSON nor a
   form (plain text, XML), the same goes for the value of a `name: value` or `name=value` pair (after
   `:`, the rest of the line, so `Authorization: Bearer abc` hides both words; after `=`, up to a
   space; a value in quotes, to its closing quote, or further when text is glued to that quote, see below); a
   query string's `;` separates fields as `&` does.
   Every such name counts, also one that follows another on the same line (`Error: password: abc` is
   shown as `Error: password: ********`), and one nested in another in several lines of JSON or in
   JSON that is not quite valid. In a tag, so does an attribute of such a name, with a namespace
   prefix or without one, to the end of the text when its quote is never closed
   (`<wsse:User wsse:Password="abc"/>` is shown as `<wsse:User wsse:Password="********"/>`);
   `xmlns:token="urn:x"`, which names a namespace, is shown.

   A name with a space, as APIs give for display (`API key`, `Private key`), is hidden as `api_key`
   and `private_key` are: as a JSON field, in a name and value pair or a `name: value` pair, and as a
   form field or a link's parameter (`?API+key=abc`, `?API%20key=abc`), also inside a longer name such
   as a JSON field `API key id`. A name in no quotes in plain text takes in a space only between the
   two words of the listed name: `RapidAPI key: abc` is hidden, `API key id: abc` is shown. A line
   break between the two words does not count, and `Access key` is not on the list. Words after such
   a name cannot be told from a value, so in a sample record or a request body `see the docs for the API key: it is on page 2` is
   shown as `see the docs for the API key: ********`. There, too, the tag `<api key="abc"/>` reads as
   `api key=`, so its value is hidden. A name in no quotes with a space does not begin another field
   (see the list below): `password: abc, API key: def` is shown as `password: ********`.

   In text that is neither JSON nor a form, and in text a JSON string holds, a name also counts as
   Markdown writes it, with a backslash before its `_` or `-`: `private\_key: abc` is shown as
   `private\_key: ********`.

   In a sample record and a request body, a private key block is one `********` whatever name it stands
   under, or none: from its `-----BEGIN PRIVATE KEY-----` line to the next `END` line of a private key, both lines
   included. So are the `RSA`, `EC`, `ENCRYPTED` and `OPENSSH PRIVATE KEY` blocks, the `PGP PRIVATE KEY BLOCK` and
   ssh.com's `---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----`. The block's line breaks may be real ones or written as
   `\n` in a JSON string, and it may stand in an XML element or be percent-encoded in a form. Where a JSON list
   holds one line of the key in each item, each of those items is `********`. Certificates and public keys are
   shown.

   With no `END` line (an answer cut short, say), all behind the `BEGIN` line is hidden to the end of the text.
   Inside a JSON string, an XML element or a form field, it is hidden to the end of that value only, so the other
   fields can still be read; where it is not certain that the value ends, the rest of the text is hidden. So it is,
   outside a text that is whole JSON, when a value holds nothing behind the `BEGIN` line, since the key may follow
   it line by line. A form field that holds percent-encoded JSON is hidden to the end of the field. In a JSON list,
   every text item behind one that ends in the `BEGIN` line is `********`, up to the first item that is not text.

   Not found this way: a key written as base64 or hex of the whole block, a key with no `BEGIN` line (a PuTTY
   file, a JSON Web Key) and a key whose lines arrive as separate records or, in JSON, each in a field or an
   object of its own. Tick **Hide every value** for an API that answers like that. URLs, headers and messages
   are not searched for key blocks.

   A list or an object behind such a name is hidden whole, also as Python, JavaScript or Java writes one:
   `{'token': {'a': b'x', 'b': 'y'}, 'user': 'bob'}` is shown as `{'token': ********, 'user': 'bob'}`,
   and `Session(token=Token(id=5, key='x'), user='bob')` as `Session(token=********, user='bob')`.
   When its bracket is never closed, all that follows is hidden, since that cannot be told from an
   answer that was cut off; so it is when a name and its value are both in quotes and the value's never
   end. After `=`, brackets behind a value and a space are not part of it: `token=abc (code=401)` is
   shown as `token=******** (code=401)`. A value after `=>`, as Ruby, Perl and PHP print it, is hidden too:
   `"password" => "abc"` is shown as `"password" =********`. So is one behind a name in square
   brackets, as PHP's `print_r` and `var_dump` print it: `[password] => abc` is shown as
   `[password] => ********`, to the end of the line, and a list or an object there whole. Of a
   `print_r` value of several lines only the first is hidden.

   A password may hold `,`, `;`, `&`, `}`, `]`, `<` or `>`, so in a value that is not in quotes these
   are hidden with it, also at its start. The value ends early only where what follows is clearly
   something else:

   - another field, a name with its `:` or `=`, after `,`, `;` or `&` (or `&amp;`, `&#38;`, `&#x26;`):
     `{password: abc, user: x}` is shown as `{password: ********, user: x}`;
   - a closing tag or `<br>`, as in `<b>password: abc</b>`;
   - a `}` or `]` that closes a bracket opened before the name, followed by a space or the end of
     the text (a `,`, `;` or `.` may come between), a closing tag, or another field or bracket, as in
     `[password: abc] logged in`;
   - the `>` of a tag the name stands in, as in `<r password=abc>`.

   So a remark after the value on the same line is hidden with it (`password: abc, see the guide` is
   shown as `password: ********`). A password that itself reads like one of the cases above is cut
   there, and what follows is shown: of `password: ab&user=cd` the `&user=cd` stays. The same goes
   for a password with a closing tag or `<br>` in it, and inside brackets for one with a `}` or `]`
   in the places above (`{password: ab} cd}` is shown as `{password: ********} cd}`).
   A value on the line after its name is shown, unless the name is in double quotes and followed by
   `:`, as in JSON, or is followed by `=>` (for a name in square brackets, only as `var_dump` prints it).

   A value in quotes ends at its closing quote when what stands straight behind that quote is clearly
   something else:

   - a space, a line break or the end of the text, also after a `.`, `:`, `,`, `;` or `&`;
   - another field or a quoted text after `,`, `;` or `&`, or another field after `|`, as in
     `password="abc",user=bob`;
   - `]]>`, one closing bracket and then an opening one (`}{`), a closing tag or `<br>`;
   - the end of the tag it stands in, as in `<r password="abc"/>`;
   - a field with no separator before it: a name in quotes with its `:` or `=`, or a bare name with `=`
     and a value in quotes (`password="abc"user="bob"`).

   Closing brackets and quotes may stand before the first four, as in `f(password="abc") ok`. Anything
   else there is taken for the rest of a password that begins with a quote, and is hidden with it, as
   far as a value without quotes goes: after `=`, to the next space; after `:` or `=>`, to the end of
   the line; in both, no further than the places in the list for values without quotes above. When
   nothing but closing brackets, quotes, `/` and `?` stands between the closing quote and that place, it
   stays shown. So
   `password="abc"def id=5` is shown as `password="******** id=5`, and `password: 'abc'def` as
   `password: '********`. That hides harmless text glued to a quote too: `password: "abc"<i>note</i>` is
   shown as `password: "********</i>`. Text after a space is not part of the value and is shown:
   `password: "abc" def` is shown as `password: "********" def`.

   In text that is neither JSON nor a form (and in XML carried inside JSON, see below), all that an
   XML element of a sensitive name holds is one `********`: text, CDATA sections, comments and other elements with their attributes, as a JSON
   field of that name hides all it holds. A namespace prefix is not part of the element's name
   (`<s:Token>` is a `Token`). `<token><value>abc</value></token>` is shown as `<token>********</token>`, and a
   list inside `<tokens>` is hidden whole. The element's own opening tag, attributes included, is
   read as the rest of the text is, and `<token/>` and `<token></token>` hold nothing. The element
   ends at its own closing tag: not at that of an element of the same name inside it, nor at one
   written in a comment, a CDATA section or a `<?...?>` instruction. Where a text closes a `<token/>`
   all the same, as HTML can, what stands between is hidden: `<token/>abc</token>` is shown as
   `<token/>********</token>`.

   An element of such a name that is never closed is hidden to the end of the text, also when other
   tags follow it, since it cannot be told from an answer that was cut off. That includes one whose
   closing tag is half written or in another case, or stands in a comment or CDATA section that is
   never closed. The same goes for a sensitive name in angle brackets that nothing closes in ordinary
   text, a comment or a CDATA section: `send <token> in the <b>header</b>` is shown as
   `send <token>********`. A text without spaces or closing tags that begins with such a tag and a `=`,
   as in `<token>=abc&page=2`, is read as a form: only that field's value is hidden. An unclosed
   element inside another sensitive element ends with that one, and what follows is shown.

   **A name and its value in two places.** Configuration and settings APIs often give a setting's name
   in one place and its value in another. In a sample record and a request body, when such a name is on
   the list above, the value is `********` and the name stays readable, so you can see which setting was
   hidden. These are read:

   - two fields of one JSON object, in either order: `{"name": "password", "value": "abc"}` is shown as
     `{"name": "password", "value": "********"}`, whether the value is text, a number, a list or an
     object;
   - two attributes of one tag: `<property name="password" value="abc"/>` is shown as
     `<property name="password" value="********"/>`;
   - an element that names itself in an attribute, all it holds: `<entry key="api_key">abc</entry>` is
     shown as `<entry key="api_key">********</entry>`. An `id` or a `label` attribute does not name an
     element this way (`<div id="token-list">` keeps what it holds). Of an element HTML never closes
     (`<input name="password">`), only the text up to the next tag is hidden;
   - two elements side by side, in either order:
     `<property><name>password</name><value>abc</value></property>` is shown as
     `<property><name>password</name><value>********</value></property>`.

   The field, attribute or element that holds the name is called `name`, `key`, `id`, `label` or `k`,
   or one of `parameter`, `param`, `property`, `prop`, `attribute`, `attr`, `setting`, `option`,
   `config`, `header`, `field`, `variable`, `var`, `env`, `item`, `tag`, `entry` and `cookie`, alone or
   before `name` or `key` (`ParameterKey`, `header_name`). The one that holds the value is called
   `val`, `v`, `content`, `default` or `#text`, or its name ends in `value` or `values` (`newValue`,
   `stringValue`). Case does not matter, and a JSON field's may begin with `@`. Pairs are read inside
   a JSON string too, and in JSON that is not quite valid: a comma missing or one too many, a stray
   quote, a name or a value in no quotes (`{"name": password, "value": abc}`). The fields' own names
   may be in single quotes, as Python prints them (`{'name': 'password', 'value': 'abc'}`), in no
   quotes (`{name: "password", value: "abc"}`), or lack one of their quotes. When the text stops
   inside an object, a tag or an element before a name was read there, its value is hidden, since the
   missing name may be on the list: `{"value": 5, "unit": "ms"`, never closed, is shown as
   `{"value": ********, "unit": "ms"`. An `id` or a `label` read there does not count.

   Not read as pairs: a list of two (`["password", "abc"]`), field names in no quotes outside `{` and
   `}`, such as YAML lines, fields written with `=` or `=>` (`{name=password, value=abc}`),
   `name=password&value=abc`, the `<key>` and `<string>` of a property list (plist), a name and a
   value in two different objects, an element that holds the name inside a further element, an element
   beside the name that gives the value in an attribute (`<name>password</name><value is="abc"/>`), any
   pair in a header, and, other than in JSON (see "JSON in a parameter" below), any pair in a URL, a
   message or a body sent as a form. A secret under a field that names
   the name (`{"name": "My token", "key": "abc"}`) is shown too.

   A string of a JSON body or sample record (a value or a field's name) is read for the same names,
   since APIs often wrap JSON, XML or a log line in one:

   - **JSON text** in the string: the whole value of a field of such a name is `********`, whether it
     is text, a number, a list or an object. `{"payload":"{\"password\":\"abc\",\"id\":5}"}` is shown as
     `{"payload": "{\"password\":\"********\",\"id\":5}"}`. JSON packed into further strings is read
     up to eight strings deep (percent-encodings count too, see "JSON in a parameter" below); below that, a
     string that holds more escaped text is hidden whole.
   - **A name and its value in two places**, in JSON or XML, by the rules above:
     `{"payload":"{\"name\":\"password\",\"value\":\"abc\"}"}` is shown as
     `{"payload": "{\"name\":\"password\",\"value\":\"********\"}"}`.
   - **A `name: value` or `name=value` pair**, by the rules above: `{"note":"Error: password: abc"}`
     is shown as `{"note": "Error: password: ********"}`. Words after such a name cannot be told from
     a value, so `{"error":"Invalid token: expired"}` is shown as
     `{"error": "Invalid token: ********"}`. A link keeps its own rule (below), so
     `?token=abc&page=2` still shows `page=2`.
   - **XML**, as an API that wraps XML or SOAP in JSON sends it. All that a sensitive element holds
     is `********`, and so is the value of a sensitive attribute of any tag:
     `{"payload":"<r password=\"abc\"><token>def</token></r>"}` is shown as
     `{"payload": "<r password=\"********\"><token>********</token></r>"}`. The attribute's value may
     be in double quotes, single quotes or none. An element that is never closed, or an attribute
     whose quote is never closed, is hidden to the end of that string, and the document's other
     fields stay readable. So `send <token> as a header` in such a string is shown as
     `send <token>********`, and in `<token>=abc&page=2` all that follows the tag is hidden.

   XML written with `&lt;` and `&gt;` is not read as XML. A body that is not one JSON document (several lines of JSON, or nearly valid
   JSON) is read by the rules for plain text as well, so an element or an attribute's quote that is
   never closed there can hide all the rest of the body.

   The same names are looked for in the parameters of a link held in a URL, a request body, a
   sample record, or a message or note (which can name a discovered item that is a link): in a JSON value or field name, a form value, XML or plain text, a full or relative
   link or what follows its `#`, also percent-encoded inside another parameter
   (`next=https%3A%2F%2F...`). Only the parameter's value is `********`, so
   `/items?page=2&access_token=********` can still be read. In plain text or XML the `name=value`
   rule above can read the parameter as well and hide more: `GET /x?token=abc&flag` is shown as
   `GET /x?token=********`. The link's value ends at the next `&`, `;` or
   `#` (encoded as the link itself or a link around it is), at a space, `"`, `<` or `>`, at the `'`
   that closes a quoted string, or at a `)` that ends a word, so a comma right after it is hidden
   with it. A value written in double quotes, as in `?token="a&b"`, normally ends at its closing
   quote instead. In a request body and a sample record, text glued behind the closing quote of such a
   value, or of one in single quotes, is hidden with it as described above, though never past a `#`:
   `GET /x?token="abc"def&page=2` is shown as `GET /x?token="********&page=2`, and `GET /x?token="abc"&flag`
   as `GET /x?token="********`. In a message or note, text behind a closing double quote is shown. A parameter whose name is not on the list, a signature called `sig` for one, is shown. A header you list in `safe_headers` is shown under rules 1 and 2 only, so a token in
   a `Link` header shows among the response's headers; the same header captured into a record
   (`capture_response_headers`) is hidden in the sample.

   **JSON in a parameter.** Some webhook senders put a whole JSON document in one form field, and some
   APIs take a JSON filter in the query string. Percent-encoded JSON is read wherever the text above is
   shown, header values apart: in a URL (query, fragment or path), a request body, a sample record, a
   link, and a message or note. Inside it the rules for JSON in a string (above) apply, a `+` reads as a
   space, and only the sensitive value becomes `********`; the rest stays encoded, as it was sent. So
   `filter=%7B%22password%22%3A%22abc%22%2C%22id%22%3A5%7D` is shown as
   `filter=%7B%22password%22%3A%22********%22%2C%22id%22%3A5%7D`.

   - It is read encoded up to eight times, each JSON string around it counting as one of the eight. A
     parameter encoded more often than that, which may hold JSON, is hidden whole, up to a `?` or `#` left
     unencoded straight behind a closing bracket, where a URL's path or query can end.
   - JSON written out without encoding is read in the same way in a URL and in a body sent as a form:
     `?filter={"password":"abc"}` is shown as `?filter={"password":"********"}`, also when the password
     holds a `&`. In a message or note it is read when a quote follows its `{` or `[`.
   - JSON encoded in part is read as well, in all these places: one whose quotes or brackets were left as they
     are while a colon, space, comma, backslash or letter was encoded. `filter={"password"%3A"abc"}` is shown as
     `filter={"password"%3A"********"}`. In a message or note this too needs a quote
     behind its first `{` or `[`.
   - Where encoded JSON is cut off, or never closed, in a sensitive value, all up to the next space,
     quote, `<` or `>` is hidden, the parameters behind it included: their end cannot be told from the
     value's. In a message or note, an item's link that was cut off inside JSON written out hides the
     rest of that line, the failure text included; the request's own row still shows its status.
   - In a URL and in a form, a parameter is read whole. In other text (a string of a JSON record, a line of
     plain text, a message) a space, quote, `<` or `>` that was left unencoded ends the parameter, as it
     ends a link, so the rest of a password behind one is shown:
     `see /x?p=%7B%22password%22%3A%22ab cd%22%7D` is shown as `see /x?p=%7B%22password%22%3A%22******** cd%22%7D`.
   - An `&` that was left unencoded inside a value may be the end of the parameter. When the first one stands in
     the value of a name and value pair whose name has not been read before it, that value is hidden:
     `p={"value":"a&b","unit":"ms"}` is shown as `p={"value":"********","unit":"ms"}`.
   - Only JSON is read. A `name: value` line or XML that is percent-encoded outside JSON is shown, as in
     `note=password%3A+abc`.

   A real run requests links and indexes the records as the API sent them (plus `response_headers`
   and `event_fields` when set); a test shows the above hidden, so a sample is not what the index
   would hold. A body that is not text shows only its size, and one nested too deeply to be checked
   is not shown.

**Hide every value.** The rules above find a secret by its value, its field's name or, a private key, the
line that begins it, so an API that writes
one in a way they do not read shows it. **Hide every value** on the collector form (`hide_values` on the
endpoint) does not depend on recognising one: a result made with it shows names, and the lists and objects of
JSON, with `********` for values.

* **A sample record or request body** keeps its field names only when the whole of it is a JSON list or
  object, or it is a request body sent as `application/x-www-form-urlencoded`. In JSON the lists, objects and
  field names stay, and every text, number, `true`, `false` and `null` is `********`: JSON or XML written
  inside a field is one `********`. A form keeps its parameter names, with `********` for each value. A
  parameter with no `=`, one ending in `==`, one that reads as a token padded with one `=` (a length of 12, 16,
  20 and so on, with a digit), and one whose name, decoded, holds a quote, `<`, `>`, `{`, `}`, a backslash,
  `=`, `&`, `?` or `#` is hidden whole, since it is most likely a value. A token padded with one `=` that is
  shorter or holds no digit reads as the name of an empty parameter, and is shown.
* **Anything else** (XML, plain text, broken JSON, one JSON value such as `"abc"` or `5`, a form written with
  an unencoded space, quote, backslash, backtick or one of `<>{}|^`) is one `********`. So is a record nested too deeply to be read. An empty
  body stays empty, and a body that is not text shows only its size.
* **Headers**, of requests and responses: every value is `********` except `Accept`, `Content-Length`,
  `Content-Type`, `Host` and `User-Agent`, which are shown as usual. `safe_headers` shows nothing more.
* **URLs** keep the scheme, host, port and parameter names (a parameter that a form would have hidden whole,
  above, is hidden whole here too). A part of the path (between two `/`) is shown only
  when the URL setting the request is made from (`collect_url`, `discover_url`, or the account's sign-in or
  refresh URL) holds the same part, typed out with no placeholder; every other part, each parameter's value and
  what follows `#` is `********`. The path of a Google service account's token address comes from its key, not
  from a setting, so it is hidden.
* **Discovered items** are named by number alone (`item 2 of 3`), without the id.

**Still shown:** field, parameter and header names, so an API that uses a secret as a name shows it (a secret
the account stores is replaced even there); the five headers above; the host and the typed parts of a path; how
many records and list entries there are; status codes, counts and times (a wait the API asked for included);
and the app's own messages, notes and errors, with the sign-in error code where it is one the app knows.

**Who may use it.** The endpoint uses your own Splunk session for every call to splunkd, and
refuses a caller without `admin`, `sc_admin` or the `admin_all_objects` capability (the same check as
changing a collector) with a 403 before any secret is read or request sent. It answers 405 to a GET,
401 without a session, 404 for an unknown collector, 409 for a name held by two apps, 413 for a body
over 4 MiB and 400 for anything a save would refuse, naming the setting (a URL that is not `https://`
included), for an unknown key, for a `hide_values` that is not `true` or `false`, or for a time that is not a
whole number of seconds.

## Accounts

An account holds the credentials of one API: an authentication type (`none`, `basic`, `token`, `login`, `oauth`,
`google_service_account` or `hmac`), that type's settings, and its secrets. It is defined once, and each collector names
it with `account = <name>`, so the same credentials are not typed again for every collector
that calls the API, and rotating a password is done in one place. A collector with no
`account` is not authenticated.

**Where it is kept.** The settings are one stanza of `restcollector_accounts.conf` (see
`README/restcollector_accounts.conf.spec`); the secrets are in `storage/passwords` under this
app, with the realm `restcollector_account_<name>` and the secret's name as the user name:
`password` for the password of `basic` and `login`, `api_token` for the token of `token`, `client_secret` and `refresh_token` for `oauth`,
`service_account_key` for the key of `google_service_account`, `hmac_key` for the key of `hmac`, and any other name for a secret you use
through `${secret:<name>}` (an API key, for example). A secret is never in a conf file. The
conf and the secrets can be read and changed only by `admin` and `sc_admin`
(`metadata/default.meta`). A collector reads only its own account's realm, so `${secret:<name>}`
can no longer reach the credentials of another account.

**Names.** 1 to 64 letters, digits, `_` or `-`, starting with a letter or digit; `default` is not
allowed, and a name that differs from an existing one only in case is refused. A name is always
matched exactly, case included: `account = Orders_API` does not find `orders_api`, and neither
does `/accounts/Orders_API`. There is no rename: create the new name, point the collectors at
it and delete the old one.

**The endpoint.** The Accounts tab of the Configuration page is the usual way to manage accounts (see
"Pages"). The app's REST endpoint does the same for scripts: call it on the
management port, as an `admin` or `sc_admin` (through Splunk Web it is
`/splunkd/__raw/services/restcollector/accounts`, with the usual CSRF token for a POST). Calls are
JSON, and a call is made with the signed-in user's own permissions:

| Call | Does |
| --- | --- |
| `GET /services/restcollector/accounts` | `{"accounts": [...]}`, sorted by name; `{"accounts": []}` when there are none. |
| `GET /services/restcollector/accounts/<name>` | `{"account": {...}}`; 404 `No account named <name>. Create it first, or check the name.` |
| `POST /services/restcollector/accounts` with `{"action": "create", "name": "orders_api", ...}` | Creates the account: 201 with `{"account": {...}}`. |
| `POST /services/restcollector/accounts/<name>` with `{"action": "update", ...}` | Replaces the account's settings: 200 with `{"account": {...}}`. |
| `POST /services/restcollector/accounts/<name>` with `{"action": "delete"}` | 200 `{"deleted": "<name>"}`, or 409 when a collector uses it. |

An account in an answer is its name, its `authentication`, the settings of that type, `password_set`,
`api_token_set`, `client_secret_set` and `refresh_token_set`, `service_account_key_set` or `hmac_key_set` (`true` or `false`, for a type that has that secret) and `secret_names`, the names of the secrets it
holds. A `google_service_account` account also has `service_account_email` and
`service_account_key_id` (see `google_service_account`):

```
POST /services/restcollector/accounts
{"action": "create", "name": "orders_api", "authentication": "basic",
 "username": "reporting", "password": "<the password>"}

201 {"account": {"name": "orders_api", "authentication": "basic", "username": "reporting",
                 "password_set": true, "secret_names": ["password"]}}
```

Send the body from a file or a prompt, never typed on a command line.

**Secrets are write-only.** No call ever returns a secret; an answer says only whether one is set.
(The email address and key ID of a service account key are not secret, and are returned.)
`password` sets the type's password; on an update a blank (or absent) `password` keeps the stored
one. Other secrets go in `secrets`, an object of names and values, where a value sets the secret,
`""` keeps it and `null` deletes it:

```
{"action": "update", "authentication": "none", "secrets": {"apikey": "<the key>", "old_key": null}}
```

A secret is at most 8192 characters, an account holds at most 20 named secrets, and a request is at
most 256 KiB. A secret name is 1 to 128 letters, digits, `.`, `_` or `-`, and `password`, `client_secret`,
`api_token`, `refresh_token`, `service_account_key` and `hmac_key` are set with their own fields, not in `secrets`.
The one exception: `"secrets": {"refresh_token": null}` in an update of an `oauth` account deletes its
stored refresh token (and does nothing when none is stored). A top-level `"refresh_token": null` keeps
it, and a request that both sets it and deletes it is refused. As with every update, send the
account's settings too:

```
{"action": "update", "authentication": "oauth", "login_url": "https://idp.example.com/oauth/token",
 "auth_request_params": "<as before>", "secrets": {"refresh_token": null}}
```

An update of an `hmac` account that sets `hmac_key_encoding` to `base64` or `hex` and sends no
`hmac_key` checks the stored key first, reading it with the signed-in user's own permissions, and is
refused when it does not fit (400, `hmac_key: the stored key is not valid base64, ...`; nothing is
changed). No answer holds the key.

**An update replaces the account's settings** (a form sends them all): only the chosen type's
settings are kept and those of any other type are cleared. Changing `authentication` deletes the
password (or the API token, or the client secret and refresh token, or the service account key, or the HMAC key) when the new type does not use it (`none`, or a `login`
whose sign-in never uses `${password}`); named secrets are kept, including one that is called
`password` or `service_account_key` on an account of another type. `basic`, and `login` when its sign-in uses `${password}`,
cannot be created, or updated, with no password given or stored (`password is required for basic`).
Every setting is checked with the same rules the input applies at the start of each run, and a
refusal names the setting and never its value, for example `login_url: must start with https://`.
An account change that makes a collector invalid (for example `login` changed to `basic` while a
collector uses `${token}`) is accepted, and that collector fails its next run naming the setting.

**Deleting.** An account that any collector names, a disabled one included, is not deleted: the
answer is 409 with the collectors' names (`The account orders_api is used by 2 collectors: a, b.
Change their account or delete them first.`, and a `collectors` list in the answer). Otherwise its
secrets and then its stanza are deleted.

**Who may.** A user without `admin`, `sc_admin` or the `admin_all_objects` capability is told so
on every call (403 `Only the admin and sc_admin roles, or a role with the admin_all_objects
capability, can see and change accounts.`); the endpoint never uses a wider session than the caller's
own. Every change is logged in `restcollector.log` as one line naming the user and the account,
never a value (`accounts endpoint: alice created account orders_api (basic; secrets set: password)`).

**In a collector.** `account = orders_api` (blank: no authentication). Saving a collector whose
account does not exist is refused (`account: no account named orders_api exists; create it first`),
and so is using `${token}` with an account that has no token (only `token`, `login`, `oauth` and `google_service_account` have one), `${secret:<name>}` with no
account, a secret the account's type keeps to itself in a collect or discover template
(`client_secret` and `refresh_token` of `oauth`, `hmac_key` of `hmac`, `api_token` of `token`,
`service_account_key` of `google_service_account`; see "Authentication"), or an `Authorization` header with a `basic`, `login` or `google_service_account` account (an `oauth` or `token` account refuses its `auth_header`, an `hmac` account a header named like its signature, timestamp or nonce header). A `token` account with `token_location = body` adds no header, and refuses a collector that does not send `${token}` in its body (see "Authentication"). If the session that saves
the collector cannot read the accounts, those checks that need the account are left to the run. The
account is read at the start of every run, before any request, so a change to it, a replaced
password included, reaches every collector that uses it on its next run, with no restart.

```
[restcollector://orders]
collect_url = https://api.example.com/v1/orders
account = orders_api
```

## Authentication

The type, its settings and its secrets belong to an account (see "Accounts"), and a collector
chooses an account with `account`. The settings below are those of an account, in
`restcollector_accounts.conf` or in the endpoint's request body.

**Storing a secret** is done on the account: `password` for the account's password and `secrets`
for others (see "Accounts"); the Accounts tab of the Configuration page sets them. The secret may be set before or after a
collector names the account; a run that finds none fails (see "Failures") and the next run tries
again.

**`basic`.** An account with `authentication = basic` and `username`, and the secret `password`.
Every request of a collector that uses it carries `Authorization: Basic ...`, built from the user
name and the stored password, so an `Authorization` entry in that collector's `collect_headers` is
refused (as with `login`, for its `auth_header`). The colon separates the user name from the password,
so a `username` that holds one is refused when the account is saved; a `login` account has no such rule.

```
[orders_api]
authentication = basic
username = reporting
```

**`token`.** For an API that gives you one fixed key to send with each request. An account with
`authentication = token` and the secret `api_token`. There is no sign-in. `token_location` says where
the token goes:

* `header` (the default): every request carries `auth_header` with `authorize_expression`, by default
  `Authorization: Bearer <token>`. Another header, or the bare token, is a change of those two values.
  A `collect_headers` or `discover_headers` entry named like `auth_header` is refused.
* `body`: no header is added, and you put `${token}` where the API wants it: in `collect_body` (with
  `collect_method` `post_with_body` or `other`), or in `collect_params` with `collect_method = post`,
  which sends the parameters form-encoded as the body. A collector that does neither, or that uses
  `get`, is refused when it is saved, when it runs and by a test run, naming the setting. A parameter
  whose name is already in the URL's own query is not sent, and one that pagination sends under the same
  name is replaced, so neither counts. The discover request
  gets no header either and is not checked, because the list an API offers may be public: put
  `${token}` in `discover_body` or `discover_params` when it wants the token.

```
[keyed]
authentication = token
auth_header = X-API-Key
authorize_expression = ${token}

[keyed_in_body]
authentication = token
token_location = body

[restcollector://events]
collect_url = https://api.example.com/v1/events
collect_method = post_with_body
collect_body = {"api_token": "${token|json}"}
account = keyed_in_body
```

In a JSON body write `${token|json}`, as above. A form-encoded body is `collect_method = post` with
`collect_params = [{"name":"api_token","value":"${token}"}]`. `${token}` can also be used in
`collect_url` (after the host), `collect_params` and `collect_headers`, but a URL is commonly written
to the logs of servers and proxies, so prefer the header or the body.

Spaces and line breaks around a pasted token are removed when it is saved. A blank token is refused,
and so is one a header cannot carry (with `header`: a line break, a control or non-ASCII character in
the header value, or a value over 8192 characters). `${secret:api_token}` is refused: write
`${token}`. In `authorize_expression` it is refused when the account is saved. In a collector's
collect or discover templates it is refused when the collector is saved or test-run, naming the
setting, and a collector that already holds it (saved by an earlier version, or its account was
changed to this type afterwards) fails its next run with the same message, before any request.

Observed on a live Splunk against the mock API only: a token saved with blank space around it and
accepted by the mock's basic-authentication route (as `Basic ${token}`), a bare token in
`X-API-Key`, a token in a JSON body and in a form body (both seen on the mock's echo route), and
the one `ERROR` line of a wrong token. The mock has no route with an API token of its own, and no
other token API was observed.

**`login`.** The input signs in once per run with a POST to `login_url`, takes the
token from the response, and sends it as `auth_header` with `authorize_expression`
on every request of that run (`Authorization: Bearer <token>` by default). The
token comes from the header `token_from_header`, from the JSON path
`token_attribute`, or, with neither set, from the whole response body.

```
[portal]
authentication = login
username = reporting
login_url = https://api.example.com/v1/login
token_attribute = data.token
```

`${token}` can also be used in `collect_url` (after the host), `collect_params`,
`collect_headers` and `collect_body`, for an API that wants it somewhere other than
the header. The default `login_body` is form-encoded and safe for any password. A
JSON body needs `|json` on each value inside a string
(`{"username":"${username|json}","password":"${password|json}"}`): without it a
password holding a `"` or a `\` makes the body invalid JSON.
`auth_request_headers` are sent with the sign-in request only.

**`oauth`.** For an API whose token comes from an OAuth 2.0 token endpoint. The account holds
`login_url` (shown as "Token URL" on the page; https only, no placeholders) and the secret
`client_secret` (required). Each run gets one access token and sends it as `auth_header` with
`authorize_expression` (`Authorization: Bearer <token>` by default), and `${token}` is available in a
collector's templates as for `login`. `token_attribute` (default `access_token`) is the dotted path of
the token in the JSON answer.

```
[idp]
authentication = oauth
login_url = https://idp.example.com/oauth/token
auth_request_params = [{"name":"grant_type","value":"client_credentials"},{"name":"client_id","value":"my-client"}]
```

**Client authentication.** `client_authentication` ("Client authentication" on the page) says how the
client id and client secret reach the token server, in the token request and in the refresh request:

* `post`, the default ("Form fields (client_secret_post)"): as form fields. You put the client id in
  `auth_request_params` (and in `refresh_grant_params` if the server wants it on a refresh), and the
  app adds the client secret.
* `basic` ("HTTP Basic header (client_secret_basic)"): in the header `Authorization: Basic
  <credential>`. Set `client_id` ("Client ID" on the page, shown for this choice only; required, up
  to 1024 characters, no `${...}`). Neither is sent as a form field, and `client_secret_param` is not
  used.

Use what the API's documentation says; when it says nothing, start with `post`.

```
[idp_basic]
authentication = oauth
login_url = https://idp.example.com/oauth/token
client_authentication = basic
client_id = my-client
```

The credential is the client id and the client secret, each form-urlencoded (a space as `+`), joined
with `:` and then base64-encoded, as RFC 6749 section 2.3.1 says. A server that does not decode the
two parts again refuses an id or secret holding anything but letters, digits and `_ . - ~`.

A request uses one method only (RFC 6749, section 2.3), so with `basic` these are refused when the
account is saved: a `client_id` or `client_secret` field, or one named as the `client_secret_param`
sent with that save, in `auth_request_params` or `refresh_grant_params`; and an `Authorization`
header in `auth_request_headers`. To move an account from `post` to `basic`, take the client id out
of the request parameters (both lists), type it into Client ID, choose HTTP Basic and save. The
client secret and the refresh token are kept.

The client secret is stored with the endpoint (`"client_secret": "..."`; see "Accounts") and is never
returned. **The token request** is a POST to `login_url`, form-encoded, whose fields are
`auth_request_params` (a JSON array of name and value objects, up to 50; blank sends
`grant_type=client_credentials`; with `post` the client id goes here) and then, with `post`, the client secret, which the app
adds itself under the name `client_secret_param` (default `client_secret`; it cannot be `refresh_token`). A parameter with that name is
refused when the account is saved, as is one that repeats a name, and so is a run whose `${secret:...}` in a parameter name comes out as that name. `auth_request_headers` are sent with
the token and refresh requests only.

**Refresh.** When the account holds a `refresh_token` secret (an administrator may set one on the
account), a run asks for its token with a **refresh request**: a POST to `refresh_url` (default
`login_url`) with `refresh_grant_params` (blank sends `grant_type=refresh_token`), then the stored
`refresh_token=`. The client authenticates as in the token request (with `post` the client secret
follows as a form field; with `basic` the header is sent), as RFC 6749 section 6 asks of a confidential client. If the
server refuses the refresh token (HTTP 400, 401 or 403) the run logs one WARNING (`the stored refresh
token of the account idp was refused (HTTP 401, invalid_token); getting a token with auth_request_params
instead`) and makes the token request once. When the stored token is refused at the start of a run with
the error `invalid_grant`, which is what RFC 6749 gives for a bad refresh token, the WARNING ends with the
way to clear it (`... (HTTP 400, invalid_grant); getting a token with auth_request_params instead; if this
warning comes back, edit the account and press Delete under Refresh token and save, or enter a new one`).
Any other answer (another error code, or none) gives the WARNING without that advice, and so does a
refresh after a request was answered HTTP 401 part way through a run, whichever refresh token it sends
(that WARNING says `the refresh token`, not `the stored refresh token`); the next run starts from the
stored token again. Any other failure of the refresh (a timeout, a 5xx, an
answer that is not JSON or has no token) ends the run. A refresh token that the server returns is read
from `refresh_token_field` (default `refresh_token`; a dotted path) and used for the rest of the run.

**Clearing a revoked refresh token.** With rotation off nothing replaces a stored refresh token, so one
the server has revoked is refused, with that WARNING, run after run; for an `invalid_grant` refusal the
WARNING itself says what to do. Delete it: edit the account, press
**Delete** under **Refresh token** and save (or send the `null` shown in "Accounts"), or enter a new one. Runs then make the
token request directly. With rotation on, a refresh token the server returns later is stored again.

**Rotation.** With `rotate_refresh_token = true` (a checkbox on the page; default false), each refresh
token the server returns that differs from the one held is saved to the account's `refresh_token` secret,
so the next run starts from it; the first one a token request returns is saved too. With rotation off
the app never writes to `storage/passwords`. If a save fails the run logs one ERROR (`the new refresh
token of the account idp could not be saved to storage/passwords (HTTP 403); ...`) and carries on with
the new token for that run, so it still counts as successful; the next run falls back to the token
request if the old refresh token no longer works. Collectors that share an account share its refresh
token: with a server that revokes the old token on rotation, one that rotated first makes another's
refresh be refused, which it recovers from with the token request. Changing `login_url` or
`refresh_url` of an account removes its stored refresh token (unless the same save sets a new one), so
a token issued by one server is never sent to another.

**Secrets cannot be used in templates.** `${secret:client_secret}` and `${secret:refresh_token}` are
refused in every template of an account of this type and of its collectors, because the app sends
both to the token server itself. Saving such an account or collector is refused, as is a test run of
the collector, naming the setting, for example `collect_params: the secret client_secret of an OAuth
account is sent with the token request only; it cannot be used in a template`. A collector that
already holds one (saved by an earlier version, or its account was changed to this type
afterwards), and a collector of an account saved by an earlier version with one, fails its next run
before any request is sent; the line in the log ends with the same message.
`${secret:<other name>}` still works. The tokens are masked in logs and events like every secret.

**`google_service_account`.** For Google APIs that take a service account. The account holds
`scopes` (one or more, separated by spaces or commas), an optional `subject` (the email address of
the user the service account acts as, for domain-wide delegation), and the secret
`service_account_key`: the whole JSON key file from the Google Cloud console, which is stored in
`storage/passwords` and is write-only like a password. Each run the input builds a JWT (`iss` the
key's `client_email`, `scope`, `aud` the key's `token_uri`, `iat`, `exp` one hour later, `sub` when
`subject` is set), signs it RS256 with the key's private key, POSTs it to `token_uri` with
`grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`, and sends the access token it gets back as
`Authorization: Bearer <token>`. `${token}` is available as for `login`. The token is used for the
whole run and replaced before a request when less than 5 minutes of its life remain (or less than
half of it, for a token that lives under 10 minutes); a 401 gets one new token and one retry, and a
second 401 ends the run as for `login`. Without `expires_in` in the answer there is no early renewal.

```
[gsuite]
authentication = google_service_account
scopes = https://www.googleapis.com/auth/admin.directory.user.readonly
subject = admin@example.com
```

```
POST /services/restcollector/accounts
{"action": "create", "name": "gsuite", "authentication": "google_service_account",
 "scopes": "https://www.googleapis.com/auth/admin.directory.user.readonly",
 "subject": "admin@example.com", "service_account_key": "<the key file's content>"}
```

On the Configuration page choose "Google service account", then paste the key file into the masked
field or press "Choose key file" (a file over 64 KiB is refused without being read). The collector:

```
[restcollector://gsuite_users]
collect_url = https://admin.googleapis.com/admin/directory/v1/users?customer=my_customer
data_field = users
account = gsuite
```

**Which key is stored.** When a key file is saved, its `client_email` and `private_key_id` are
written to the account's stanza as `service_account_email` and `service_account_key_id`. Neither is
secret. The Accounts list, the edit form and the endpoint's answers show both, the key ID in full.
A new key file replaces them, a save with the key left blank keeps them, and changing the account to
another authentication type removes them. They come from the key file only: a request that names
either is refused with a 400 and stores nothing. A key file with no usable `private_key_id` (1 to
128 letters, digits, `_` or `-`) is still saved, and the page says there is no valid key ID in the
file. An account whose key was saved by an earlier version has neither (an answer holds `""`) and
the page says the identity is not recorded: paste or choose the key file again and save. The same
holds after a save with a new key file that failed part way: the old values are cleared before the
key is replaced, so another key's are not left in place. They are written by the endpoint only, so a
key changed directly in `storage/passwords` does not update them.

The key is checked when it is entered and again at every run (the store can be edited): it must be
JSON of `"type": "service_account"` with `client_email`, `private_key` and `token_uri`, and the
private key an RSA key of 2048 to 4096 bits in PEM. The key is stored as compact ASCII JSON, whole.
Each refusal names what is missing or wrong and never repeats the key. **`token_uri` is pinned to
Google's token hosts**: it must be `https://oauth2.googleapis.com/...` or
`https://accounts.google.com/...` (port 443, no user information), and anything else is refused
with a message naming the two hosts. This is deliberate: a key file is text anyone can edit, and
without the pin an edited `token_uri` would send a signed JWT, which Google accepts for up to an
hour, to a host you never meant to trust. The private key, the JWT and the access token are never
written to a log, an event, an error message or the page. `${secret:service_account_key}` cannot
be used in a collector's collect or discover templates, because it would send the private key to the
API being collected. Saving such a collector is refused, as is a test run of it, naming the setting,
for example `collect_params: the secret service_account_key of a Google service account signs the
token request only; it cannot be used in a template`. A collector that already holds one (its
account was changed to this type after it was saved, say) fails its next run with the same message,
before any request is sent. `${secret:<other name>}` still works.

A refused token request ends the run with one ERROR line: `the token request was refused (HTTP 400,
invalid_grant); check ...` names Google's OAuth error code and what to check, but only for the codes
the app knows (`invalid_grant`, `invalid_client`, `unauthorized_client`, `invalid_scope`,
`invalid_request`, `unsupported_grant_type`, `access_denied`); any other answer shows only the HTTP
status, and Google's `error_description` is never read or shown. A key edited in `storage/passwords`
to an invalid one fails the run with `the account <name> holds a service account key that is not
valid: <why>` and no request is sent.

**The signer.** RS256 is not in Python's standard library, and the app uses no third-party library
for it: the signing is a few hundred lines of the app's own standard-library code in
`restcollector_auth_core.py` (a strict DER reader for the PKCS#8 or PKCS#1 key, the PKCS#1 v1.5
padding with SHA-256, and a modular exponentiation). It blinds the private operation and checks each
signature with the public key before the request is sent, so a fault gives an error rather than a
bad or revealing signature. The licence is unchanged and there is nothing vendored for it. The
signer's output is compared byte for byte with OpenSSL's for generated 2048 and 4096 bit test keys
in the unit tests (the test keys are generated for the tests and are not real keys).

**What was observed.** Saving the type, that the key is stored as a secret and is never in any
answer of the endpoint, the conf or the page, the refusals, and the page itself were observed on a
live Splunk (the live and UI tests). The exchange with Google (the token request, the renewal and the
401 path) was tested against a stubbed token endpoint only and has **not** been observed against
Google: no real service account was available. Treat the first run against Google as the real test
and read `restcollector.log` for the line that names the code.

**`hmac`.** For an API that wants each request signed with a shared key. The account holds the
secret `hmac_key` (required) and these settings, each with a default, so an account needs nothing
else:

| Setting | Does | Default |
| --- | --- | --- |
| `hmac_algorithm` | `sha256`, `sha512` or `sha1` (SHA-1 is for an API that requires it). | `sha256` |
| `hmac_encoding` | How the signature is written: `hex` (lower case) or `base64` (standard alphabet, with padding). | `hex` |
| `hmac_key_encoding` | How `hmac_key` is written: `text`, `base64` or `hex` (below). | `text` |
| `hmac_string_to_sign` | The text that is signed, on one line. | `${method}\n${path}\n${query}\n${timestamp}\n${body_sha256}` |
| `hmac_signature_header` | The header the signature is sent in. | `X-Signature` |
| `hmac_signature_expression` | The header's value; it must contain `${signature}`. | `${signature}` |
| `hmac_timestamp_header` | The header the timestamp is sent in. | `X-Timestamp` |
| `hmac_nonce_header` | The header the nonce is sent in; blank sends none. | blank |

**The key.** With `text` the key is the UTF-8 bytes of what you typed, spaces included. Some APIs
issue the key in base64 or hex and sign with the bytes it stands for: choose `base64` or `hex` for
those (also the only way to give a key that is not text). The Configuration page calls this setting
"Key encoding"; "Signature encoding" (`hmac_encoding`) is the other one, for what is sent.
`base64` is the standard alphabet with `=` padding (`-` and `_` are not accepted); `hex` is an even
number of `0`-`9` and `a`-`f` in either case. Spaces and line breaks around a base64 or hex key are
ignored and not stored. A key that does not decode, or is blank, is refused when it is saved, for
example `hmac_key: is not valid hex, which hmac_key_encoding says it is: use an even number of the
characters 0-9 and a-f with nothing between them, or choose another key encoding`, and nothing is
written. A run checks the stored key again and, when it does not fit, ends before any request with
`the HMAC key of the account <name> cannot be used: it is not valid hex, ...`. The app cannot tell
that a key was meant to be decoded: many base64 and hex strings are also usable as text, so a wrong
choice shows up only as the server refusing the signature (HTTP 401). An update that leaves
`hmac_key_encoding` out sets it back to `text`, as for every setting.

The string to sign can use `${method}` (upper case), `${path}` (the URL's path as sent, `/` when
empty), `${query}` (the query with its parameters sorted by name, then value, and URL-encoded with `+`
for a space, so `b=2&a=1&s=a%20b` becomes `a=1&b=2&s=a+b`), `${body}` (the body as sent, empty
for none), `${body_sha256}` (the hex SHA-256 of the body's bytes, of nothing when there is none),
`${timestamp}` (epoch seconds, from the host's clock), `${nonce}` (32 random hex characters) and
`${secret:<name>}`, with the filters of the template language (`${timestamp|iso8601}`). The signature
header's value can use `${signature}`, `${timestamp}` and `${nonce}`, for an API that wants
`HMAC ${signature}` or a key id beside it. A line break in the string to sign is typed as `\n` and a
backslash as `\\`; this applies to the typed text only, so a body that holds a backslash and an `n` is
signed as it is. A real line break in the setting is refused (`must be one line; write \n where the
string to sign has a line break`), because how a conf file round-trips one was not observed. The
default is the layout of the mock API's `/auth/hmac` route (a unit test compares the default with a copy of that route's layout, and a live test shows the mock accepting it).

```
[signed_api]
authentication = hmac
hmac_algorithm = sha256
hmac_encoding = hex
hmac_key_encoding = text
hmac_signature_header = X-Signature
hmac_timestamp_header = X-Timestamp
```

Every request of the collector, each page and each retry included, is signed again with its own
timestamp and nonce, so a long paged run stays inside a server's time window and a retry never repeats
a nonce. Nothing is signed in at. The account is refused when the string to sign uses `${nonce}` and the
server is not sent it (neither `hmac_nonce_header` nor `${nonce}` in `hmac_signature_expression`),
because the server could never check the signature; the same goes for a `${...}` that does not exist or
a template that cannot render. A collector header named like the signature, timestamp or nonce header is
refused when the collector is saved and when it runs. `${token}` is not available, and
`${secret:hmac_key}` is refused, because the key signs and is never sent: in the string to sign and
the signature header's value when the account is saved, and in a collector's collect or discover
templates when the collector is saved or test-run, naming the setting (`collect_headers: the secret
hmac_key of an HMAC account signs requests only; it cannot be used in a template`). A collector that
already holds it (saved by an earlier version, or its account was changed to this type afterwards)
fails its next run with the same message, before any request. A redirect is not signed again: the
first request's headers go to the same host and port, as every configured header does, and are dropped when the redirect leaves them, so a redirected request
carries a signature made for the original URL. The signature header is a credential for one request:
the app never logs the key or a header, and masks the key in every log line and event, a base64 or hex one also as the text, hex and base64 (in either alphabet, padded or not) of the bytes it stands for (a key of fewer than 4 characters is not masked, as for every secret; use a longer one).

The account's clock matters: the timestamp is this host's, and an API with a time window refuses a
request when the clocks differ by more than the window.

**What was observed for `hmac`.** The signature, the canonical query, the escapes, the refusals, the
re-signing of every retry and every page, the 401 path and that the key is in no log line or event were
checked by unit tests against known vectors (RFC 4231 and RFC 2202 test case 2) and a scripted transport.
On a live Splunk, against the owner's mock API's `/auth/hmac` route (which checks a 300-second window), the
live tests indexed the records of a signed request in hex and in base64, over three pages each signed for
its own query, with a query written out of order and escaped, and saw a wrong key give the one ERROR line
above and a deleted key give the missing-key line, with the key in no `_internal` line, event or conf
stanza. For `hmac_key_encoding`, the mock's key given as base64 and as hex (of its bytes, with spaces
around it) was accepted and its records indexed; the same base64 left as `text`, and the key with spaces
around it as `text`, were answered 401; a save and an update that kept a key that did not fit were refused;
and a stored key edited outside the app to something that was not hex ended the run before any request.
The mock's key is text: a key of bytes that are not text was checked by unit tests only. The mock is the
only signed API observed: a real API's string to sign, header names and clock tolerance may differ, and
the settings above are how to match them.

**API keys.** For an API that takes one fixed key, use a `token` account (above). For one that needs
more than one, use an account of type `none` that holds each as a named secret, say `apikey`, and a
collector that uses it with `account = <name>` and
`collect_headers = [{"name":"Authorization","value":"Bearer ${secret:apikey}"}]` (any header name
works the same way). `${secret:<name>}` reads a secret of the collector's own account, and a
collector with no account cannot use it. A secret is read once per run.

**When a request is answered 401.** The input signs in again (`login`), signs the request again with the key read again (`hmac`; a second 401 ends the run with `the server answered HTTP 401 again after signing the request again; check the HMAC key of the account <name>, its hmac_key_encoding and hmac_string_to_sign, and this host's clock`), refreshes (`oauth`: with the refresh token in hand, else with a token request; the token is not renewed early from `expires_in`), gets a new token with the key read
again (`google_service_account`), reads the API token again (`token`) or reads the password again (`basic`, so a changed token or password is
picked up) and retries that one
request once. A second 401 ends the run with `the server answered HTTP 401 again
after signing in again; check the credentials`, and the time range does not move.
With `authentication = none` a 401 is an ordinary HTTP error. The sign-in request
itself is never signed in again on a 401 or 403 (that ends the run); like every request it
is retried for the status codes in `retry_codes` (see "Retries").

**Failures** are logged as one ERROR line naming the collector, with fixed text and
never a value: the account does not exist (`the account orders_api does not exist; create it or
change the collector's account`), the account could not be read (with the HTTP status), the account
has no password or no secret that the run uses (`the account orders_api has no password stored; set
it on the account`), the secrets could not be read (with the HTTP status), the sign-in was
refused (the line names the account whose user name and password to check), the token was not found where `token_attribute` or `token_from_header`
says (or is empty, over 8192 characters or holds a character a header cannot carry),
or the sign-in response is over 1 MiB. For `token`: a missing token names the account (`the account keyed has no secret api_token; set it on the account (see the README's Accounts)`), and a stored token that cannot be sent says why (`the API token of the account keyed cannot be used: it is blank; paste the token; set it again on the account`); both end the run before any request. For `hmac`: a missing key names the account (`the account signer has no secret hmac_key; set it on the account (see the README's Accounts)`), and a stored key that does not fit `hmac_key_encoding` says why (`the HMAC key of the account signer cannot be used: it is not valid base64, ...`); both end the run before any request. For `oauth`: a missing client secret names the account; a refused token request says `the token request was refused (HTTP 401, invalid_client); check the client secret of the account idp and the client id in its token request parameters, and whether the server wants client_authentication = basic`, or for an account with `client_authentication = basic` `the token request was refused (HTTP 401, invalid_client); check the client secret and the Client ID of the account idp, and whether the server wants client_authentication = post` (the error code is repeated only when it is one of `invalid_client`, `invalid_grant`, `unauthorized_client`, `invalid_scope`, `invalid_request`, `unsupported_grant_type`, `access_denied` or `invalid_token`; `error_description` is never read, and any other answer gives the status only); a token or refresh token that is empty, over 8192 characters or holds a character a header cannot carry names `token_attribute` or `refresh_token_field`; an answer over 64 KiB or one that is not a JSON object is refused.

Out of scope for now: a signing scheme that needs more than one HMAC over a string (for example AWS Signature Version 4, which derives a key and signs headers). For `oauth`, the client authenticates with its secret only (not with a signed JWT or a client certificate), and the token is not refreshed early from `expires_in` (only on a 401).

## What a role needs

A page or a call is made with the signed-in user's own permissions, so Splunk decides. This is what
`metadata/default.meta` and the app's endpoints enforce:

| What | Roles |
| --- | --- |
| See the list of collectors and the log level | any role that can open the app |
| Add, edit, clone, enable, disable and delete a collector; run a test | `admin`, `sc_admin`, or a role with the `admin_all_objects` capability |
| See, add, edit and delete accounts and their secrets | `admin`, `sc_admin`, or a role with the `admin_all_objects` capability |
| Read a collector's saved state | `admin`, `sc_admin`, or a role with the `admin_all_objects` capability |
| Change or delete a collector's saved state | `admin`, `sc_admin`, or a role with the `admin_all_objects` capability, and write access to that collector's input |
| Change the log level | `admin`, `sc_admin`, or a role with the `admin_all_objects` capability |
| Collecting | no role: the input reads its account and secrets with its own session |

Accounts and their secrets are limited to those roles by this
app's `[restcollector_accounts]` and `[passwords]` permissions, which also stop other roles from
reading them (a role with `admin_all_objects` passes every object's permissions). The input reads its account and secrets with its own session, so collecting needs no
extra role. The one write the input makes is the save of a rotated refresh token (`oauth` with
`rotate_refresh_token` on; with it off the input never writes). It is made with the input's own session
and needs the same write access to this app's secrets that `admin` and `sc_admin` have: on the dev Splunk
the save worked with the input's session, a role holding only `edit_storage_passwords`, or only
`admin_all_objects`, was refused, and a role holding both (with `list_storage_passwords`) was allowed. When the save is refused the
run says so in one ERROR line and carries on with the new token.

## Limits

Fixed limits keep one collector from holding the input, a search head or an API. "Changed by" names
the setting that moves a limit; a limit with none is fixed.

| Limit | Value | Changed by | Explained in |
| --- | --- | --- | --- |
| Response size | 16 MiB | none | "Results" |
| Time to receive one whole response | 600 seconds in all: connecting, the TLS handshake, every redirect and the whole answer | none | "Settings" (`request_timeout`) |
| Wait for the server | 30 seconds by default, 1 to 300 | `request_timeout` | "Settings" |
| Pages in one run | 50 by default, at most 1000 | `page_limit` | "Pagination" |
| Paging time of one run | 3 times `interval`, at least 600 and at most 3600 seconds | `interval` | "Pagination" |
| Records asked for per page | 50 by default, 1 to 100000 | `record_limit` | "Pagination" |
| Items one discover step returns | 1000 | none | "Discover" |
| One discovered item | 65,536 characters | none | "Discover" |
| Redirects followed | 5 | none | "Security" |
| A run, retries included | 90% of `interval`, at most 3600 seconds | `interval` | "Retries" |
| Retries of one request | 5 by default, at most 20 | `retry_limit` | "Retries" |
| A `Retry-After` wait | 20 seconds | `honor_retry_after` (on or off) | "Retries" |
| A test run | 3 items, 2 pages, 20 records, 25 seconds | none | "Test run" |
| Saved state | 24 keys, 2,048 characters a value, 64 KB a record | none | "Saved state" |
| Search for a key with a dot in its name | 1,024 keys tried in one read | none | "Settings" |
| A placeholder in a template | 4,096 characters; 256 placeholders in a setting | none | "Templates and conditions" |
| What one filter produces | 65,536 characters | none | "Templates and conditions" |
| A URL | 8192 characters | none | "Settings" |
| A body | 65,536 characters | none | "Settings" |
| Parameters and headers of a collector | 100 parameters, 50 headers | none | "Settings" |
| Event fields and captured headers | 50 fields, 8,192 characters a value; 50 headers, 1,024 characters a value | none | "Results" |

A run that one of these stops says so in the log. A response over the size limit, or a run that runs
out of time, fails: the time range does not move, so the next run covers the same window again.
Reaching `page_limit`, the 1000-page ceiling or the paging time limit is a `WARNING` and the run succeeds: the time range
moves on, so the pages left are not collected later (see "Pagination"). The Inputs page shows a warning after the run's
counts (see "Troubleshooting").

## Troubleshooting

Start with the collector's own log lines. Each says what went wrong and, as "Security" describes,
never holds a URL, a header or a value:

```
index=_internal source=*restcollector.log "collector <name>:"
```

**429 Too Many Requests.** The API is limiting how often it is called. A 429 is retried by default
(`retry_codes` is `429,503`, with waits that start at 1 second and double), and each retry is one line:
`collector orders: the collect_url request was answered HTTP 429; retry 1 of 5 in 2.0 s` (the wait the server asked for). A
`Retry-After` the server sends is waited for, up to 20 seconds. A longer wait ends the run at once with
`collector orders: failed: the server answered HTTP 429 to the collect_url request; not retried:
the server asked to wait 120 s, more than the 20 s a run waits; the next run tries again`, and the
next run covers the same window again, so nothing is lost. To stop it happening: raise `interval`, lower `page_limit` or `record_limit` so a run asks
for less, or change the `retry_*` settings (see "Retries").

**`event_fields` or `response_headers` missing from events.** The run logged `N record(s) are not JSON
objects, so event_fields and response_headers were not added to them` (the API answers with text, or
with an array of plain values): neither setting changes such an event. Or it logged `event_fields:
<field> was left out of N event(s): position P: <reason>`: that template failed for those events.
Check it with **Test**, which shows the same lines under its messages, or turn the setting off.

**"the connection was closed before the response was complete".** The API, or something between
it and Splunk such as a proxy or load balancer, closed the connection early: the answer had fewer
bytes than its `Content-Length`, a chunked answer had no end, or no answer came at all. Nothing of
that answer is indexed. It is retried (`retry_connection_reset`), and when the retries are used up
the run fails and the time range does not move, so the next run covers it again; pages already
indexed stay indexed. If it happens on every run, look at the API's side: an API that declares a
longer `Content-Length` than it sends fails this way every time, and no setting accepts such an
answer.

**Certificate errors.** The line is `collector orders: failed: the TLS connection failed or the
server's certificate was not trusted; check the certificate chain and the host name`. It is never
retried, and nothing is indexed. The check cannot be turned off (see "Not supported"). Fix the
server instead: it must send its intermediate certificates as well as its own, and its certificate
must carry the host name used in `collect_url`. Or call the API by a name its certificate carries.

**Encoding only part of a URL.** In `collect_url`, a placeholder's value goes in as it is, so an
`&` or a space in it changes the request. Put `|urlencode` on that value only, for example
`https://api.example.com/v1/logs/${id|urlencode}/entries`. Never put it on the whole URL, and the
`https://` and the host must be typed out before the first placeholder in any case. The values in
`collect_params` are encoded by the app, so a `|urlencode` there encodes twice: `a b&c` arrives as
`a%20b%26c`. Without it in the URL, `q=${'a&b'}` sends `q=a` and a separate `b`.

**The host name could not be resolved.** `collector orders: failed: the host name could not be
resolved`. Check the spelling of the host in `collect_url`, and that the Splunk node that runs the
input (a search head, or a heavy forwarder) can reach DNS. It is never retried.

**HTTP 401 again after signing in again.** The account's credentials were refused twice. The line says
`the server answered HTTP 401 again after signing in again` (or `signing the request again`
for HMAC); check the account's user name and secrets (see "Authentication", "Failures"). For HMAC
check the key and its `hmac_key_encoding`, `hmac_string_to_sign`, and this host's clock.

**"Incomplete" or "Possibly incomplete" after the last run's counts.** The run worked and indexed
what it collected, but stopped paging at a limit or a repeated value. The time range has moved on,
so any pages left behind are not collected later: a changed setting applies from the next run on. (The
exception is a collector that asks for what comes after a saved value read from the records, such as
an id, of an API that lists the oldest first. The default `latestTime` is not such a value: see
"Pagination", Limits.)
What to do depends on the cause the row names (discover has its own settings:
`discover_page_limit`, `discover_record_limit`, `discover_params` and so on):

* `page_limit`: raise it, up to 1000, or ask for larger pages, so there are fewer. For
  `offset_limit` and `page_size` that is `record_limit`, no higher than the API really returns (a
  shorter page counts as the last); for the other types it is the API's own parameter, if it has
  one, in `collect_params` or the URL. For `offset_limit` and `page_size`, where the word is
  `Possibly incomplete` and the API sends a total, name it in `total_record_field` (or, for
  `page_size`, `total_page_field`): the run then knows whether it has the last page.
* `the 1000-page ceiling per run`: no setting raises it; ask for larger pages as above, or split
  the data over several collectors with a filter the API offers.
* `the 600-second paging limit per run` (the number is the run's own): ask for larger pages, so
  there are fewer requests. An `interval` over 200 seconds also gives a run more time (three times
  the interval, at most 3600 seconds), but each run then covers a longer time range too.
* `a repeated next-page value`: if the API sends it on its last page, nothing is missing (for
  `response_body`, a `last_page_expression` that is true on that page ends the run there, with no
  warning). Otherwise check that `response_attribute` and `next_parameter` (`next_relation` and
  `current_relation` for `rfc5988`) name what the API really moves on with.

**Only page 1 is collected, and nothing says why.** Press **Test**. The note "Paging stopped after
page 1 of collect_url: the first response had nothing at response_attribute" (for discover,
`discover_url` and `discover_response_attribute`) means that paging found no next-page value where
the setting says. If the API has more pages, compare the setting with what the API sends. For
`response_header`, open the request in the result: it lists the response's headers by name (up to
50). For `response_body`, give the full path (`meta.paging.next`, not `next`). For the collect
request, a test with `data_field` blank shows a body that is a JSON object as one record, cut at
1,024 characters. A body that is a list has no attribute to name: such an API pages in another way,
if at all (see `pagination_type`). With no note, see "When paging stops" under "Pagination" for the
other things that end paging.

**"Not run yet" for every collector.** The input runs on one node and the Inputs page reads the
last-run record from the node that serves it; when they differ, the page cannot see it (see
"Logging", Last run). Search `restcollector.log` instead.

**"... holds a character that cannot be sent".** The run's failure line holds `a setting, a stored
secret or a value from the API holds a character that cannot be sent, such as an unpaired
surrogate ...`. Values are checked where they come in, with a message that says what is wrong; this
line is the last resort for one that got through. Look for an unpaired surrogate (a JSON `\ud800`
with no partner) in the collector's and the account's settings and stored secrets, and in the API's
answer.

**The pages show an error and a Retry button.** The first install registers the app's endpoints with
splunkd, which takes a splunkd restart (see "Deployment").

## Logging

The input writes `restcollector.log` (searchable as `index=_internal source=*restcollector.log`). Its
level is **Info** unless you change it on the Configuration page, Logging tab, or in
`restcollector_settings.conf` (`[logging] loglevel`, see `README/restcollector_settings.conf.spec`):

| Level | What it holds |
| --- | --- |
| Debug | Everything at Info, plus a line for each request ("the collect_url request answered HTTP 200, 512 bytes in 0.3 s") and each page ("page 1: 100 records"). Never a URL, a header or a value. |
| Info (default) | Each run's summary, retries, warnings and failures. |
| Warning | Warnings and failures; each run's summary is left out. |
| Error | Failures only. |

The level applies to the modular input and is read once at the start of each run of the input, so a
change applies to runs that start after it is saved, without a restart. A value that is not one of
the four, or a setting that cannot be read, leaves Info and writes one warning. The REST endpoints'
audit lines (who enabled, cloned or deleted what) are always written at Info, whatever the level.
Only `admin` and `sc_admin` can change it (`metadata/default.meta`).

A character that has no UTF-8 form (an unpaired surrogate) is written to the log as `\ud800`, so
the line that holds it is kept, in the input's lines and in the endpoints'.

**Last run.** Each run leaves a small record (when it finished, whether it worked, its record and
page counts, and the reason it failed or stopped paging early) in the input's checkpoint directory
(`var/lib/splunk/modinputs/restcollector`), beside the time-range checkpoint, for the Inputs page.
The reason a run failed is worded as in its log line (for failed discovered items, their
number), with every secret masked; the reason it stopped early names only the cause and, with discover, how many items. Neither holds
a URL. A record that cannot be written is a warning in the log and never changes the run's result.
The record is on the node where the input runs, and the Inputs page reads it from the node that serves
the page, so where those differ (an input on a heavy forwarder, a page on a search head) the page shows
"Not run yet" for every collector.

## Security

* **Secrets** live only in `storage/passwords`, in one realm per account, and the accounts
  endpoint never returns one (an answer holds `password_set` and the names of the secrets). Secrets and tokens of four or more
  characters are replaced by `********` in every `restcollector.log` line and in
  every event's text before it is written, including their URL-encoded, JSON-escaped,
  XML-escaped, base64, hex and Basic-credential forms (also base64 of their base64, and a chain of `urlencode`, `base64` and `json` that a
  template applies to a secret, `${token}` or `${password}`); a secret of one to three characters
  is not masked. Base64 is found with or without its `=` padding, in the standard or the URL-safe
  alphabet. It is not looked for when it is broken over several lines, or, other than a Basic
  credential, when it encodes a longer text that holds the secret.
* **Reading an account** is one request for that stanza's exact name, and **reading a secret** one
  request for that entry's exact name in the account's realm, to splunkd's
  management port, made through the bundled Splunk SDK with the input's own
  session, sent directly (never through a proxy) and never redirected; the answer
  is never logged.
* **The password is sent only to `login_url`** (`https://`, certificate verified,
  never redirected with its body), and the token only to the collect URL's host: the
  authentication header is dropped when a redirect leaves the host or port.
* **An OAuth client secret** is sent only with the token and refresh requests (to `login_url` and
  `refresh_url`): as a form field or, with `client_authentication = basic`, in their `Authorization`
  header. Base64 hides nothing, so that credential is masked like the secret. A redirect that leaves
  the host or port drops the header; one on the same host and port carries it.
* **An API token** (`token` account) is sent only with the collect and discover requests (and
  wherever you write `${token}` in them): in its header, which is dropped when a redirect leaves the
  host or port, or in the body, which is never sent on with a redirect. It is stored in
  `storage/passwords`, is never returned, and is masked like the other secrets.
* **HTTPS only.** A URL that is not `https://` is refused when the input is
  saved and again before the request is sent. Certificates and host names are
  always verified (TLS 1.2 or newer); there is no setting that turns that off.
* **Redirects** are followed only to `https://` (at most 5). When a redirect
  leaves the host or port, the headers you configured are not sent to the new
  place. A POST is never repeated on a redirect: a 307 or 308 is refused, and a 301, 302 or
  303 becomes a GET without the body. Only the first few KiB of a redirect's own body are read.
  A 304 or another 3xx that is not a redirect is reported as that HTTP status.
* **Calls go only to the URLs you configure** (`collect_url`, `discover_url`, `login_url`, an OAuth
  account's `refresh_url` and a Google account's `token_uri`, which is pinned to Google's token hosts),
  redirects from them, and the next-page URLs they name on the same host and port (see
  "Pagination"). A discovered item can change which path of the host you typed is called, never
  the host or the scheme: both are typed before the first placeholder and checked again after it
  is replaced.
* **Retries** are bounded by fixed ceilings (at most 20, each wait at most 15 minutes, a run
  at most an hour), and a server's `Retry-After` is read strictly and never waited for beyond 20
  seconds, so an API cannot hold the input.
* **Logging.** `restcollector.log` (searchable as
  `index=_internal source=*restcollector.log`) holds the collector name, method,
  record and page counts, durations and failures. It never holds any part of the URL, a
  parameter, a header, a cursor or a body (the one value from a response it holds is the label of
  a failed discovered item, see "Discover"), and an error is described by what went wrong,
  not by the library's own text (which can hold the host name).
* **Saved state** is in the KV store collection `restcollector_state`, which only `admin` and
  `sc_admin` can read or write (`metadata/default.meta`), because a value can be an API cursor or a
  token a response carried. A value is never logged or written to an event by the app. The state
  endpoint calls splunkd with the caller's own session, validates every field and value before
  anything is stored (at most 24 keys, 2048 characters a value, 64 KB a record, 128 KiB a request)
  and builds its one query from a checked name.
* **The accounts endpoint** calls splunkd with the caller's own session (never a stored or system
  one), refuses everything but a checked name (`[A-Za-z0-9][A-Za-z0-9_-]{0,63}`, so nothing is
  escaped in a stanza, a realm or a path), allows only the settings of an account, refuses text
  holding a NUL or an unpaired surrogate, and caps a secret at 8192 characters and a request at
  256 KiB. To say which secrets an account holds it reads this app's `storage/passwords` listing,
  which splunkd answers with the clear text of every entry; the handler keeps the names and drops
  each value as it is read, and neither logs nor returns one. A splunkd error is reported by its
  HTTP status only.
* **The collectors endpoint** (`/services/restcollector/collectors`) calls splunkd with the caller's
  own session. A row is built from an allow-list of settings: it carries the URL's host, never its
  path, query, parameters, headers, body or state expressions. A change takes only an action and a
  name (at most 64 KiB; the name at most 1024 characters with room for `-CLONE`, no control
  character, NUL or unpaired surrogate), is refused with 403 for a caller without `admin`,
  `sc_admin` or `admin_all_objects` before anything is sent to splunkd, and acts on the collector in
  its own app. The last-run records are read only for collectors the caller's own listing returned,
  by a hash of the name, at most 4096 bytes. A delete, add or clone removes the time range and
  last-run record of that one name, through the same hash, and only after splunkd confirmed the
  delete or the name was found free; a removal that fails is logged by collector name and error
  class, never by path, and does not fail the action. A splunkd error is reported by its HTTP
  status only.
* **The test endpoint** (`/services/restcollector/testrun`) refuses everyone but `admin`,
  `sc_admin` and `admin_all_objects` before reading a secret or sending a request, calls splunkd
  with the caller's own session (which never goes to the API), and sends only the requests a real
  run of the same settings would send, under the same HTTPS-only rules. Its answer is redacted on
  the server (see "Test run"): no stored secret, token or sensitive-named field or link parameter
  (except in a header that `safe_headers` shows), and no header value but the allowed ones; with
  `hide_values`, only what "Hide every value" lists. It holds
  at most 40 exchanges of 50 headers and 1,024 characters a text.
* **The settings endpoint** (`/services/restcollector/settings`) reads the log level for anyone and
  changes it only for `admin`, `sc_admin` or `admin_all_objects`; it accepts one key (`loglevel`)
  and four values.
* **The pages** put data on the screen only as text, send Splunk Web's form key with every change,
  and change nothing on a GET.
* Writes to the app's objects need `admin` or `sc_admin`.

## Not supported

Each of these is left out on purpose, with the reason and the nearest thing the app does.

* **Running an external command on results.** The app only collects and indexes, so that no setting
  can start a program on the Splunk node. Instead: index the data, then use a search, an alert
  action or another app to act on it.
* **Turning certificate checks off.** An API whose certificate is not verified could be anyone, and
  the credentials the app sends would go to it. There is no setting for it (see "Security"). Instead:
  fix the server's certificate chain, or call the API by a host name its certificate carries (see
  "Troubleshooting").
* **Plain HTTP.** A URL that is not `https://` is refused when the collector is saved, because
  credentials and data would cross the network readable by anyone on it. Instead: use the API's
  HTTPS endpoint, or put a proxy that you run and that terminates TLS in front of it.
* **User-supplied code.** Nothing you type is run as code, and a setting never reaches `eval`,
  `exec` or an interpreter. Instead: the template and condition language does what a setting needs
  (see "Templates and conditions").
* **Output throttling.** The app has no setting that slows indexing down. Instead: control how much
  a run collects with `interval`, `page_limit` and `record_limit`, and how hard it presses the API
  with the `retry_*` settings.
* **Custom event-breaking rules.** One record is one event, and the app does not split or join
  them. Instead: set `sourcetype` and give that source type its rules in `props.conf`.

## Privacy

The app sends no telemetry and never contacts its author or anyone else about its use. It sends
requests only to the HTTPS endpoints an administrator configures: each collector's `collect_url`
and `discover_url`, an account's `login_url` or `refresh_url`, and the token host of a Google
service account (`token_uri`, which can only be one of Google's token hosts), the next pages
those requests name on the same host and port, and the `https://` redirects they answer with (see
"Security"). The requests carry the credentials the administrator stored in the account, and the
data they return is indexed in Splunk. Credentials stay in `storage/passwords`, never in a conf file,
an event or the log, and the log holds no URL or value. The app's own calls to the Splunk instance
it runs on use the signed-in user's session, or the input's own.

## Deployment

Standalone and distributed Splunk Platform and Splunk Cloud, on a search head or
a heavy forwarder. Not supported in a search head cluster: every member would
run the input and index each record once per member. State tracking needs the KV store to be
running where the input runs (see "Saved state"). The first install of this version registers the
endpoints (collectors and settings) and the collection with splunkd, which takes a splunkd restart; until then the Inputs and
Configuration pages show an error with a Retry button, and each run of a collector with state
tracking fails before sending any request, and its log says to restart Splunk.

## App icon

The app ships its own icon in `static/`, the Exchange icon of the MaximumPigs brand set, instead of
Splunk's grey "App" placeholder. The four files carry Splunk's required names and sizes:
`appIcon.png` and `appIconAlt.png` at 36x36, `appIcon_2x.png` and `appIconAlt_2x.png` at 72x72. Each
is an opaque tile, not a transparent mark: `appIcon` is a light tile and `appIconAlt` a dark one,
so one of them reads on whatever ground Splunk draws it. They are copied unchanged from the brand
set, so to change the icon, replace them with files of the same names. The app has no
`appLogo.png`.

## Compatibility

* Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
* Python 3.9 and 3.13 (`python.required = 3.9, 3.13` in `inputs.conf` and `restmap.conf`).
* Tested on Splunk Enterprise 10.6.1 only.
* Search heads and heavy forwarders; not a search head cluster (see "Deployment").

## Licence

Apache-2.0, see `LICENSE`.
