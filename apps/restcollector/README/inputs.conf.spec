# The restcollector modular input: one stanza is one collector. Every setting
# is validated when the stanza is saved (and again on every run).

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
* otherwise text/plain; charset=utf-8.

collect_params = <JSON array>
* Request parameters as a JSON array of {"name": "...", "value": "..."} objects, in order;
* a name may repeat. Up to 100. ${...} templates are replaced in names and values.
* A parameter whose value holds a template and comes out empty is not sent.
* Example: [{"name": "since", "value": "${earliest|iso8601}"}]

collect_headers = <JSON array>
* Request headers as a JSON array of {"name": "...", "value": "..."} objects. Up to 50.
* ${...} templates are replaced in values (names stay literal). A header whose
* value holds a template and comes out empty is not sent. Authorization is accepted
* only when its value holds a ${secret:<name>}. Proxy-Authorization, Cookie, Host,
* Content-Length, Transfer-Encoding and Connection are refused.

authentication = none | basic | login
* How each request is authenticated. Default: none.
* Every secret lives in storage/passwords (realm restcollector), never in this file.
* A collector's own password is the entry named <collector>.password; ${secret:<name>}
* in a template reads the entry named <name> in the same realm. An API key is a
* header whose value is ${secret:<name>}.
* basic: sends Authorization: Basic with username and the password.
* login: signs in once per run at login_url, then sends the token with each request.
* ${token} is then also available in collect_url, collect_params, collect_headers
* and collect_body. A 401 answer causes one sign-in again and one retry.

username = <string>
* Used by basic and login. Required for them. For basic it must not hold a colon.
* The password is the storage/passwords entry <collector>.password.

login_url = <https URL>
* Used by login. Required. The URL the sign-in request is POSTed to. Takes no ${...}.

login_body = <string>
* Used by login. The sign-in request body, up to 65536 characters; ${username},
* ${password} and ${secret:<name>} are replaced. A body starting with { or [ is sent
* as JSON, any other as application/x-www-form-urlencoded.
* Default: username=${username|urlencode}&password=${password|urlencode}

token_from_header = <header name>
* Used by login. The sign-in response header that holds the token. Set this or
* token_attribute. With neither, the whole response body (trimmed) is the token.

token_attribute = <string>
* Used by login. The dotted path of the token in a JSON sign-in response, for
* example data.token. Set this or token_from_header.

auth_header = <header name>
* Used by login. The request header that carries the token. Default: Authorization.

authorize_expression = <string>
* Used by login. The value of auth_header; ${token} is replaced. Default: Bearer ${token}

auth_request_headers = <JSON array>
* Used by login. Headers sent with the sign-in request only, as a JSON array of
* {"name": "...", "value": "..."} objects. Up to 50. ${username}, ${password} and
* ${secret:<name>} are replaced in values.

request_timeout = <integer>
* Seconds to wait for each connection and read, 1 to 300. Default: 30.
* A whole response is also cut off after about 10 minutes.

data_field = <string>
* The key, as a dotted path (for example data.items), that holds the records in a
* JSON response. A number in the path picks a list element. Blank: the body itself is
* the array of records, or the single record.

pagination_type = none | response_body | response_header | rfc5988 | offset_limit | page_size
* How the next page is found. Default: none (one request per run).
* response_body: the next-page value is an attribute of the response body.
* response_header: the next-page value is a response header.
* rfc5988: the next page is the Link header's rel="next" link (RFC 8288).
* offset_limit: an offset and a limit are sent as parameters.
* page_size: a page number and a page size are sent as parameters.
* Each type uses only the settings below that name it; the others are ignored.
* Events are indexed page by page. A run that fails part-way keeps the pages already
* indexed and does not move the time range, so the next run collects them again.

response_attribute = <string>
* response_body: the dotted path of the next-page value in the body (for example
* meta.paging.next). response_header: the header name (for example X-Next-Page).
* Required for those two types.
* A value that is a full https:// URL, or starts with / or ?, is followed as a URL, which
* must be on the same host and port as collect_url. Any other value is sent as a parameter
* named after the last part of the path (meta.paging.next sends next=<value>), replacing
* a parameter of that name in collect_url and collect_params.
* A missing, null or empty value is the last page.

page_limit = <integer>
* The most pages one run collects, 0 to 1000. Default: 50. 0 means every page up to
* the ceiling of 1000 pages per run. Used by every type except none. When it stops a
* run while the API still had more pages, the log says so with a warning.

last_page_expression = <condition>
* response_body only. A condition in the app's condition language, evaluated against the
* response body (its top-level fields are the names): more == false, meta.next == null.
* When true, the page is the last. Blank: the attribute alone decides. Up to 4096 characters.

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
