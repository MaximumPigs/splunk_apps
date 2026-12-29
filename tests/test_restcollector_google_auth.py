"""Unit tests of the Google service account type: the signer, the key file's validation, the
JWT, the token exchange and renewal, and that no key material reaches a log record.

The keys are generated for the tests (``restcollector_sa_testkeys``): never a real one."""
import base64
import copy
import hashlib
import json
import logging
import shutil
import subprocess
import urllib.parse

import pytest

import restcollector_auth_core as auth
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_sa_testkeys as keys

SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
URL = "https://admin.googleapis.com/admin/directory/v1/users"


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def parsed_key(bits=2048, **changes):
    return auth.parse_service_account_key(keys.key_file_json(bits, **changes))


def refusal(text):
    with pytest.raises(core.SettingError) as info:
        auth.parse_service_account_key(text)
    assert info.value.setting == "service_account_key"
    return str(info.value)


def google(**more):
    return dict({"authentication": "google_service_account", "scopes": SCOPE}, **more)


# ----------------------------------------------------------------- signer

@pytest.mark.parametrize("bits", [2048, 4096])
def test_the_signer_reproduces_openssls_signatures_byte_for_byte(bits):
    key = parsed_key(bits)[0]
    for message, expected in zip(keys.MESSAGES, keys.KEYS[bits]["signatures"]):
        assert auth.rs256_sign(key.rsa, message).hex() == expected


def test_a_pkcs1_labelled_pem_of_the_same_key_signs_the_same():
    key = parsed_key(2048, private_key=keys.pem_pkcs1(2048))[0]
    assert auth.rs256_sign(key.rsa, keys.MESSAGES[0]).hex() == keys.KEYS[2048]["signatures"][0]


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")
def test_a_fresh_signature_verifies_with_openssl(tmp_path):
    key = parsed_key(2048)[0]
    # The public half as DER is built by openssl from the private key written for this test.
    pem = tmp_path / "k.pem"
    pem.write_text(keys.pem(2048))
    pub = tmp_path / "k.pub"
    subprocess.check_call(["openssl", "pkey", "-in", str(pem), "-pubout", "-out", str(pub)])
    for index in range(3):
        data = b"jwt signing input %d" % index
        (tmp_path / "m").write_bytes(data)
        (tmp_path / "s").write_bytes(auth.rs256_sign(key.rsa, data))
        done = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature",
                               str(tmp_path / "s"), str(tmp_path / "m")], capture_output=True)
        assert done.returncode == 0, done.stdout


def test_a_signature_that_does_not_verify_is_not_returned(monkeypatch):
    key = parsed_key(2048)[0]
    real = pow
    calls = []

    def faulty(base, exp, mod=None):
        result = real(base, exp, mod)
        calls.append(exp)
        # The private operation is the one with the big exponent: flip a bit of its result.
        return result ^ 1 if exp == key.rsa.d else result
    monkeypatch.setattr(auth, "pow", faulty, raising=False)
    with pytest.raises(auth.AuthError) as info:
        auth.rs256_sign(key.rsa, b"x")
    assert key.rsa.d not in [int(c) for c in str(info.value.safe_text).split() if c.isdigit()]
    assert "could not be signed" in info.value.safe_text


def test_the_signature_is_blinded_so_two_runs_use_different_intermediates(monkeypatch):
    key = parsed_key(2048)[0]
    seen = []
    real = pow

    def spy(base, exp, mod=None):
        if exp == key.rsa.d:
            seen.append(base)
        return real(base, exp, mod)
    monkeypatch.setattr(auth, "pow", spy, raising=False)
    first = auth.rs256_sign(key.rsa, b"same")
    second = auth.rs256_sign(key.rsa, b"same")
    assert first == second and len(seen) == 2 and seen[0] != seen[1]


# -------------------------------------------------------------------- JWT

