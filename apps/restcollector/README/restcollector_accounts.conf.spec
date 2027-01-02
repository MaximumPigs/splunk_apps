# restcollector_accounts.conf: the accounts collectors choose by name.
#
# One stanza per account. An account holds the authentication a collector uses, so the
# same credentials are not typed again for every collector that calls one API, and
# rotating a password is done once. A collector names its account with `account =
# <name>` (see inputs.conf.spec).
#
# Secrets are never in this file. They live in storage/passwords in this app's
# namespace, with the realm restcollector_account_<name> and the secret's name as the
# user name (`password`, `api_token`, `client_secret`, `refresh_token`, `service_account_key`,
# `hmac_key`, or a named secret such as `apikey`). Create, change and delete
# accounts with the app's REST endpoint (/services/restcollector/accounts), which takes
# the secrets and never returns them; see the README's Accounts.

[<name>]
authentication = none | basic | token | login | oauth | google_service_account | hmac
* How each request of a collector that uses this account is authenticated. Default: none.
* none: no authentication. The account may still hold named secrets (an API key, for
* example), which a collector's templates read as ${secret:<name>}.
* basic: sends Authorization: Basic with username and the password.
* token: sends a fixed API token (the secret api_token) with each request, in a header or in
* the request body (token_location). ${token} is then also available in collect_url,
* collect_params, collect_headers and collect_body. A 401 answer causes the token to be read
* again and one retry.
* login: signs in once per run at login_url, then sends the token with each request.
* ${token} is then also available in collect_url, collect_params, collect_headers
* and collect_body. A 401 answer causes one sign-in again and one retry.
* oauth: gets an access token at login_url once per run, and sends it with each request.
* With a refresh token stored, the token comes from a refresh request (to refresh_url, else
* login_url); if the server refuses that (HTTP 400, 401 or 403) or none is stored, from a
* token request with auth_request_params and the client secret. ${token} is available as
* for login. A 401 answer causes one refresh (or one new token request) and one retry.
* google_service_account: signs a JWT with the service account's key (RS256), exchanges it
* at the key's token_uri for an access token once per run, and sends Authorization: Bearer
* with each request. The token is renewed before it expires on a long run. ${token} is
* available as for login. The key is the secret service_account_key (see below).
* hmac: signs each request of a collector with an HMAC of its method, path, query, body and a
* timestamp, keyed with the secret hmac_key, and sends the signature and the timestamp in headers
* (hmac_signature_header, hmac_timestamp_header, and hmac_nonce_header when set). Every
* request is signed again with a new timestamp and nonce, so each page and each retry has its
* own. Nothing is signed in at, and ${token} is not available. A 401 answer causes the key to
* be read again and one retry. Only the collector's own requests are signed.

token_location = header | body
* Used by token. Where the token goes. Case does not matter. Default: header
* header: every request carries auth_header with authorize_expression.
* body: no header is added, and auth_header and authorize_expression are not used. A collector
* puts ${token} in collect_body (post_with_body or other) or in collect_params (post); one that
* does not, or that uses get, is refused. The discover request gets no header either, and is
* not checked: put ${token} in it when the API wants the token there.
* The token of a token account is the secret `api_token` (required). Spaces and line breaks
* around it are removed. It cannot be used as ${secret:...} in a template: write ${token}.

username = <string>
* Used by basic and login. Required for them. For basic it must not hold a colon.
* The password is the secret `password` of the account (see the header).

login_url = <https URL>
* Used by login and oauth. Required. The URL the sign-in request (login) or the token request
* (oauth) is POSTed to. Takes no ${...}.

client_authentication = post | basic
* Used by oauth. How the client id and the client secret (the secret `client_secret`) are sent to
* the token server, in the token request and in the refresh request. Case does not matter.
* post: as form fields (client_secret_post). Put the client id in auth_request_params; the app
* adds the client secret under client_secret_param.
* basic: in the header Authorization: Basic (client_secret_basic): the id and the secret each
* form-urlencoded, joined with ':' and base64-encoded (RFC 6749, section 2.3.1). Neither is sent
* as a form field, and client_secret_param is not used. Refused when the account is saved: a
* client_id, client_secret or client_secret_param field in auth_request_params or
* refresh_grant_params, and an Authorization header in auth_request_headers.
* Default: post

