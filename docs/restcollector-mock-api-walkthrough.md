# REST API Collector: testing every feature against the mock API

A hands-on walkthrough for the `restcollector` app: create the accounts, create a collector, then
work through one collector per feature, each pointed at the mock REST API the app's live tests use.

Everything here about the mock (routes, parameters, what comes back) is what the live tests in
`tests/live/restcollector/` send and assert. The mock's own source is not in this repository, so a
route or parameter those tests do not use is not listed.

## 1. The mock API's values

The mock's address and credentials are **not stored in this repository** (it is public). The live
tests read them from environment variables, so this document uses placeholders. Replace each
placeholder with the value of its variable wherever it appears below.

| Placeholder | Environment variable | What it is | Secret |
| --- | --- | --- | --- |
| `<MOCK_URL>` | `RESTCOLLECTOR_MOCK_URL` | Base URL, `https://...`, no trailing slash | no |
| `<MOCK_USERNAME>` | `RESTCOLLECTOR_MOCK_USERNAME` | User name for `/auth/basic` and `/auth/login` | no |
| `<MOCK_CLIENT_ID>` | `RESTCOLLECTOR_MOCK_CLIENT_ID` | OAuth client id for `/auth/oauth/token` | no |
| (not shown) | `RESTCOLLECTOR_MOCK_PASSWORD` | Password of `<MOCK_USERNAME>` | yes |
| (not shown) | `RESTCOLLECTOR_MOCK_CLIENT_SECRET` | OAuth client secret | yes |
| (not shown) | `RESTCOLLECTOR_MOCK_HMAC_SECRET` | Key `/auth/hmac` verifies signatures with (text) | yes |

`<INDEX>` below is any index you can search; a scratch index keeps test events out of the way.

### Routes

| Route | Authentication | Answers |
| --- | --- | --- |
| `/records` | none | Records `id`, `name` (`record-00001`), `group`, `epoch`, `value`. Wrapped in `items` unless `wrap=none`. |
| `/items` | none | Items `id` (`item-1`) and `LogFile` (`/logs/item-1.log`), wrapped in `items`. For discover. |
| `/echo` | none | The request it received: `method`, `headers` (names in lower case), `query`, `body`. |
| `/status/<code>` | none | HTTP `<code>`. With `fail_until` it answers like `/records` once that time has passed. |
| `/delay/<seconds>` | none | Waits (25 s at most), then answers like `/records`. |
| `/auth/basic` | HTTP Basic | Like `/records`. |
| `/auth/login` | user name and password in the body | A token: in `data.token`, in the `X-Auth-Token` header, or as the whole body with `?plain=1`. |
| `/auth/bearer` | `Authorization: Bearer <token>` (or another header with `?header=<name>`) | Like `/records`. |
| `/auth/oauth/token` | client id and secret | An OAuth access token. `?rotate=1`: a refresh returns a new refresh token. `?ttl=<seconds>`: the token's life. |
| `/auth/hmac` | HMAC signature inside a 300 s window | Like `/records`. |

Query parameters of `/records` (and of the routes that answer like it):

| Parameter | Effect |
| --- | --- |
| `total` | How many records exist. |
| `limit` | Records per page. The wrapped body then carries `next_url`, `next` (a cursor), `total` and `total_pages`; the headers carry `X-Next-Url`, `X-Next-Cursor` and `Link`. |
| `wrap=none` | The body is the bare array of records. |
| `group` | Copied into every record's `group` field. |
| `cursor`, `offset`, `page`, `size` | The paging parameters the mock reads. |
| `since` | Only records with an `epoch` after it (used with saved state). |
| `endless=1` | Never says it is done: the last page still names a next page, which is empty. |
| `repeat_cursor=1` | The next link repeats the current page. |

`/items` takes `count`, `limit` and `format` (`ndjson`, `xml`, `text`; JSON without it).
`/status/<code>` also takes `retry_after` (seconds, sent as `Retry-After`) and `fail_until` (epoch
seconds).

## 2. Before you start

* Sign in as a user with `admin`, `sc_admin` or the `admin_all_objects` capability.
* The Splunk instance must be able to reach `<MOCK_URL>` over HTTPS with a trusted certificate.
* Open the app: **Inputs** lists collectors, **Configuration** holds accounts and the log level.
* Optional: **Configuration > Logging**, set the level to `DEBUG` while testing.