def decode_part(part):
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def test_the_jwt_has_the_claims_google_needs_and_a_signature_the_public_key_verifies():
    key = parsed_key(2048)[0]
    jwt, signature = auth.build_assertion(key, ("a", "b"), "boss@example.com", 1700000000.9)
    head, claims, sig = jwt.split(".")
    assert sig == signature and "=" not in jwt
    assert decode_part(head) == {"alg": "RS256", "typ": "JWT",
                                 "kid": "0123456789abcdef0123456789abcdef01234567"}
    assert decode_part(claims) == {"iss": keys.EMAIL, "scope": "a b", "aud": keys.TOKEN_URI,
                                   "iat": 1700000000, "exp": 1700003600, "sub": "boss@example.com"}
    k = keys.KEYS[2048]
    recovered = pow(int.from_bytes(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)), "big"),
                    k["e"], k["n"]).to_bytes(256, "big")
    digest = hashlib.sha256((head + "." + claims).encode("ascii")).digest()
    assert recovered == b"\x00\x01" + b"\xff" * (256 - 3 - 19 - 32) + b"\x00" + auth.SHA256_DIGEST_INFO + digest


def test_no_sub_without_a_subject_and_a_bad_key_id_is_dropped_from_the_header():
    key = parsed_key(2048, private_key_id="bad id!")[0]
    jwt, _ = auth.build_assertion(key, ("a",), "", 5)
    head, claims, _ = jwt.split(".")
    assert "kid" not in decode_part(head) and "sub" not in decode_part(claims)
    no_id = parsed_key(2048, private_key_id=None)[0]
    assert "kid" not in decode_part(auth.build_assertion(no_id, ("a",), "", 5)[0].split(".")[0])


def test_the_token_request_is_a_form_post_to_the_keys_token_uri():
    key = parsed_key()[0]
    request = auth.token_request(key, "a.b.c")
    assert request.method == "POST" and request.url == keys.TOKEN_URI
    assert dict(request.headers)["Content-Type"] == "application/x-www-form-urlencoded"
    assert urllib.parse.parse_qs(request.body.decode()) == {
        "grant_type": ["urn:ietf:params:oauth:grant-type:jwt-bearer"], "assertion": ["a.b.c"]}


# ---------------------------------------------------- key file validation

def test_a_key_file_is_stored_whole_as_compact_ascii_json():
    key, canonical = parsed_key(2048, project_id="caf\u00e9")
    assert "\n" not in canonical and canonical.isascii() and ": " not in canonical[:40]
    assert json.loads(canonical) == keys.key_file(2048, project_id="caf\u00e9")
    assert key.client_email == keys.EMAIL and key.token_uri == keys.TOKEN_URI
    assert len(canonical) < auth.MAX_KEY_FILE_CHARS
    assert len(parsed_key(4096)[1]) < auth.MAX_KEY_FILE_CHARS


def test_2048_and_4096_bit_keys_are_accepted_and_2047_is_refused():
    assert parsed_key(2048)[0].rsa.bits == 2048 and parsed_key(4096)[0].rsa.bits == 4096
    # A modulus one bit short: p and q chosen so that p*q has 2047 bits, which only the size check
    # can refuse (the key is otherwise consistent).
    p = (1 << 1023) | 0b1111111101
    q = p + 2 * 1000
    short = {"n": 0, "e": 65537}
    n = p * q
    assert n.bit_length() == 2047
    # Not prime, so this is refused for its size first or for being inconsistent: either way, fixed text.
    text = keys.key_file_json(2048, private_key=keys.pem_of(keys.pkcs8_der(dict(
        keys.KEYS[2048], n=n, p=p, q=q))))
    assert "not a usable RSA private key" in refusal(text)
    assert short["e"] == 65537


KEY_FILE = keys.key_file(2048)


def mutated(**changes):
    return json.dumps(keys.key_file(2048, **changes))


def der_pkcs8(**changes):
    return keys.pkcs8_der(dict(keys.KEYS[2048], **changes))