client_id = <string>
* Used by oauth with client_authentication = basic, and required then. The client id, up to 1024
* characters, without ${...}. It is not secret.

login_body = <string>
* Used by login. The sign-in request body, up to 65536 characters; ${username},
* ${password} and ${secret:<name>} are replaced. A body starting with { or [ is sent
* as JSON, any other as application/x-www-form-urlencoded.
* In a JSON body put |json on each value inside a string, for example
* {"password":"${password|json}"}.
* Default: username=${username|urlencode}&password=${password|urlencode}

token_from_header = <header name>
* Used by login. The sign-in response header that holds the token. Set this or
* token_attribute. With neither, the whole response body (trimmed) is the token.

token_attribute = <string>
* Used by login and oauth. The dotted path of the token in a JSON sign-in or token response,
* for example data.token. For login set this or token_from_header. For oauth the default is
* access_token.
* A key with a dot in its name can be typed as it is (see data_field in inputs.conf.spec).

auth_header = <header name>
* Used by login, oauth and token (with token_location = header). The request header that carries
* the token. Default: Authorization.

authorize_expression = <string>
* Used by login, oauth and token (with token_location = header). The value of auth_header;
* ${token} is replaced, and ${token} alone sends the bare token. Default: Bearer ${token}

auth_request_headers = <JSON array>
* Used by login and oauth. Headers sent with the sign-in request (login) or with the token and
* refresh requests (oauth) only, as a JSON array of {"name": "...", "value": "..."}
* objects. Up to 50. ${username}, ${password} and ${secret:<name>} are replaced in values
* (oauth: ${secret:<name>} only). With client_authentication = basic an Authorization header
* is refused.

scopes = <string>
* Used by google_service_account. Required. The OAuth scopes the token is for, separated by
* spaces or commas (each is stored once, with single spaces). At most 50 scopes and 4096
* characters. Example: https://www.googleapis.com/auth/admin.directory.user.readonly

subject = <email address>
* Used by google_service_account. Optional. The user the service account acts as
* (domain-wide delegation), sent as the JWT's sub claim. Blank: the service account itself.
* The service account's JSON key file is the secret `service_account_key` of the account.

service_account_email = <email address>
* Used by google_service_account. The client_email of the stored key file. The accounts
* endpoint writes it when a key file is saved; do not set it by hand. It is not secret, and a
* run does not use it. Blank: not recorded (a key saved by an earlier version of the app, or a
* save that failed part way); save the key file again to record it. A key changed directly in
* storage/passwords does not update it.

service_account_key_id = <string>
* Used by google_service_account. The private_key_id of the stored key file, written and
* cleared with service_account_email. Also blank when the key file holds no usable
* private_key_id (1 to 128 letters, digits, _ or -).

auth_request_params = <JSON array>
* Used by oauth. The form fields of the token request, sent as application/x-www-form-urlencoded:
* a JSON array of {"name": "...", "value": "..."} objects. Up to 50. ${secret:<name>} is
* replaced in values. With client_authentication = post, put the client id here. A name that
* repeats is refused, and so is one the app sends itself: client_secret_param, or with basic
* client_id and client_secret.
* Default: [{"name": "grant_type", "value": "client_credentials"}]

client_secret_param = <string>
* Used by oauth with client_authentication = post. The name of the form field the client secret
* (the secret `client_secret`) is sent as, in the token request and in the refresh request. It cannot be refresh_token (the
* refresh request sends the refresh token under that name). Default: client_secret

refresh_token_field = <string>
* Used by oauth. The dotted path of the refresh token in the token or refresh response.
* A key with a dot in its name can be typed as it is (see data_field in inputs.conf.spec).
* Default: refresh_token

rotate_refresh_token = true | false
* Used by oauth. When true, every new refresh token the server returns is saved as the
* secret `refresh_token` of the account, so the next run starts from it. When false nothing is
* ever written back: a refresh token the server returns is used for that run only.
* Default: false

refresh_url = <https URL>
* Used by oauth. Optional. The URL the refresh request is POSTed to. Takes no ${...}.
* Default: login_url

refresh_grant_params = <JSON array>
* Used by oauth. The form fields of the refresh request, as for auth_request_params. The app
* adds refresh_token=<the stored token> itself, and the client secret as client_authentication
* says, so a field named refresh_token or client_secret_param is refused, and with basic one
* named client_id or client_secret. Up to 50.
* Default: [{"name": "grant_type", "value": "refresh_token"}]
* The secrets of an oauth account are `client_secret` (required) and `refresh_token` (optional,
* an admin may set it, and a run saves each new one with rotate_refresh_token = true).
* To clear a revoked refresh token, use Delete under Refresh token on the Configuration page's
* account form, or send "secrets": {"refresh_token": null} in an update to the accounts endpoint.
* Neither can be used as ${secret:...} in a template of the account or of its collectors: the app
* sends them to the token server only.

hmac_algorithm = sha256 | sha512 | sha1
* Used by hmac. The hash the signature is made with. Case does not matter. Default: sha256

hmac_encoding = hex | base64
* Used by hmac. How the signature is written: hex is lower-case hexadecimal, base64 is
* standard base64 with padding. Default: hex

hmac_key_encoding = text | base64 | hex
* Used by hmac. How the secret hmac_key is written. Case does not matter. Default: text
* text: the key is its UTF-8 bytes, exactly as typed.
* base64: the standard alphabet (letters, digits, + and /) with = padding; - and _ are not
* accepted. hex: an even number of the characters 0-9 and a-f, in either case.
* With base64 or hex the decoded bytes are the key, and spaces and line breaks around it are
* ignored. A key that does not decode, or is blank, is refused when the account is saved (also
* when an update changes this setting and keeps the stored key) and ends a run before any request.
* It does not change how the signature is written (hmac_encoding does).

hmac_string_to_sign = <string>
* Used by hmac. The text that is signed, up to 8192 characters, on one line. ${method} (upper
* case), ${path} (the URL's path as sent, / when empty), ${query} (the query with its
* parameters sorted by name, then value, and URL-encoded with + for a space), ${body} (the
* request body, empty when there is none), ${body_sha256} (the hex SHA-256 of the body's
* bytes, of nothing when there is no body), ${timestamp} (epoch seconds), ${nonce} (32
* random hex characters, new for each request) and ${secret:<name>} are replaced. A line
* break is typed as \n and a backslash as \\, in the typed text only: a value that holds a
* backslash and an n is never changed. A real line break in the setting is refused.
* ${secret:hmac_key} cannot be used.
* Default: ${method}\n${path}\n${query}\n${timestamp}\n${body_sha256}

hmac_signature_header = <header name>
* Used by hmac. The request header the signature is sent in. Default: X-Signature

hmac_signature_expression = <string>
* Used by hmac. The value of hmac_signature_header. It must contain ${signature}; ${timestamp}
* and ${nonce} are also replaced. Example: HMAC ${signature}. Default: ${signature}

hmac_timestamp_header = <header name>
* Used by hmac. The request header the timestamp (epoch seconds) is sent in. It always is.
* Default: X-Timestamp

hmac_nonce_header = <header name>
* Used by hmac. Optional. The request header the nonce is sent in. Blank: no nonce header.
* When hmac_string_to_sign uses ${nonce}, this must be set or hmac_signature_expression must
* hold ${nonce}, or the account is refused: the server could not check the signature.
* The key of an hmac account is the secret `hmac_key` (required). It is read as
* hmac_key_encoding says, and it cannot be used as ${secret:...} in a template.