Two searches are used throughout to check a result:

```
index=<INDEX> source="restcollector://<name>"
```

```
index=_internal source=*restcollector.log "collector <name>:"
```

## 3. Create the accounts

**Configuration > Accounts > add an account.** Each type shows only its own settings; every field
shows its setting name, which is what the tables below use. Secrets are write-only: after saving,
the page shows only "set".

| Account name | `authentication` | Settings | Secret to type |
| --- | --- | --- | --- |
| `mock_basic` | `basic` | `username` = `<MOCK_USERNAME>` | `password`: the mock password |
| `mock_login` | `login` | `username` = `<MOCK_USERNAME>`, `login_url` = `<MOCK_URL>/auth/login`, `token_attribute` = `data.token` | `password`: the mock password |
| `mock_oauth` | `oauth` | `login_url` = `<MOCK_URL>/auth/oauth/token`, `auth_request_params` = `[{"name": "grant_type", "value": "client_credentials"}, {"name": "client_id", "value": "<MOCK_CLIENT_ID>"}]`, `refresh_grant_params` = `[{"name": "grant_type", "value": "refresh_token"}, {"name": "client_id", "value": "<MOCK_CLIENT_ID>"}]` | `client_secret`: the mock client secret |
| `mock_hmac` | `hmac` | none (the defaults are the mock's layout) | `hmac_key`: the mock HMAC key |
| `mock_token` | `token` | `auth_header` = `X-API-Key`, `authorize_expression` = `${token}` | `api_token`: any text you make up, for example `my-test-token` |

Variations worth trying on the same accounts:

| Feature | Change |
| --- | --- |
| Login, token from a header | `mock_login`: clear `token_attribute`, set `token_from_header` = `X-Auth-Token`. |
| Login, token as the plain body | `mock_login`: clear both, set `login_url` = `<MOCK_URL>/auth/login?plain=1`. |
| Login, JSON sign-in body | `mock_login`: `login_body` = `{"username":"${username}","password":"${password}"}`, `token_attribute` = `token`. |
| OAuth, client sent as HTTP Basic | `mock_oauth`: `client_authentication` = `basic`, `client_id` = `<MOCK_CLIENT_ID>`, and remove the `client_id` entry from both parameter lists. |
| OAuth, refresh token rotation | `mock_oauth`: `refresh_url` = `<MOCK_URL>/auth/oauth/token?rotate=1`, `rotate_refresh_token` = `true`. After a run the account shows the refresh token as set, and the log has `saved the new refresh token of the account`. |
| HMAC, other encodings | `mock_hmac`: `hmac_encoding` = `base64` with `hmac_algorithm` = `sha256` is accepted too. |
| Token in the request body | A second `token` account with `token_location` = `body` (see 6.3). |
| Named secret | On any account, add a named secret (for example `apikey`) and use it as `${secret:apikey}` (see 6.4). |

The mock has no route that checks a fixed API token of its own. To see a `token` account accepted
by a server, give one `authorize_expression` = `Basic ${token}` and, as its `api_token`, the base64
of `<MOCK_USERNAME>:<the password>`, then point a collector at `/auth/basic`. The
`google_service_account` type cannot be tested against the mock.

## 4. Your first collector, on the form

1. **Inputs > Add collector**.
2. **General**: `name` = `mock_first`, `interval` = `3600`.
3. **Authentication**: leave blank.
4. **Collect**: `collect_url` = `<MOCK_URL>/records?total=3`, `data_field` = `items`.
5. **Results**: `index` = `<INDEX>`.
6. Scroll to **Test run** and press **Test**. The result starts with "Test run: nothing was
   indexed." and shows the request, the response and a sample of the records.
7. Press **Save**. The collector runs at once; its row shows `3 records`.
8. Search `index=<INDEX> source="restcollector://mock_first"`: three events, ids 1 to 3.

A collector runs as soon as it is saved and again at every `interval`, so `3600` keeps a test
collector from running repeatedly. Disable or delete each one when you are done with it.

## 5. Creating the rest quickly: Configure as JSON

On the Add form choose the **Configure as JSON** tab, paste a document from below, replace the
placeholders, then **Test** and **Save**. Choosing **Form** afterwards shows the same settings in
the form without saving.

Rules that matter when you edit these: every value is text (`"300"`), except parameters, headers,
`event_fields` and the discover lists, which are JSON arrays; a setting the chosen types do not use
is refused, not ignored.

## 6. One collector per feature

Each block is a complete document for **Configure as JSON**. "Expect" is what the live tests
observed.

### 6.1 Results

Bare array, one event per record (`data_field` blank):

```json
{"name": "mock_bare", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/records?total=5&group=g1&wrap=none"}}
```

Expect: 5 events, ids 1 to 5, `group` = `g1`, source type `restcollector`.

A response that is not JSON is one raw event:

```json
{"name": "mock_text", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/items?format=text&count=3"}}
```

Expect: one event holding the lines `item-1`, `item-2`, `item-3`.

Source type, host, source, captured response headers and added fields:

```json
{"name": "mock_results", "settings": {"interval": "3600", "index": "<INDEX>",
  "sourcetype": "mock_records", "host": "mock-api", "source": "mock:records",
  "collect_url": "<MOCK_URL>/records?total=5&limit=3", "data_field": "items",
  "pagination_type": "response_header", "response_attribute": "X-Next-Cursor", "next_parameter": "cursor",
  "safe_headers": "X-Next-Cursor", "capture_response_headers": "true",
  "event_fields": [
    {"name": "rc_status", "value": "${response.status}"},
    {"name": "rc_id", "value": "id-${record.id}"},
    {"name": "rc_end", "value": "${latest|iso8601}"},
    {"name": "rc_ctype", "value": "${response.headers.Content-Type}"}]}}
```

Expect: 5 events, each with `response_headers` (`content-type` and `x-next-cursor` shown,
`cache-control` and `link` as `********`) and the four `rc_` fields. Search by the custom source:
`index=<INDEX> source="mock:records"`.

### 6.2 Request: methods, parameters, headers, body, time range, templates

`/echo` returns what it received, so `data_field` picks the part to index.

Time range in parameters; the URL's own value wins over a parameter of the same name:

```json
{"name": "mock_timerange", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo?group=url", "data_field": "query",
  "collect_params": [{"name": "group", "value": "param"},
    {"name": "since", "value": "${earliest}"}, {"name": "until", "value": "${latest}"}]}}
```

Expect: one event, `group` = `url`, `until` minus `since` = 3600 on the first run. Set `interval`
to `60` and the second run's `since` equals the first run's `until`.

A templated header:

```json
{"name": "mock_header", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo", "data_field": "headers",
  "collect_headers": [{"name": "X-Rc-Test", "value": "${latest}"}]}}
```

Expect: one event whose `x-rc-test` is the run's end time in epoch seconds.

POST with a JSON body (`post_with_body`), and the `json` filter:

```json
{"name": "mock_body", "settings": {"interval": "600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo", "collect_method": "post_with_body",
  "collect_body": "{\"from\": ${earliest}, \"to\": ${latest}, \"p\": \"${'say \\\"hi\\\"'|json}\"}"}}
```

Expect: one event with `method` = `POST`, a `content-type` header starting `application/json`, and
a `body` that is valid JSON with `to` minus `from` = 600.

POST with form parameters (`post`):

```json
{"name": "mock_form", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo", "collect_method": "post",
  "collect_params": [{"name": "a", "value": "1"}]}}
```

Expect: `method` = `POST`, `content-type` = `application/x-www-form-urlencoded`.

Another verb (`other`); the live tests do not cover this one against the mock:

```json
{"name": "mock_verb", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo", "collect_method": "other", "collect_verb": "PUT",
  "collect_body": "{\"a\": 1}"}}
```

The `urlencode` filter in the URL:

```json
{"name": "mock_urlencode", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/echo?q=${'a b&c'|urlencode}", "data_field": "query"}}
```

Expect: `q` = `a b&c`. Without the filter (`${'a&b'}`) the ampersand splits the query in two.

### 6.3 Authentication

Each uses an account from section 3.

```json
{"name": "mock_auth_basic", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_basic",
  "collect_url": "<MOCK_URL>/auth/basic?total=3", "data_field": "items"}}
```

```json
{"name": "mock_auth_login", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_login",
  "collect_url": "<MOCK_URL>/auth/bearer?total=3", "data_field": "items"}}
```

```json
{"name": "mock_auth_oauth", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_oauth",
  "collect_url": "<MOCK_URL>/auth/bearer?total=3", "data_field": "items"}}
```

```json
{"name": "mock_auth_hmac", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_hmac",
  "collect_url": "<MOCK_URL>/auth/hmac?total=5&limit=2", "data_field": "items",
  "pagination_type": "response_body", "response_attribute": "next_url"}}
```

Expect: 3 events each; the HMAC one logs `5 records, 3 pages` (every page is signed for its own
query).

`${token}` in a header of your own (the mock reads the token from `X-Api-Token`):

```json
{"name": "mock_auth_token_header", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_login",
  "collect_url": "<MOCK_URL>/auth/bearer?header=x-api-token&total=2", "data_field": "items",
  "collect_headers": [{"name": "X-Api-Token", "value": "${token}"}]}}
```

A fixed API token in a header (`mock_token`), seen through `/echo`:

```json
{"name": "mock_auth_apitoken", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_token",
  "collect_url": "<MOCK_URL>/echo", "data_field": "headers"}}
```

Expect: one event whose `x-api-key` is `********` (the app masks a stored secret that is echoed
back, which proves it was sent) and no `authorization` header.

A token in the body. Create an account `mock_token_body` (`token`, `token_location` = `body`,
any `api_token`), then:

```json
{"name": "mock_auth_bodytoken", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_token_body",
  "collect_url": "<MOCK_URL>/echo", "collect_method": "post_with_body",
  "collect_body": "{\"api_token\": \"${token|json}\"}"}}
```

Expect: `body` = `{"api_token": "********"}`. A collector on this account that uses `get`, or does
not send `${token}`, is refused on save.

Failures worth seeing: change `mock_basic`'s password to a wrong one (one `ERROR` naming the account,
nothing indexed); change it back and the next run works with no restart. Delete an account a
collector uses: refused, naming the collectors.