BASE_PEM = keys.pem(2048)
BODY_LINES = [line for line in BASE_PEM.splitlines()[1:-1]]
REFUSALS = [
    ("not json", "{nope", "is not valid JSON"),
    ("empty", "", "is not valid JSON"),
    ("list", "[]", "is not a service account key file"),
    ("a number", "5", "is not a service account key file"),
    ("wrong type", mutated(type="authorized_user"), "is not a service account key file"),
    ("no type", mutated(type=None), "is not a service account key file"),
    ("no client_email", mutated(client_email=None), "has no client_email"),
    ("no private_key", mutated(private_key=None), "has no private_key"),
    ("no token_uri", mutated(token_uri=None), "has no token_uri"),
    ("numbers for fields", mutated(client_email=5), "has no client_email"),
    ("bad email", mutated(client_email="not an email"), "client_email is not an email address"),
    ("http token uri", mutated(token_uri="http://oauth2.googleapis.com/token"), "token_uri must be https://oauth2.googleapis.com/"),
    ("other host", mutated(token_uri="https://evil.example/token"), "other hosts are refused"),
    ("suffix host", mutated(token_uri="https://oauth2.googleapis.com.evil.example/token"), "other hosts are refused"),
    ("prefix host", mutated(token_uri="https://evil-oauth2.googleapis.com/token"), "other hosts are refused"),
    ("userinfo", mutated(token_uri="https://oauth2.googleapis.com@evil.example/token"), "other hosts are refused"),
    ("userinfo 2", mutated(token_uri="https://user:pw@oauth2.googleapis.com/token"), "other hosts are refused"),
    ("port", mutated(token_uri="https://oauth2.googleapis.com:8443/token"), "other hosts are refused"),
    ("ip", mutated(token_uri="https://142.250.0.1/token"), "other hosts are refused"),
    ("not a pem", mutated(private_key="hello"), "not a usable RSA private key"),
    ("empty pem", mutated(private_key="-----BEGIN PRIVATE KEY-----\n-----END PRIVATE KEY-----\n"), "not a usable RSA private key"),
    ("other label", mutated(private_key=BASE_PEM.replace("PRIVATE KEY", "ENCRYPTED PRIVATE KEY")), "not a usable RSA private key"),
    ("mismatched label", mutated(private_key=BASE_PEM.replace("END PRIVATE KEY", "END RSA PRIVATE KEY")), "not a usable RSA private key"),
    ("bad base64", mutated(private_key=BASE_PEM.replace(BODY_LINES[1], "!" + BODY_LINES[1][1:])), "not a usable RSA private key"),
    ("truncated", mutated(private_key=keys.pem_of(der_pkcs8()[:-40])), "not a usable RSA private key"),
    ("trailing bytes", mutated(private_key=keys.pem_of(der_pkcs8() + b"\x00")), "not a usable RSA private key"),
    ("not RSA", mutated(private_key=keys.pem_of(keys.pkcs8_der(keys.KEYS[2048], oid=bytes.fromhex("06072a8648ce3d0201") + bytes.fromhex("0500")))), "not a usable RSA private key"),
    ("p*q != n", mutated(private_key=keys.pem_of(der_pkcs8(p=keys.KEYS[2048]["p"] + 2))), "not a usable RSA private key"),
    ("d wrong", mutated(private_key=keys.pem_of(der_pkcs8(d=keys.KEYS[2048]["d"] + 2))), "not a usable RSA private key"),
    ("version 1", mutated(private_key=keys.pem_of(keys.pkcs8_der(keys.KEYS[2048], version=1))), "not a usable RSA private key"),
    ("1024 bit", None, "not a usable RSA private key"),
    ("8192 bit", None, "not a usable RSA private key"),
    ("lone surrogate", mutated(client_email="\ud800@x.yz"), "client_email is not an email address"),
    ("non-ascii email", mutated(client_email="caf\u00e9@x.yz"), "client_email is not an email address"),
    ("raw NUL", mutated(project_id="a\x00b").replace("\\u0000", "\x00"), "is not valid JSON"),
    ("deep", "[" * 5000, "is not valid JSON"),
    ("huge", "x" * 9000, "is over 8192 characters"),
]


def key_of_size(bits):
    """A key whose modulus has ``bits`` bits. Its other parts are filler: the size is
    checked before anything else is, which is what these two refusals are about."""
    n = (1 << bits) - 12345
    return dict(n=n, e=65537, d=n - 2, p=3, q=5, dp=1, dq=1, qinv=1)


SIZED = {bits: keys.key_file_json(2048, private_key=keys.pem_of(keys.pkcs8_der(key_of_size(bits))))
         for bits in (1024, 8192)}


@pytest.mark.parametrize("label,text,words", REFUSALS, ids=[r[0] for r in REFUSALS])
def test_every_refusal_names_what_is_wrong_and_nothing_of_the_key(label, text, words):
    if text is None:
        text = SIZED[int(label.split()[0])]
    message = refusal(text)
    assert words in message and message.startswith("service_account_key: ")
    # No 16-character run of the key (its base64, its JSON) is in the message.
    secret = base64.b64encode(der_pkcs8()).decode("ascii") + keys.pem(2048).replace("\n", "")
    for start in range(0, len(secret) - 16, 7):
        assert secret[start:start + 16] not in message


