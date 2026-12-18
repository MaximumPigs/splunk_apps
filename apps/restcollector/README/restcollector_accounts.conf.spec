# restcollector_accounts.conf: the accounts collectors choose by name.
#
# One stanza per account. An account holds the authentication a collector uses, so the
# same credentials are not typed again for every collector that calls one API, and
# rotating a password is done once. A collector names its account with `account =
# <name>` (see inputs.conf.spec).
#
# Secrets are never in this file. They live in storage/passwords in this app's
# namespace, with the realm restcollector_account_<name> and the secret's name as the
# user name (`password`, `service_account_key`, or a named secret such as `apikey`). Create, change and delete
# accounts with the app's REST endpoint (/services/restcollector/accounts), which takes
# the secrets and never returns them; see the README's Accounts.

[<name>]
authentication = none | basic | login | google_service_account
* How each request of a collector that uses this account is authenticated. Default: none.
* none: no authentication. The account may still hold named secrets (an API key, for
* example), which a collector's templates read as ${secret:<name>}.
* basic: sends Authorization: Basic with username and the password.
* login: signs in once per run at login_url, then sends the token with each request.
* ${token} is then also available in collect_url, collect_params, collect_headers
* and collect_body. A 401 answer causes one sign-in again and one retry.
* google_service_account: signs a JWT with the service account's key (RS256), exchanges it
* at the key's token_uri for an access token once per run, and sends Authorization: Bearer
* with each request. The token is renewed before it expires on a long run. ${token} is
* available as for login. The key is the secret service_account_key (see below).

username = <string>
* Used by basic and login. Required for them. For basic it must not hold a colon.
* The password is the secret `password` of the account (see the header).

login_url = <https URL>
* Used by login. Required. The URL the sign-in request is POSTed to. Takes no ${...}.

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

scopes = <string>
* Used by google_service_account. Required. The OAuth scopes the token is for, separated by
* spaces or commas (each is stored once, with single spaces). At most 50 scopes and 4096
* characters. Example: https://www.googleapis.com/auth/admin.directory.user.readonly

subject = <email address>
* Used by google_service_account. Optional. The user the service account acts as
* (domain-wide delegation), sent as the JWT's sub claim. Blank: the service account itself.
* The service account's JSON key file is the secret `service_account_key` of the account.
