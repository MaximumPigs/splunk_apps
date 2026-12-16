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
* value holds a template and comes out empty is not sent. Authorization, Proxy-Authorization,
* Cookie, Host, Content-Length, Transfer-Encoding and Connection are refused.

request_timeout = <integer>
* Seconds to wait for each connection and read, 1 to 300. Default: 30.
* A whole response is also cut off after about 10 minutes.

data_field = <string>
* The key, as a dotted path (for example data.items), that holds the records in a
* JSON response. A number in the path picks a list element. Blank: the body itself is
* the array of records, or the single record.