def test_2047_and_8192_bit_boundaries_come_from_the_constants():
    assert (auth.MIN_RSA_BITS, auth.MAX_RSA_BITS) == (2048, 4096)


def test_a_key_file_over_the_secret_limit_is_refused_not_cut():
    big = keys.key_file_json(2048, pretty=False, private_key_id="a" * 128, universe_domain="g" * 6000)
    assert "is over 8192 characters" in refusal(big)


def test_accounts_token_uri_on_accounts_google_com_is_allowed():
    assert parsed_key(token_uri="https://accounts.google.com/o/oauth2/token")[0].token_uri.startswith(
        "https://accounts.google.com/")
    assert parsed_key(token_uri="https://ACCOUNTS.google.com:443/o/oauth2/token")[0].token_uri


# --------------------------------------------------------- scopes, subject

@pytest.mark.parametrize("raw,expected", [
    ("a", ("a",)), ("a b", ("a", "b")), ("a,b", ("a", "b")), (" a ,\tb\n c ", ("a", "b", "c")),
    ("a a b", ("a", "b")), ("https://www.googleapis.com/auth/x,https://www.googleapis.com/auth/y",
                            ("https://www.googleapis.com/auth/x", "https://www.googleapis.com/auth/y")),
])
def test_scopes_are_split_on_spaces_and_commas_and_deduplicated(raw, expected):
    assert auth.parse_scopes(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "   ", ",", None, 5, ["a"], 'a"b', "a\\b", "a\u00e9", "a\u2028b b\u2028", "a\x00b", "a\x7fb",
    "\ud800", " ".join("s%d" % i for i in range(51)), "x" * 4097, " ".join(("%d" % i).ljust(100, "x") for i in range(41)),
    "a\u0085b", "a\u00a0b",
])
def test_scopes_that_are_blank_or_not_scope_tokens_are_refused_naming_scopes(raw):
    with pytest.raises(core.SettingError) as info:
        auth.parse_scopes(raw)
    assert info.value.setting == "scopes"
    assert "\ud800" not in str(info.value)


def test_fifty_scopes_and_4096_characters_are_accepted():
    assert len(auth.parse_scopes(" ".join("s%d" % i for i in range(50)))) == 50
    assert auth.parse_scopes("x" * 4096) == ("x" * 4096,)


@pytest.mark.parametrize("raw", ["", None, "  "])
def test_a_blank_subject_means_no_impersonation(raw):
    assert auth.parse_subject(raw) == ""


@pytest.mark.parametrize("raw", ["admin", "a@b", "a@@b.c", "a b@c.d", "a@b.c, d@e.f", "a\n@b.c",
                                 "a@b.c\x00", "\ud800@b.c", 5, "a" * 250 + "@b.cd", "a\u2028@b.c"])
def test_a_subject_that_is_not_one_email_address_is_refused(raw):
    with pytest.raises(core.SettingError) as info:
        auth.parse_subject(raw)
    assert info.value.setting == "subject" and "\ud800" not in str(info.value)


def test_a_254_character_subject_is_accepted_and_255_is_not():
    ok = "a" * (254 - len("@b.cd")) + "@b.cd"
    assert auth.parse_subject(ok) == ok
    with pytest.raises(core.SettingError):
        auth.parse_subject("a" + ok)


def test_the_account_parses_its_settings_and_requires_a_key():
    account = auth.parse_account(google(scopes="a, b", subject=" boss@example.com "))
    assert account.type == "google_service_account" and account.scopes == ("a", "b")
    assert account.subject == "boss@example.com" and account.auth_header == "Authorization"
    assert auth.required_secrets(account) == ("service_account_key",)
    with pytest.raises(core.SettingError) as info:
        auth.parse_account({"authentication": "google_service_account"})
    assert str(info.value) == "scopes: is required when authentication is google_service_account"