### 6.4 Named secrets

Add a named secret `apikey` (any value) to `mock_token`, then:

```json
{"name": "mock_secret", "settings": {"interval": "3600", "index": "<INDEX>", "account": "mock_token",
  "collect_url": "<MOCK_URL>/echo", "data_field": "headers",
  "collect_headers": [{"name": "X-K", "value": "${secret:apikey}"}]}}
```

Expect: `x-k` = `********`: the secret was sent, and the app masks it where the mock echoes it back.

### 6.5 Pagination

All use 12 records, 5 per page. Expect for each: ids 1 to 12 once, and the log line
`12 records, 3 pages`.

| Name | `collect_url` | Pagination settings |
| --- | --- | --- |
| `mock_page_body_url` | `<MOCK_URL>/records?total=12&limit=5` | `pagination_type` = `response_body`, `response_attribute` = `next_url` |
| `mock_page_body_cursor` | `<MOCK_URL>/records?total=12&limit=5` | `response_body`, `response_attribute` = `next`, `next_parameter` = `cursor` |
| `mock_page_header_url` | `<MOCK_URL>/records?total=12&limit=5` | `response_header`, `response_attribute` = `X-Next-Url` |
| `mock_page_header_cursor` | `<MOCK_URL>/records?total=12&limit=5` | `response_header`, `response_attribute` = `X-Next-Cursor`, `next_parameter` = `cursor` |
| `mock_page_link` | `<MOCK_URL>/records?total=12&limit=5` | `rfc5988` |
| `mock_page_offset` | `<MOCK_URL>/records?total=12` | `offset_limit`, `zero_based_index` = `true`, `record_limit` = `5`, `total_record_field` = `total` |
| `mock_page_offset_short` | `<MOCK_URL>/records?total=12` | `offset_limit`, `zero_based_index` = `true`, `record_limit` = `5` (ends on the short last page) |
| `mock_page_size` | `<MOCK_URL>/records?total=12` | `page_size`, `record_limit` = `5`, `total_page_field` = `total_pages` |

