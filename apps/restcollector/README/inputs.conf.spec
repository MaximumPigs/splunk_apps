# The restcollector modular input: one stanza is one collector. Every setting
# is validated when the stanza is saved (and again on every run).
#
# Use the app's Inputs page to list, add, edit, clone, enable, disable and delete collectors. Its
# form is drawn from appserver/static/restcollector_collector_schema.json, the one definition of
# these settings that the input also reads. Collectors stay ordinary inputs, visible under
# Settings > Data inputs.

[restcollector://<name>]
collect_url = <https URL>
* The URL to call. Required. Must start with https:// and name a host; it may
* not hold a user name or password, a fragment or a space. Up to 8192 characters.
* ${...} templates are replaced on every run: ${earliest} and ${latest} (the run's
* time range, with filters such as ${earliest|iso8601}), conditional values and
* more; see the README. A template that does not parse is refused when the input
* is saved, with its position. $${ is a literal ${. https://, the host name
* and any port are typed out, followed by / or ?, before the first ${...}.
* If a name appears both in this URL's query and in collect_params, the URL's
* value is sent.

collect_method = get | post | post_with_body | other
* How the request is sent. Default: get.
* get: GET, collect_params in the query string.
* post: POST, collect_params form-encoded in the body.
* post_with_body: POST, collect_body as the body, collect_params in the query string.
* other: the verb in collect_verb, collect_body as the body when set,
*   collect_params in the query string.

collect_verb = GET | POST | PUT | PATCH | DELETE | OPTIONS
* The HTTP verb when collect_method is other. Required then, ignored otherwise.

collect_body = <string>
* The request body for post_with_body and other. Up to 65536 characters.
* ${...} templates are replaced. Unless collect_headers sets a
* Content-Type, it is application/json for a body that starts with { or [,
* otherwise text/plain; charset=utf-8. Put |json on a value inside a JSON string,
* for example {"id":"${id|json}"}.

collect_params = <JSON array>
* Request parameters as a JSON array of {"name": "...", "value": "..."} objects, in order;
* a name may repeat. Up to 100. ${...} templates are replaced in names and values.
* A parameter whose value holds a template and comes out empty is not sent.
* Example: [{"name": "since", "value": "${earliest|iso8601}"}]

collect_headers = <JSON array>
* Request headers as a JSON array of {"name": "...", "value": "..."} objects. Up to 50.
* ${...} templates are replaced in values (names stay literal). A header whose
* value holds a template and comes out empty is not sent. Authorization is accepted
* only when its value holds a ${secret:<name>} (a secret of the collector's account).
* Proxy-Authorization, Cookie, Host,
* Content-Length, Transfer-Encoding and Connection are refused.

account = <string>
* The name of an account: the credentials (an authentication type and its secrets)
* defined once in restcollector_accounts.conf and storage/passwords, and chosen here by
* name. 1 to 64 letters, digits, _ or -, starting with a letter or digit. Blank (the
* default): no authentication.
* The account is read at the start of every run; a collector whose account does not
* exist, or lacks a secret its type needs, fails that run naming the account.
* ${secret:<name>} in a template reads the secret <name> of this account, and ${token}
* is available when the account's authentication is token, login, oauth or google_service_account. Neither is available to a
* collector with no account. A secret that an account's type keeps to itself cannot be read
* this way (client_secret and refresh_token of oauth, hmac_key of hmac, api_token of token,
* service_account_key of google_service_account): the collector is refused when it is saved
* and when it runs. See restcollector_accounts.conf.spec.

safe_headers = <string>
* Header names, separated by commas, whose values a test run shows (not one that
* hides every value) and capture_response_headers indexes (for example X-Request-Id, Retry-After). Accept,
* Content-Length, Content-Type, User-Agent and Host are always shown; every other header
* value is hidden, and a stored secret is hidden wherever it appears. Up to 50 names.
* Default: none.

request_timeout = <integer>
* Seconds to wait for each connection and read, 1 to 300. Default: 30.
* A whole request, its redirects and the answer included, is also cut off after 10 minutes.

capture_response_headers = <boolean>
* true adds the response's headers to each event that is a JSON object, as an object under
* response_headers keyed by lower-case name. A value is shown only for Accept, Content-Length,
* Content-Type, User-Agent, Host and the names in safe_headers; every other value is ********.
* A header that repeats has its values joined with ", ". Default: false.

event_fields = <JSON array>
* A JSON array of {"name": "...", "value": "..."} objects, up to 50: a field added to each
* event that is a JSON object. A name is 1 to 128 letters, digits or _, starting with a letter,
* and is used once. A value is a ${...} template (up to 8192 characters) that can use
* ${record.<path>}, ${response.status}, ${response.headers.<name>}, ${earliest}, ${latest}
* and, with a discover_type, ${item.<field>}. Secrets, ${token} and ${state...} are refused.
* A field the record already has is replaced. Default: none.

data_field = <string>
* The key, as a dotted path (for example data.items), that holds the records in a
* JSON response. A number in the path picks a list element. Blank: the body itself is
* the array of records, or the single record.
* The path is read level by level; only when that finds nothing are keys with a dot in
* their name tried, so such a key can be typed as it is (that search stops when one read
* has tried 1024 keys). The same holds for response_attribute (response_body), total_record_field,
* total_page_field, their discover_ copies, discover_data_field, discover_item_field
* and the paths in state_update_expression.

pagination_type = none | response_body | response_header | rfc5988 | offset_limit | page_size
* How the next page is found. Default: none (one request per run).
* response_body: the next-page value is an attribute of the response body.
* response_header: the next-page value is a response header.
* rfc5988: the next page is the Link header's rel="next" link (RFC 8288).
* offset_limit: an offset and a limit are sent as parameters.
* page_size: a page number and a page size are sent as parameters.
* Each type uses only the settings below that name it; the others are ignored.
* Events are indexed page by page. A run that fails part-way keeps the pages already
* indexed and does not move the time range, so the next run covers that range again.
* For a request that asks by saved state, see state_merge_expression.

response_attribute = <string>
* response_body: the dotted path of the next-page value in the body (for example
* meta.paging.next, or @odata.nextLink, a key with a dot in its name; see data_field).
* response_header: the header name (for example X-Next-Page).
* Required for those two types.
* A value that is a full https:// URL, or starts with / or ?, is followed as a URL, which
* must be on the same host and port as collect_url. Any other value is sent as a parameter
* named by next_parameter, or (when that is blank) after the response_header name or the
* last part of the response_body path
* (meta.paging.next sends next=<value>, and @odata.nextLink sends nextLink=<value>),
* replacing a parameter of that name in collect_url and collect_params.
* A missing, null or empty value is the last page. A test run adds a note when paging ended on the
* first response because the value was missing from it, as the name may then be wrong.

next_parameter = <string>
* response_body and response_header only. Optional. The request parameter that carries a
* next-page value that is not a URL, for an API that returns the cursor under one name and
* reads it under another (returned as next, read as cursor: next_parameter = cursor).
* Default: blank, which names the parameter after the last part of response_attribute
* (meta.paging.next sends next=<value>; the header X-Next-Cursor sends X-Next-Cursor=<value>).
* For response_body the last part is the text behind the last dot, also in a key with a
* dot in its name (@odata.nextLink sends nextLink=<value>).
* A value that is a URL is followed as a URL and next_parameter is not used.
* A parameter of this name in collect_url and collect_params is replaced.
* A name has at most 256 characters and no spaces or other whitespace, '=', '&' or
* control characters; a bad one is refused when the input is saved.

page_limit = <integer>
* The most pages one run collects, 0 to 1000. Default: 50. 0 means every page up to
* the ceiling of 1000 pages per run. Used by every type except none. When it stops a
* run and the API has not shown that the page was its last, the log says so with a
* warning, and so does the collector's row on the Inputs page.
* A run also stops asking for pages once it has run for 3 times interval (at least 600,
* at most 3600 seconds); the log and the Inputs page say so too. No setting changes
* that limit.

last_page_expression = <condition>
* response_body only. A condition in the app's condition language, evaluated against the
* response body (its top-level fields are the names): more == false, meta.next == null.
* When true, the page is the last. Blank: the attribute alone decides. Up to 4096 characters.
* Each dot goes one level down: a key with a dot in its name cannot be named here.

next_relation = <string>
* rfc5988 only. The Link relation to follow. Default: next.

current_relation = <string>
* rfc5988 only, optional. The Link relation naming the page just fetched (for example self).
* A next link equal to it stops the run with a warning.

offset_field = <string>
* offset_limit only. The parameter carrying the offset. Default: offset.

starting_offset = <integer>
* offset_limit only. The first offset, 0 to 1000000000000. Default: 1, or 0 when
* zero_based_index is true. Each page adds record_limit.

limit_field = <string>
* offset_limit only. The parameter carrying the page size. Default: limit.

record_limit = <integer>
* offset_limit and page_size. Records asked for per page, 1 to 100000. Default: 50.
* A page with fewer records than this is the last.

total_record_field = <string>
* offset_limit and page_size, optional. The dotted path of the total record count in the
* body; paging stops when that many records have been asked for.

page_field = <string>
* page_size only. The parameter carrying the page number. Default: page.

starting_page = <integer>
* page_size only. The first page, 0 to 1000000000000. Default: 1, or 0 when
* zero_based_index is true. Each page adds 1.

size_field = <string>
* page_size only. The parameter carrying the page size. Default: size.

total_page_field = <string>
* page_size only, optional. The dotted path of the total page count in the body; paging
* stops when that many pages have been collected.

zero_based_index = <boolean>
* offset_limit and page_size. Whether the API counts from 0. Default: false.
* Accepts 1, 0, true, false, yes, no, t, f, on, off in any case.

stop_on_empty_results = <boolean>
* Every type except none. Stop when a page holds no records. Default: true.

# ----------------------------------------------------------------- retries
#
# One retry policy serves every request of a collector: collect, discover and the
# sign-in. A 2xx answer that arrived whole is never retried. TLS and certificate
# errors, an unknown host and a refused connection are never retried. Each setting is
# checked when the input is saved and on every run.

retry_type = backoff | static | disabled
* backoff: the wait before retry n is retry_interval_ms times retry_multiplier to
* the power n-1, never more than retry_max_interval_ms. static: retry_interval_ms
* every time. disabled: nothing is retried. Default: backoff.

retry_interval_ms = <integer>
* The first wait before a retry, in milliseconds, 0 to 20000. 0 retries at once.
* Default: 1000.

retry_limit = <integer>
* The most retries of one request, 0 to 20. 0 means none. Default: 5.

retry_multiplier = <number>
* backoff only. 1 to 10 with at most 3 decimals. Default: 2.

retry_max_interval_ms = <integer>
* The longest single wait, 0 to 900000. Must be at least retry_interval_ms.
* Default: 20000.

retry_codes = <comma-separated list>
* The HTTP status codes that are retried, each from 100 to 599, at most 50. A 2xx
* code is refused. Blank means the default. Default: 429,503.

honor_retry_after = <boolean>
* When an answer in retry_codes carries the retry_after_header, wait as long as it
* says (whole seconds or an HTTP date) instead of the computed wait, if that is 20
* seconds or less. A longer request is not waited for: the run fails with a message
* saying so and the next run tries again. A value that cannot be read, or a date
* that has passed, is ignored. Default: true.

retry_after_header = <header name>
* The response header that holds the wait. Default: Retry-After.

retry_connection_timeout = <boolean>
* A request that timed out (see request_timeout) is retried once, inside
* retry_limit. Default: true.

retry_connection_reset = <boolean>
* A connection closed or reset before the response was complete is retried, up
* to retry_limit. An answer with fewer bytes than its Content-Length, or a
* chunked one without its end, is such a connection. A POST may then be sent
* twice. Default: true.

# ------------------------------------------------------------- saved state
#
# Values kept between runs in the KV store collection restcollector_state, one
# record per collector (and per discovered item), and given back as
# ${state.<key>} in the collect settings; empty on the first run. They are
# readable and changeable through /services/restcollector/state. See the
# README's Saved state.

state_tracking = <boolean>
* true keeps the values state_update_expression names. Default: false.
* Needs the KV store to be running where the input runs.

state_update_expression = <string>
* Comma-separated key=path. For each record that was indexed, the key takes the
* value at the dotted path in the record (for example cursor=data.next, or
* items.0.id), read as data_field is; _time is the event's time. A record without the path adds
* nothing. Values are text of up to 2048 characters or numbers, up to 24 keys.
* Default: latestTime=_time (the end of the last collect that finished with at least one record).

state_merge_expression = <string>
* Comma-separated key=rule: how a value from this run replaces the saved one.
* greatest and least keep the larger or smaller number (or text, by code point);
* latest_written keeps the newest value. A key with no rule is latest_written.
* Every key must be one of state_update_expression. Default: latestTime=greatest.
* For a value read from the records, greatest needs an API that lists the smallest
* (oldest) value first and least one that lists the largest first, over all pages.
* A test run says when values it read went against that order.
* A run that fails part-way saves a greatest or least key only if the values it
* indexed showed that order (one record, or equal values, show none) and no value
* it read went against it; else the key keeps its old value. A latest_written key
* is saved. A key read from _time, whatever its rule, is not saved. With discover
* this is judged for each item: one that finished saves all its keys.

# ---------------------------------------------------------------- discover
#
# Discover works out a list of items first, then runs one collect per item, one
# after another. Each item is ${id} in the collect settings (a text or number
# item) or gives ${<field>} for each top-level field (an object item). The names
# earliest, latest, secret, token, state, username and password always mean the
# built-in value. At most 1000 items per run. See the README's Discover.

discover_type = none | item_list | json_response | http_request
* Where the items come from. Default: none (one collect, as before). The settings
* of a type that is not chosen are ignored.

discover_items = <JSON array>
* item_list. A JSON array of text, numbers or objects; one collect per entry.
* Required for item_list. Up to 1000 entries and 262144 characters; an entry is at
* most 65536 characters as JSON. Repeated entries are collected once.

discover_result = <JSON>
* json_response. A hard-coded JSON value that holds the items (see
* discover_data_field). Required for json_response. Up to 262144 characters.

discover_data_field = <string>
* json_response and http_request. The dotted path of the items in the result or
* response. Blank: the value itself is the array of items (or the one item).
* Must be blank for ndjson and text.

discover_item_field = <string>
* json_response and http_request. A dotted path (for example LogFile) taken from each
* discovered record as the item. Blank: the record itself is the item. A record whose
* value is missing, null, empty or a list is skipped, and one WARNING per run says
* how many. Must be blank for text.

discover_url = <https URL>
* http_request. The URL to call to find the items. Required for http_request. The
* same rules as collect_url, except that item fields are not available: ${earliest},
* ${latest}, ${secret:<name>} and ${token} are.

discover_method = get | post | post_with_body | other
* http_request. As collect_method. Default: get.

discover_verb = GET | POST | PUT | PATCH | DELETE | OPTIONS
* http_request. As collect_verb; required when discover_method is other.

discover_body = <string>
* http_request. As collect_body, for post_with_body and other.

discover_params = <JSON array>
* http_request. As collect_params, sent with the discover request.

discover_headers = <JSON array>
* http_request. As collect_headers, sent with the discover request.

discover_response_format = json | ndjson | xml | text
* http_request. How the response is read, checked against the body only (the
* Content-Type gives the character set and nothing else). Default: json. A body that is
* not in the format fails discover.

remove_discover_fields = <string>
* Comma-separated names of discovered item fields that are not added to events;
* * matches any run of characters; names are case-sensitive. Up to 100 names of up to
* 256 characters. The fields can still be used in templates.

# discover's own pagination: the same types and rules as collect's, one setting each.
# The discover request is paged with these and never with the collect ones: a setting
# left out is not copied from its collect twin (pagination_type for
# discover_pagination_type), it takes the default written here.

discover_pagination_type = none | response_body | response_header | rfc5988 | offset_limit | page_size
* As pagination_type, for the discover request. Default: none (one request per run), even when pagination_type is set.

discover_response_attribute = <string>
* As response_attribute, for the discover request. Default: blank, which is refused for response_body and response_header.

discover_next_parameter = <string>
* As next_parameter, for the discover request. Default: blank; it is not taken from
* next_parameter.

discover_page_limit = <integer>
* As page_limit, for the discover request. Default: 50.

discover_last_page_expression = <condition>
* As last_page_expression, for the discover request. Default: blank.

discover_next_relation = <string>
* As next_relation, for the discover request. Default: next.

discover_current_relation = <string>
* As current_relation, for the discover request. Default: blank.

discover_offset_field = <string>
* As offset_field, for the discover request. Default: offset.

discover_starting_offset = <integer>
* As starting_offset, for the discover request. Default: 1, or 0 when discover_zero_based_index is true.

discover_limit_field = <string>
* As limit_field, for the discover request. Default: limit.

discover_record_limit = <integer>
* As record_limit, for the discover request. Default: 50.

discover_total_record_field = <string>
* As total_record_field, for the discover request. Default: blank.

discover_page_field = <string>
* As page_field, for the discover request. Default: page.

discover_starting_page = <integer>
* As starting_page, for the discover request. Default: 1, or 0 when discover_zero_based_index is true.

discover_size_field = <string>
* As size_field, for the discover request. Default: size.

discover_total_page_field = <string>
* As total_page_field, for the discover request. Default: blank.

discover_zero_based_index = <boolean>
* As zero_based_index, for the discover request. Default: false.

discover_stop_on_empty_results = <boolean>
* As stop_on_empty_results, for the discover request. Default: true.