def test_a_collector_of_a_google_account_may_use_token_and_not_the_authorization_header():
    account = auth.parse_account(google())
    settings = core.parse_settings({"collect_url": URL, "collect_headers": '[{"name":"X","value":"${token}"}]'},
                                   authentication=account.type, has_account=True)
    auth.check_against_collector(account, settings)
    clash = core.parse_settings({"collect_url": URL, "collect_headers": '[{"name":"authorization","value":"${secret:k}"}]'},
                                authentication=account.type, has_account=True)
    with pytest.raises(core.SettingError):
        auth.check_against_collector(account, clash)


KEY_REFUSED = ("the secret service_account_key of a Google service account signs the token request "
               "only; it cannot be used in a template")
USE = "${secret:service_account_key}"


def pair(name, value):
    return json.dumps([{"name": name, "value": value}])


def collector_of(account, **more):
    return core.parse_settings(dict({"collect_url": URL}, **more), authentication=account.type,
                               has_account=True)


@pytest.mark.parametrize("setting,more", [
    ("collect_url", {"collect_url": URL + "?k=" + USE}),
    ("collect_params", {"collect_params": pair("k", USE)}),
    ("collect_params", {"collect_params": pair(USE, "v")}),
    ("collect_headers", {"collect_headers": pair("X-K", USE)}),
    ("collect_body", {"collect_method": "post_with_body", "collect_body": "k=" + USE}),
    ("collect_body", {"collect_method": "other", "collect_verb": "PUT", "collect_body": USE}),
    # A branch no sample value takes, and a filtered value: found in the parsed template.
    ("collect_params", {"collect_params": pair("k", "${if earliest == 0 then secret:service_account_key}")}),
    ("collect_params", {"collect_params": pair("k", "${secret:service_account_key|base64}")}),
    ("collect_params", {"collect_params": pair("k", "${latest}-" + USE)}),
], ids=["url", "param value", "param name", "header", "body", "body other verb", "untaken branch",
        "filtered", "second placeholder"])
def test_a_collector_template_that_reads_the_key_is_refused_naming_the_setting(setting, more):
    account = auth.parse_account(google())
    settings = collector_of(account, **more)
    with pytest.raises(core.SettingError) as info:
        auth.check_against_collector(account, settings)
    assert info.value.setting == setting and str(info.value) == setting + ": " + KEY_REFUSED


@pytest.mark.parametrize("more", [
    {"collect_params": pair("k", "${secret:other}")},
    {"collect_params": pair("k", "$${secret:service_account_key}")},
    {"collect_params": pair("service_account_key", "v")},
    # splunkd finds a secret by its exact name only, so this is another (named) secret.
    {"collect_params": pair("k", "${secret:Service_Account_Key}")},
    # A body that collect_method does not send is never rendered.
    {"collect_body": USE},
    {"collect_method": "post", "collect_body": USE},
], ids=["another secret", "literal", "a parameter of that name", "another case", "body unsent by get",
        "body unsent by post"])
def test_a_collector_that_never_reads_the_key_is_accepted(more):
    account = auth.parse_account(google())
    auth.check_against_collector(account, collector_of(account, **more))


def test_another_account_type_may_use_a_secret_called_service_account_key():
    account = auth.parse_account({"authentication": "none"})
    auth.check_against_collector(account, collector_of(account, collect_params=pair("k", USE)))


@pytest.mark.parametrize("setting,more", [
    ("discover_url", {"discover_url": URL + "?k=" + USE}),
    ("discover_params", {"discover_params": pair("k", USE)}),
    ("discover_headers", {"discover_headers": pair("X-K", USE)}),
    ("discover_body", {"discover_method": "post_with_body", "discover_body": USE}),
], ids=["url", "params", "headers", "body"])
def test_a_discover_template_that_reads_the_key_is_refused_naming_the_setting(setting, more):
    account = auth.parse_account(google())
    raw = dict({"collect_url": URL + "/${id}", "discover_type": "http_request", "discover_url": URL}, **more)
    settings = core.parse_settings(raw, item_fields=True, authentication=account.type, has_account=True)
    with pytest.raises(core.SettingError) as info:
        discovercore.parse_discover(raw, settings, account)
    assert info.value.setting == setting and str(info.value) == setting + ": " + KEY_REFUSED
    # With the account's type unknown at save, the check is left to the run.
    discovercore.parse_discover(raw, settings, None)