All take `data_field` = `items`. As JSON, the first and the sixth:

```json
{"name": "mock_page_body_url", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/records?total=12&limit=5", "data_field": "items",
  "pagination_type": "response_body", "response_attribute": "next_url"}}
```

```json
{"name": "mock_page_offset", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/records?total=12", "data_field": "items",
  "pagination_type": "offset_limit", "zero_based_index": "true", "record_limit": "5",
  "total_record_field": "total"}}
```

Stop rules, on `mock_page_body_url` unless said otherwise:

| Feature | Change | Expect |
| --- | --- | --- |
| `page_limit` | Add `"page_limit": "2"` | 10 records, and a `WARNING`: `stopped after 2 pages (page_limit)` |
| `stop_on_empty_results` | URL `...records?total=7&limit=5&endless=1` | 7 records; the empty page ends the run |
| Loop detection | `rfc5988`, `"current_relation": "self"`, URL `...records?total=12&limit=5&repeat_cursor=1` | The run stops with a `WARNING` and succeeds |
| Missing attribute | `"response_attribute": "no.such.attribute"` | One page (5 records), run succeeds |
| `last_page_expression` | Add `"last_page_expression": "next == null"` | 12 records, 3 pages |

The `last_page_expression` row is not one of the live tests' cases. The mock's last page carries
no usable `next` cursor, so the run ends after 3 pages whether or not the expression is what ends it.

