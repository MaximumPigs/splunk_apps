# restcollector_accounts.conf: the accounts collectors choose by name.
#
# One stanza per account. An account holds the authentication a collector uses, so the
# same credentials are not typed again for every collector that calls one API, and
# rotating a password is done once. A collector names its account with `account =
# <name>` (see inputs.conf.spec).
#
# Secrets are never in this file. They live in storage/passwords in this app's
# namespace, with the realm restcollector_account_<name> and the secret's name as the
# user name (`password`, `client_secret`, `refresh_token`, `service_account_key`, or a named secret such as `apikey`). Create, change and delete
# accounts with the app's REST endpoint (/services/restcollector/accounts), which takes
# the secrets and never returns them; see the README's Accounts.

[<name>]
authentication = none | basic | login | oauth | google_service_account
* How each request of a collector that uses this account is authenticated. Default: none.
* none: no authentication. The account may still hold named secrets (an API key, for
* example), which a collector's templates read as ${secret:<name>}.
* basic: sends Authorization: Basic with username and the password.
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

username = <string>
* Used by basic and login. Required for them. For basic it must not hold a colon.
* The password is the secret `password` of the account (see the header).

login_url = <https URL>
* Used by login and oauth. Required. The URL the sign-in request (login) or the token request
* (oauth) is POSTed to. Takes no ${...}.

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

auth_header = <header name>
* Used by login and oauth. The request header that carries the token. Default: Authorization.

authorize_expression = <string>
* Used by login and oauth. The value of auth_header; ${token} is replaced. Default: Bearer ${token}

auth_request_headers = <JSON array>
* Used by login and oauth. Headers sent with the sign-in request (login) or with the token and
* refresh requests (oauth) only, as a JSON array of {"name": "...", "value": "..."}
* objects. Up to 50. ${username}, ${password} and ${secret:<name>} are replaced in values
* (oauth: ${secret:<name>} only).

scopes = <string>
* Used by google_service_account. Required. The OAuth scopes the token is for, separated by
* spaces or commas (each is stored once, with single spaces). At most 50 scopes and 4096
* characters. Example: https://www.googleapis.com/auth/admin.directory.user.readonly

subject = <email address>
* Used by google_service_account. Optional. The user the service account acts as
* (domain-wide delegation), sent as the JWT's sub claim. Blank: the service account itself.
* The service account's JSON key file is the secret `service_account_key` of the account.

auth_request_params = <JSON array>
* Used by oauth. The form fields of the token request, sent as application/x-www-form-urlencoded:
* a JSON array of {"name": "...", "value": "..."} objects. Up to 50. ${secret:<name>} is
* replaced in values. Put the client id here. A name that repeats, or that is the
* client_secret_param, is refused: the app adds the client secret itself.
* Default: [{"name": "grant_type", "value": "client_credentials"}]

client_secret_param = <string>
* Used by oauth. The name of the form field the client secret (the secret `client_secret`)
* is sent as, in the token request and in the refresh request. It cannot be refresh_token (the
* refresh request sends the refresh token under that name). Default: client_secret

refresh_token_field = <string>
* Used by oauth. The dotted path of the refresh token in the token or refresh response.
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
* adds refresh_token=<the stored token> and the client secret itself, so a field named
* refresh_token or client_secret_param is refused. Up to 50.
* Default: [{"name": "grant_type", "value": "refresh_token"}]
* The secrets of an oauth account are `client_secret` (required) and `refresh_token` (optional,
* an admin may set it, and a run saves each new one with rotate_refresh_token = true).
* Neither can be used as ${secret:...} in a template: the app sends them to the token server only.