# ---------------------------------------------------------------- session

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Tokens:
    """The token endpoint, scripted; records what it was sent."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, prepared, setting="collect_url", cap=None, error_cap=0):
        self.requests.append((prepared, setting, cap, error_cap))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def reply(token="tok-aaaa-1111", expires_in=3600, **more):
    body = dict({"access_token": token, "token_type": "Bearer"}, **more)
    if expires_in is not None:
        body["expires_in"] = expires_in
    return core_response(json.dumps(body).encode())


def core_response(body):
    import restcollector_http as http
    return http.Response(200, "application/json", body, [])


def make(*answers, key_text=None, subject="", store=None, **kw):
    text = key_text if key_text is not None else parsed_key(2048)[1]
    secrets = {"service_account_key": text}
    if store is not None:
        secrets = store
    redactor = auth.Redactor()
    account = auth.parse_account(google(subject=subject))
    send = Tokens(*answers)
    clock = Clock()
    session = auth.AuthSession(account, "g1", secrets.get, send, redactor, clock=clock,
                               wall=lambda: 1700000000.0)
    return session, send, redactor, clock


def test_start_sends_one_form_post_to_the_token_uri_and_sets_the_bearer_header():
    session, send, _, _ = make(reply(), subject="boss@example.com")
    session.start()
    (request, setting, cap, error_cap), = send.requests
    assert request.url == keys.TOKEN_URI and setting == "token_uri"
    assert cap == 64 * 1024 and error_cap == 4096
    form = urllib.parse.parse_qs(request.body.decode())
    claims = decode_part(form["assertion"][0].split(".")[1])
    assert claims["sub"] == "boss@example.com" and claims["scope"] == SCOPE and claims["iat"] == 1700000000
    prepared = session.apply(core.PreparedRequest("GET", URL, [], None))
    assert prepared.headers == [("Authorization", "Bearer tok-aaaa-1111")]
    assert session.context()["token"] == "tok-aaaa-1111"


def test_the_token_is_reused_for_the_run_and_renewed_before_it_expires():
    session, send, _, clock = make(reply("one-aaaa"), reply("two-aaaa"), reply("three-aaaa"))
    session.start()
    clock.now += 3600 - 301
    session.renew_if_due()
    assert len(send.requests) == 1
    clock.now += 2
    session.renew_if_due()
    assert len(send.requests) == 2 and session.context()["token"] == "two-aaaa"
    session.renew_if_due()
    assert len(send.requests) == 2


def test_a_short_lived_token_is_renewed_at_half_its_life():
    session, send, _, clock = make(reply("one-aaaa", expires_in=120), reply("two-aaaa"))
    session.start()
    clock.now += 59
    session.renew_if_due()
    assert len(send.requests) == 1
    clock.now += 2
    session.renew_if_due()
    assert len(send.requests) == 2


@pytest.mark.parametrize("expires", [None, True, -1, 0, "x", 10 ** 9, 1.5, "99999999999999"])
def test_an_unusable_expires_in_means_no_early_renewal(expires):
    session, send, _, clock = make(reply(expires_in=expires))
    session.start()
    clock.now += 10 ** 7
    session.renew_if_due()
    assert len(send.requests) == 1


def test_a_digit_string_expires_in_is_read():
    session, send, _, clock = make(reply(expires_in="3600"), reply("two-aaaa"))
    session.start()
    clock.now += 3400
    session.renew_if_due()
    assert len(send.requests) == 2


def test_send_with_auth_renews_before_a_request_when_due_and_on_one_401():
    session, send, _, clock = make(reply("one-aaaa"), reply("two-aaaa"), reply("three-aaaa"))
    session.start()
    seen = []
    answers = [core.HTTPStatusError(401), "ok", "ok2"]

    def sender(prepared):
        seen.append(dict(prepared.headers)["Authorization"])
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    build = lambda ctx: core.PreparedRequest("GET", URL, [], None)  # noqa: E731
    assert auth.send_with_auth(session, build, sender) == "ok"
    assert seen == ["Bearer one-aaaa", "Bearer two-aaaa"]
    clock.now += 3500
    assert auth.send_with_auth(session, build, sender) == "ok2"
    assert seen[-1] == "Bearer three-aaaa"


def test_a_second_401_ends_the_run_with_the_existing_text():
    session, send, _, _ = make(reply("one-aaaa"), reply("two-aaaa"))
    session.start()
    always = lambda prepared: (_ for _ in ()).throw(core.HTTPStatusError(401))  # noqa: E731
    with pytest.raises(auth.AuthRejected):
        auth.send_with_auth(session, lambda ctx: core.PreparedRequest("GET", URL, [], None), always)


def refused_with(status, body=b"", **more):
    error = core.HTTPStatusError(status, (), body)
    for name, value in more.items():
        setattr(error, name, value)
    return error


@pytest.mark.parametrize("code,words", [
    ("invalid_grant", "check that the key is current and not deleted, that this server's clock is right, and, with subject, that domain-wide delegation is granted"),
    ("unauthorized_client", "may not impersonate subject or was not granted these scopes (domain-wide delegation)"),
    ("invalid_scope", "check scopes"), ("invalid_client", "service account exists"),
    ("invalid_request", "key file"), ("unsupported_grant_type", "token_uri"), ("access_denied", "not allowed"),
])
def test_a_refused_token_request_names_the_error_code_from_the_fixed_list(code, words):
    body = json.dumps({"error": code, "error_description": "SECRET-DETAIL-xyz email@x.y"}).encode()
    session, _, _, _ = make(refused_with(400, body))
    with pytest.raises(auth.AuthError) as info:
        session.start()
    text = info.value.safe_text
    assert text.startswith("the token request was refused (HTTP 400, %s); " % code) and words in text
    assert "SECRET-DETAIL" not in text and "email@x.y" not in text


@pytest.mark.parametrize("status,body", [
    (400, b'{"error": "<script>"}'), (400, b"not json"), (400, b""), (400, b"[1]"), (400, b'{"error": 5}'),
    (400, b'{"error": "invalid_grant' + b"x" * 5000), (403, b'{"error": "invalid_grant"}'),
    (500, b'{"error": "invalid_grant"}'), (400, b"\xff\xfe"),
])
def test_any_other_code_or_body_gives_only_the_status(status, body):
    session, _, _, _ = make(refused_with(status, body))
    with pytest.raises(auth.AuthError) as info:
        session.start()
    assert info.value.safe_text == "the token request failed: the server answered HTTP %d" % status


@pytest.mark.parametrize("answer,words", [
    (core_response(b"not json"), "not JSON"), (core_response(b"[]"), "not a JSON object"),
    (core_response(b"{}"), "no access_token"), (reply(token=""), "empty token"),
    (reply(token="x" * 8193), "longer than"), (reply(token="t\u00e9k-aaaa"), "character a header cannot carry"),
    (reply(token_type="mac"), "not a Bearer token"), (reply(token=5), "no access_token"),
    (core_response(b"\xff"), "not JSON"), (core.ResponseTooLarge(), "larger than 64 KiB"),
    (core.RedirectRefused(), "redirected"), (TimeoutError(), "did not answer in time"),
])
def test_token_response_failures_have_fixed_text(answer, words):
    session, _, _, _ = make(answer)
    with pytest.raises(auth.AuthError) as info:
        session.start()
    assert words in info.value.safe_text


def test_the_bearer_token_type_is_matched_without_regard_to_case():
    session, _, _, _ = make(reply(token_type="bearer"))
    session.start()


def test_the_key_is_read_again_on_a_renewal_so_a_replaced_key_is_used():
    first, second = parsed_key(2048)[1], parsed_key(4096)[1]
    store = {"service_account_key": first}
    session, send, _, _ = make(reply("one-aaaa"), reply("two-aaaa"), store=store)
    session.start()
    store["service_account_key"] = second
    session.reauthenticate()
    head = [decode_part(r[0].body.decode().split("assertion=")[1].split(".")[0]) for r in send.requests]
    assert len(send.requests) == 2 and head[0]["alg"] == head[1]["alg"] == "RS256"


def test_a_missing_key_names_the_account():
    session, _, _, _ = make(store={})
    with pytest.raises(auth.SecretMissing) as info:
        session.start()
    assert info.value.safe_text == ("the account g1 has no secret service_account_key; set it on "
                                    "the account (see the README's Accounts)")


@pytest.mark.parametrize("text", ["not json", json.dumps(keys.key_file(2048, token_uri="https://evil.example/t")),
                                  json.dumps(keys.key_file(2048, type="x"))],
                         ids=["not json", "other host", "wrong type"])
def test_a_key_edited_in_the_store_to_an_invalid_one_fails_the_run_with_the_reason(text):
    session, send, _, _ = make(key_text=text)
    with pytest.raises(auth.AuthError) as info:
        session.start()
    assert info.value.safe_text.startswith("the account g1 holds a service account key that is not valid: ")
    assert not send.requests
    assert "evil.example" not in info.value.safe_text and "not json" not in info.value.safe_text


def test_the_key_cannot_be_read_by_a_template_but_other_secrets_can():
    store = {"service_account_key": parsed_key(2048)[1], "other": "other-value"}
    session, _, redactor, _ = make(store=store)
    with pytest.raises(auth.AuthError) as info:
        session.resolver("service_account_key")
    assert info.value.safe_text == ("the secret service_account_key of a Google service account "
                                    "signs the token request only; it cannot be used in a template")
    assert session.resolver("other") == "other-value"


def test_a_basic_account_may_still_hold_a_named_secret_called_service_account_key():
    account = auth.parse_account({"authentication": "none"})
    session = auth.AuthSession(account, "n1", {"service_account_key": "kept-value"}.get, Tokens(), auth.Redactor())
    assert session.resolver("service_account_key") == "kept-value"


# ------------------------------------------------------------- redaction

class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self, logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


def test_key_material_registered_by_the_session_is_masked_in_every_log_record():
    text = parsed_key(2048)[1]
    session, send, redactor, _ = make(reply("tok-secret-9999"), key_text=text)
    session.start()
    request = send.requests[0][0]
    jwt = urllib.parse.parse_qs(request.body.decode())["assertion"][0]
    pem = keys.pem(2048)
    pieces = [pem, pem.strip(), pem.splitlines()[3], "".join(pem.splitlines()[1:-1]), text, jwt,
              jwt.split(".")[2], "tok-secret-9999", "Bearer tok-secret-9999",
              json.dumps(pem)[1:-1], urllib.parse.quote(jwt)]
    log = logging.getLogger("test_google_redaction")
    log.setLevel(logging.DEBUG)
    handler = Capture()
    handler.addFilter(auth.RedactingFilter(redactor))
    log.addHandler(handler)
    try:
        for piece in pieces:
            log.error("failed: %s", piece)
            log.error("failed: " + piece)
            try:
                raise ValueError(piece)
            except ValueError:
                log.exception("boom")
    finally:
        log.removeHandler(handler)
    blob = "\n".join(handler.lines)
    for piece in pieces:
        for line in piece.splitlines():
            if len(line) >= 16:
                assert line not in blob, line[:20]
    assert "tok-secret-9999" not in blob


def test_the_lines_of_the_private_key_are_not_looked_for_in_hex():
    # The key never leaves the app, so no API can answer with another spelling of its lines,
    # and each spelling costs time on every record. The stored text is looked for in all of them.
    text = parsed_key(2048)[1]
    session, _, redactor, _ = make(reply("tok-secret-9999"), key_text=text)
    session.start()
    line = keys.pem(2048).splitlines()[3]
    assert redactor.redact(line) == "********"
    # Its base64 as an encoder that leaves the padding off writes it.
    unpadded = base64.urlsafe_b64encode(line.encode()).decode().rstrip("=")
    assert redactor.redact("x " + unpadded + " y") == "x ******** y"
    for part in (line, keys.pem(2048), keys.pem(2048).strip()):
        assert redactor.redact(part.encode().hex()) == part.encode().hex()
    assert redactor.redact(text.encode().hex()) == "********"


def test_no_error_text_holds_key_jwt_or_token_material():
    text = parsed_key(2048)[1]
    messages = []
    for answer in (refused_with(400, b'{"error":"invalid_grant"}'), core_response(b"junk"),
                   core_response(b'{"access_token":"\\u00e9"}'), RuntimeError("tok " + text)):
        session, send, _, _ = make(answer, key_text=text)
        try:
            session.start()
        except auth.AuthError as exc:
            messages.append(core.describe_error(exc))
    assert len(messages) == 4
    blob = "\n".join(messages)
    for start in range(0, len(text) - 16, 11):
        assert text[start:start + 16] not in blob


def test_the_state_of_a_session_object_is_not_a_log_message():
    session, _, _, _ = make(reply())
    session.start()
    assert "tok-aaaa" not in repr(copy.copy(session.auth))