### 6.6 Discover

A fixed list (`item_list`), one collect per item:

```json
{"name": "mock_disc_list", "settings": {"interval": "3600", "index": "<INDEX>",
  "discover_type": "item_list", "discover_items": ["a", {"id": "b"}],
  "collect_url": "<MOCK_URL>/records?total=1&wrap=none&group=${id|urlencode}"}}
```

Expect: 2 events, `group` = `a` and `b`.

A fixed JSON value (`json_response`):

```json
{"name": "mock_disc_json", "settings": {"interval": "3600", "index": "<INDEX>",
  "discover_type": "json_response", "discover_result": {"r": [{"id": "a"}, {"id": "b"}]},
  "discover_data_field": "r",
  "collect_url": "<MOCK_URL>/records?total=1&wrap=none&group=${id|urlencode}"}}
```

A request that lists the items (`http_request`), itself paged:

```json
{"name": "mock_disc_http", "settings": {"interval": "3600", "index": "<INDEX>",
  "discover_type": "http_request", "discover_url": "<MOCK_URL>/items?count=3&limit=2",
  "discover_data_field": "items",
  "discover_pagination_type": "response_body", "discover_response_attribute": "next_url",
  "collect_url": "<MOCK_URL>/records?total=2&wrap=none&group=${id|urlencode}"}}
```

Expect: 6 events (2 per item), each with the item's `LogFile` added, the record's own `id` kept,
and the log line `6 records from 3 discovered items`.

Variations on `mock_disc_http`:

| Feature | Change | Expect |
| --- | --- | --- |
| `ndjson` | `discover_url` = `...items?count=2&format=ndjson`, `"discover_response_format": "ndjson"`, no `discover_data_field` or discover pagination | groups `item-1`, `item-2` |
| `xml` | `...items?count=2&format=xml`, `"discover_response_format": "xml"`, `"discover_data_field": "item"` | same |
| `text` | `...items?count=2&format=text`, `"discover_response_format": "text"` | same |
| `discover_item_field` | ndjson as above plus `"discover_item_field": "LogFile"` | groups `/logs/item-1.log`, `/logs/item-2.log`; no `LogFile` field in events |
| `remove_discover_fields` | `...items?count=2`, `"discover_data_field": "items"`, `"remove_discover_fields": "Log*"`, collect URL ending `group=${LogFile|urlencode}` | `${LogFile}` works, but events have no `LogFile` |
| One failed item | `item_list` with `[{"code":"200","g":"a"},{"code":"500","g":"b"},{"code":"200","g":"c"}]`, `collect_url` = `<MOCK_URL>/status/${code}?total=2&wrap=none&group=${g}` | 4 events (a, c), an `ERROR` for `item 2 of 3`, time range not moved |
| Item cap | `discover_url` = `<MOCK_URL>/records?total=1001&wrap=none` | `discover failed: found 1001 items, more than the 1000 a run can collect` |

### 6.7 Retries

A server that always fails: retried, then one `ERROR`, nothing indexed.

```json
{"name": "mock_retry_fail", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/status/503",
  "retry_type": "static", "retry_codes": "503", "retry_limit": "1", "retry_interval_ms": "1000"}}
```

A server that recovers. Get an epoch about a minute ahead with
`| makeresults | eval t=now()+60 | table t` and use it as `<EPOCH>`:

```json
{"name": "mock_retry_recover", "settings": {"interval": "3600", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/status/503?total=3&wrap=none&fail_until=<EPOCH>",
  "retry_type": "static", "retry_interval_ms": "20000", "retry_limit": "8"}}
```

Expect: 3 events after the wait, `; retry ` lines at `INFO`, no `ERROR`.

Variations:

| Feature | `collect_url` | Retry settings | Expect |
| --- | --- | --- | --- |
| `Retry-After` honoured | `<MOCK_URL>/status/429?retry_after=2&fail_until=<EPOCH about 8 s ahead>&total=3&wrap=none` | defaults | `answered HTTP 429; retry 1 of 5 in 2.0 s`, then 3 events |
| `Retry-After` too long | `<MOCK_URL>/status/429?retry_after=120` | defaults | One `ERROR`: `the server asked to wait 120 s, more than the 20 s a run waits` |
| `retry_type` = `disabled` | `<MOCK_URL>/status/503` | `"retry_type": "disabled"` | One request, one `ERROR` |
| Not a retried code | `<MOCK_URL>/status/500` | defaults | One `ERROR`, no retry |
| Request timeout | `<MOCK_URL>/delay/10?total=2`, `data_field` = `items`, `"request_timeout": "2"` | defaults | `the server did not answer in time (see request_timeout)`, retried once |

### 6.8 Saved state

```json
{"name": "mock_state", "settings": {"interval": "60", "index": "<INDEX>",
  "collect_url": "<MOCK_URL>/records?total=5&wrap=none",
  "collect_params": [{"name": "since", "value": "${state.newest|default(\"0\")}"}],
  "state_tracking": "true", "state_update_expression": "newest=epoch",
  "state_merge_expression": "newest=greatest"}}
```

Expect: run 1 indexes ids 1 to 5 and logs `GET 5 records; state saved`; run 2 asks `since` the
saved value and logs `GET 0 records`. On **Inputs**, the collector's **Saved state** shows
`newest` = `1700000300`. Delete the state there and the next run collects ids 1 to 5 again. This
collector runs every minute: disable it when done.

### 6.9 Test run

On any collector's form, in **Test run**:

* Press **Test** with the fields blank: the range the next run would cover.
* Set **Earliest** = `-1h` and **Latest** = `now` on `mock_timerange` and check the `since` and
  `until` sent.
* Tick **Hide every value** and test again: field names stay, values do not.
* Test `mock_auth_basic`: the `Authorization` value is hidden in the request shown.
* Test with `collect_url` = `<MOCK_URL>/records?total=70&limit=30` (`response_body`, `next_url`,
  `data_field` = `items`): a paged test.
* Test with `collect_url` = `<MOCK_URL>/delay/15?total=10&limit=3` (`response_body`, `next_url`,
  `"request_timeout": "300"`): the test is cut short at its 25-second limit.
* Test with `collect_url` = `<MOCK_URL>/status/503`: a failed test, nothing saved.

### 6.10 The rest of the Inputs page

* **Clone** `mock_first`: the form opens filled, with a blank name.
* **Edit** a collector, switch between **Form** and **Configure as JSON**, and leave with unsaved
  changes: the page asks first.
* Turn the **Enable toggle** off and on.
* Filter the list by name, host, index or account.
* **Delete** a collector: its last run and time range go; its saved state is kept.
* Type a bad value (`request_timeout` = `0`, a `collect_url` starting `http://`): the field is
  marked and nothing is sent.

## 7. Clean up

1. On **Inputs**, delete every `mock_` collector (delete `mock_state`'s saved state first).
2. On **Configuration > Accounts**, delete the `mock_` accounts. An account still in use is
   refused, naming the collectors.
3. Set the log level back if you changed it.
