"""HMAC request signing (an account of type hmac): the settings and their refusals, the
string to sign, the signature against known vectors, and the headers a signed request
carries. Pure logic only; whole runs are in test_restcollector_input_hmac.py."""
import base64
import hashlib
import hmac
import urllib.parse

import pytest

import restcollector_auth_core as auth_core
import restcollector_core as core

KEY = "k3y-for-tests"
NOW = 1_700_000_000
NONCE = "00112233445566778899aabbccddeeff"
URL = "https://api.example.com/v1/x?b=2&a=1&a=0&s=a%20b"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def account(**more):
    raw = {"authentication": "hmac"}
    raw.update(more)
    return auth_core.parse_account(raw)


def request(url=URL, method="GET", body=None, headers=()):
    return core.PreparedRequest(method, url, list(headers), body)


def nothing(_name):
    raise AssertionError("no secret is read")


def signed(auth, prepared=None, key=KEY, timestamp=NOW, nonce=NONCE):
    return auth_core.sign_request(auth, prepared or request(), key.encode("utf-8"), timestamp, nonce,
                                  nothing)


def header(prepared, name):
    found = [v for n, v in prepared.headers if n.lower() == name.lower()]
    assert len(found) == 1, (name, prepared.headers)
    return found[0]


def mock_string_to_sign(method, path, query, timestamp, body):
    """The reference: infra/mock_api/lambda/mock_api.py ``string_to_sign``, which is not in this
    repository. ``query`` is a dict, as the mock's request holds it."""
    canonical = urllib.parse.urlencode(sorted((k, v) for k, v in query.items()))
    return "\n".join([method, path, canonical, timestamp, hashlib.sha256(body.encode("utf-8")).hexdigest()])


# ------------------------------------------------------------- the settings

def test_the_defaults_are_sha256_hex_and_the_mocks_layout():
    auth = account()
    assert auth.type == "hmac"
    assert (auth.hmac_algorithm, auth.hmac_encoding) == ("sha256", "hex")
    assert (auth.signature_header, auth.timestamp_header, auth.nonce_header) == (
        "X-Signature", "X-Timestamp", "")
    assert auth_core.required_secrets(auth) == ("hmac_key",)
    assert "hmac" not in core.TOKEN_TYPES


def test_the_string_to_sign_matches_the_mocks_for_the_same_request():
    auth = account()
    body = '{"a": "é\\n"}'
    prepared = request("https://h.example.test/auth/hmac?z=a+b&b=1&y=%7E%20c", "POST", body.encode())
    text = auth_core.string_to_sign(auth, auth_core.sign_context(prepared, NOW, NONCE, nothing))
    reference = mock_string_to_sign("POST", "/auth/hmac", {"z": "a b", "b": "1", "y": "~ c"},
                                    str(NOW), body)
    assert text == reference


def test_known_string_to_sign_for_the_default_template():
    text = auth_core.string_to_sign(account(), auth_core.sign_context(request(), NOW, NONCE, nothing))
    assert text == "GET\n/v1/x\na=0&a=1&b=2&s=a+b\n%d\n%s" % (NOW, EMPTY_SHA256)


# Pinned literals, computed outside the code under test (hmac.new over the string to sign
# "GET\n/v1/x\na=0&a=1&b=2&s=a+b\n1700000000\n<sha256 of nothing>", key k3y-for-tests).
SIGNATURES = [
    ("sha256", "hex", "9347ab43b0a9d2585998467013317b6e13f10cede052b5e82c85e7e8e561ccec"),
    ("sha256", "base64", "k0erQ7Cp0lhZmEZwEzF7bhPxDO3gUrXoLIXn6OVhzOw="),
    ("sha512", "hex", "02aa247437ffc0e74660a7b401812d249c15a2dd06cde18de474824e2db81222190dc7b6"
                      "9622194cc3fcc154f7b714706b0cdda632f3bb7231f7733733113999"),
    ("sha1", "hex", "a609a7c0f45346772aa41320d8cb0161f6b60dcc"),
    ("sha1", "base64", "pgmnwPRTRncqpBMg2MsBYfa2Dcw="),
]


@pytest.mark.parametrize("algorithm,encoding,expected", SIGNATURES)
def test_a_signature_is_the_hmac_of_the_string_to_sign(algorithm, encoding, expected):
    auth = account(hmac_algorithm=algorithm, hmac_encoding=encoding)
    prepared = signed(auth)
    assert header(prepared, "X-Signature") == expected
    assert header(prepared, "X-Timestamp") == str(NOW)


@pytest.mark.parametrize("algorithm,expected", [
    ("sha256", "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
    ("sha512", "164b7a7bfcf819e2e395fbe73b56e0a387bd64222e831fd610270cd7ea2505549758bf75c05a994a"
               "6d034f65f8f0e6fdcaeab1a34d4a6b4b636e070a38bce737"),
    ("sha1", "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79")])
def test_the_published_vectors_of_rfc_4231_and_2202(algorithm, expected):
    # Key "Jefe", data "what do ya want for nothing?": the test case 2 of both RFCs.
    auth = account(hmac_algorithm=algorithm, hmac_string_to_sign="${body}")
    prepared = signed(auth, request("https://h.example.test/p", "POST",
                                    b"what do ya want for nothing?"), key="Jefe")
    assert header(prepared, "X-Signature") == expected


def test_base64_is_the_standard_alphabet_with_padding():
    auth = account(hmac_encoding="base64", hmac_string_to_sign="${body}")
    prepared = signed(auth, request("https://h.example.test/p", "POST",
                                    b"what do ya want for nothing?"), key="Jefe")
    assert header(prepared, "X-Signature") == "W9zBRr9gdU5qBCQmCJV1x1oAPwidJzmDnexYuWTsOEM="


def test_a_post_body_is_hashed_as_the_bytes_sent_and_none_as_empty():
    context = auth_core.sign_context(request(method="POST", body="é".encode()), NOW, NONCE, nothing)
    assert context["body_sha256"] == hashlib.sha256("é".encode()).hexdigest()
    assert context["body"] == "é"
    none = auth_core.sign_context(request(), NOW, NONCE, nothing)
    assert none["body_sha256"] == EMPTY_SHA256 and none["body"] == ""


def test_the_context_has_the_documented_values():
    context = auth_core.sign_context(request("https://h.example.test"), NOW, NONCE, nothing)
    assert context["method"] == "GET" and context["path"] == "/"
    assert context["query"] == "" and context["timestamp"] == str(NOW)
    assert context["nonce"] == NONCE


def test_the_query_is_sorted_by_name_then_value_and_encoded_with_plus_for_space():
    assert auth_core.canonical_query("https://h/p?b=2&a=1&a=0&s=a%20b") == "a=0&a=1&b=2&s=a+b"
    assert auth_core.canonical_query("https://h/p?x=%7E%20c&k=&flag") == "flag=&k=&x=~+c"
    assert auth_core.canonical_query("https://h/p") == ""
    assert auth_core.canonical_query("https://h/p?") == ""


def test_the_method_is_upper_case_and_the_path_is_as_sent():
    context = auth_core.sign_context(request("https://h/Some%20Path/x", "post"), NOW, NONCE, nothing)
    assert context["method"] == "POST" and context["path"] == "/Some%20Path/x"


def test_a_line_break_is_typed_as_backslash_n_and_a_backslash_as_two():
    auth = account(hmac_string_to_sign="${method}\\n${path}\\\\${timestamp}")
    text = auth_core.string_to_sign(auth, auth_core.sign_context(request(), NOW, NONCE, nothing))
    assert text == "GET\n/v1/x\\%d" % NOW


def test_other_backslash_sequences_stay_as_typed():
    auth = account(hmac_string_to_sign="a\\tb\\x\\")
    assert auth_core.string_to_sign(auth, auth_core.sign_context(request(), NOW, NONCE, nothing)) \
        == "a\\tb\\x\\"


def test_a_backslash_n_inside_a_value_is_never_a_line_break():
    auth = account(hmac_string_to_sign="${body}|${method}")
    prepared = request("https://h/p", "POST", b"line\\none")
    text = auth_core.string_to_sign(auth, auth_core.sign_context(prepared, NOW, NONCE, nothing))
    assert text == "line\\none|POST"


def test_a_dollar_escape_gives_a_literal_placeholder():
    auth = account(hmac_string_to_sign="$${method}${method}")
    assert auth_core.string_to_sign(auth, auth_core.sign_context(request(), NOW, NONCE, nothing)) \
        == "${method}GET"


def test_the_nonce_and_a_time_filter_are_available():
    auth = account(hmac_string_to_sign="${nonce}:${timestamp|iso8601}", hmac_nonce_header="X-Nonce")
    prepared = signed(auth)
    assert header(prepared, "X-Nonce") == NONCE
    text = auth_core.string_to_sign(auth, auth_core.sign_context(request(), NOW, NONCE, nothing))
    assert text.startswith(NONCE + ":2023-11-14T22:13:20")


def test_the_signature_header_value_is_a_template():
    auth = account(hmac_signature_expression="HMAC keyId=1,ts=${timestamp},sig=${signature}",
                   hmac_signature_header="Authorization")
    prepared = signed(auth)
    value = header(prepared, "Authorization")
    assert value.startswith("HMAC keyId=1,ts=%d,sig=" % NOW) and len(value.split("sig=")[1]) == 64


def test_the_nonce_may_travel_in_the_signature_value_instead_of_a_header():
    auth = account(hmac_string_to_sign="${nonce}",
                   hmac_signature_expression="${nonce}.${signature}")
    assert header(signed(auth), "X-Signature").startswith(NONCE + ".")


def test_the_headers_are_appended_to_the_ones_already_there():
    prepared = signed(account(hmac_nonce_header="X-Nonce"),
                      request(headers=[("Accept", "x")]))
    assert [n for n, _ in prepared.headers] == ["Accept", "X-Signature", "X-Timestamp", "X-Nonce"]


def test_a_different_timestamp_or_nonce_gives_a_different_signature():
    auth = account(hmac_string_to_sign="${nonce}${timestamp}", hmac_nonce_header="X-Nonce")
    one = header(signed(auth), "X-Signature")
    assert one != header(signed(auth, timestamp=NOW + 1), "X-Signature")
    assert one != header(signed(auth, nonce="f" * 32), "X-Signature")


def test_a_non_ascii_key_and_body_are_signed_as_utf_8():
    auth = account(hmac_string_to_sign="${body}")
    prepared = signed(auth, request("https://h/p", "POST", "héllo".encode()), key="clé")
    assert header(prepared, "X-Signature") == hmac.new("clé".encode(), "héllo".encode(),
                                                       hashlib.sha256).hexdigest()


def test_the_key_is_never_in_the_signed_request():
    prepared = signed(account(hmac_nonce_header="X-Nonce"))
    assert KEY not in repr(prepared)


# --------------------------------------------------------------- refusals

@pytest.mark.parametrize("settings,message", [
    ({"hmac_algorithm": "md5"}, "hmac_algorithm: must be one of sha256, sha512, sha1"),
    ({"hmac_algorithm": "SHA-256"}, "hmac_algorithm: must be one of sha256, sha512, sha1"),
    ({"hmac_encoding": "base32"}, "hmac_encoding: must be one of hex, base64"),
    ({"hmac_string_to_sign": "${foo}"}, "hmac_string_to_sign: position 3: unknown placeholder; "
                                         "the placeholders are method, path, query, body, "
                                         "body_sha256, timestamp, nonce, secret"),
    ({"hmac_string_to_sign": "ab${token}"}, "hmac_string_to_sign: position 5:"),
    ({"hmac_string_to_sign": "${earliest}"}, "hmac_string_to_sign: position 3:"),
    ({"hmac_string_to_sign": "a\nb"}, "hmac_string_to_sign: must be one line; write \\n where "
                                      "the string to sign has a line break"),
    ({"hmac_string_to_sign": "a\rb"}, "hmac_string_to_sign: must be one line"),
    ({"hmac_string_to_sign": "x" * (core.MAX_VALUE_LENGTH + 1)},
     "hmac_string_to_sign: must be at most %d characters" % core.MAX_VALUE_LENGTH),
    ({"hmac_string_to_sign": "a\x00b"}, "hmac_string_to_sign: must not contain a NUL"),
    ({"hmac_string_to_sign": "\ud800"}, "hmac_string_to_sign: holds a character that cannot be stored"),
    ({"hmac_string_to_sign": "${method|iso8601}"}, "hmac_string_to_sign:"),
    ({"hmac_string_to_sign": "${method.x}"}, "hmac_string_to_sign: position 3: ${method} is a single "
                                             "value and has no fields"),
    ({"hmac_signature_expression": "${signature.x}"}, "hmac_signature_expression: position 3: "
                                                      "${signature} is a single value"),
    ({"hmac_signature_expression": "no signature"}, "hmac_signature_expression: must contain "
                                                    "${signature}"),
    ({"hmac_signature_expression": "${signature}${token}"}, "hmac_signature_expression: position"),
    ({"hmac_signature_expression": "${signature}\ud800"}, "hmac_signature_expression: holds a"),
    ({"hmac_signature_header": "bad header"}, "hmac_signature_header: must be a valid header name"),
    ({"hmac_timestamp_header": "a:b"}, "hmac_timestamp_header: must be a valid header name"),
    ({"hmac_nonce_header": "é"}, "hmac_nonce_header: must be a valid header name"),
    ({"hmac_signature_header": "x" * (core.MAX_NAME_LENGTH + 1)}, "hmac_signature_header: must be"),
    ({"hmac_signature_header": "Host"}, "hmac_signature_header: is set by the request itself"),
    ({"hmac_timestamp_header": "Content-Length"}, "hmac_timestamp_header: is set by the request"),
    ({"hmac_nonce_header": "Connection"}, "hmac_nonce_header: is set by the request"),
    ({"hmac_timestamp_header": "x-signature"}, "hmac_timestamp_header: must differ from"),
    ({"hmac_nonce_header": "X-TIMESTAMP"}, "hmac_nonce_header: must differ from"),
    ({"hmac_string_to_sign": "${nonce}"}, "hmac_nonce_header: is blank, and hmac_string_to_sign uses ${nonce}:"),
])
def test_a_setting_that_cannot_work_is_refused_naming_it(settings, message):
    with pytest.raises(core.SettingError) as caught:
        account(**settings)
    assert str(caught.value).startswith(message)
    assert "\ud800" not in str(caught.value)


@pytest.mark.parametrize("name", [
    "hmac_algorithm", "hmac_encoding", "hmac_key_encoding", "hmac_string_to_sign",
    "hmac_signature_header", "hmac_signature_expression", "hmac_timestamp_header",
    "hmac_nonce_header"])
@pytest.mark.parametrize("value", [5, ["a"], {"a": 1}, True])
def test_a_setting_of_the_wrong_type_is_refused_naming_it(name, value):
    with pytest.raises(core.SettingError) as caught:
        account(**{name: value})
    assert str(caught.value).startswith(name + ":")


@pytest.mark.parametrize("name", [
    "hmac_string_to_sign", "hmac_signature_expression", "hmac_signature_header",
    "hmac_timestamp_header", "hmac_nonce_header"])
@pytest.mark.parametrize("value", ["\u00a0", "\u2028", "\x85", "\x7f", "é", "\ud800", "a\x00"])
def test_hostile_text_never_gets_through_a_text_setting(name, value):
    try:
        auth = account(**{name: "${signature}" + value if name == "hmac_signature_expression"
                          else value})
    except core.SettingError as exc:
        assert str(exc).startswith(name + ":")
        return
    # What is accepted must be signable and must give a header a header can carry,
    # or be refused when a request is signed, naming the setting.
    try:
        prepared = signed(auth)
    except core.SettingError as exc:
        assert name in str(exc)
        return
    for _, text in prepared.headers:
        text.encode("ascii")


def test_the_allowed_nonce_header_forms():
    assert account(hmac_nonce_header="X-Nonce").nonce_header == "X-Nonce"
    auth = account(hmac_string_to_sign="${nonce}", hmac_signature_expression="${nonce}${signature}")
    assert auth.nonce_header == ""


def test_the_bounds_of_the_string_to_sign_are_accepted():
    assert account(hmac_string_to_sign="x")
    assert account(hmac_string_to_sign="x" * core.MAX_VALUE_LENGTH)


def test_algorithm_and_encoding_are_read_in_any_case():
    auth = account(hmac_algorithm=" SHA512 ", hmac_encoding="Base64")
    assert (auth.hmac_algorithm, auth.hmac_encoding) == ("sha512", "base64")


def test_a_string_to_sign_that_renders_badly_is_refused_when_saved():
    # Parses, but a time filter on the method cannot render: the run would fail the same.
    with pytest.raises(core.SettingError) as caught:
        account(hmac_string_to_sign="${method|iso8601}")
    assert str(caught.value).startswith("hmac_string_to_sign: position")


def test_a_signature_value_a_header_cannot_carry_is_refused_naming_the_setting():
    # At save, because the sample signature is built with the run's own code.
    with pytest.raises(core.SettingError) as caught:
        signed(account(hmac_signature_expression="é${signature}"))
    assert str(caught.value).startswith("hmac_signature_expression:")


@pytest.mark.parametrize("value", ["é${signature}", "a\x01${signature}", "${signature}\x7f"])
def test_a_signature_value_with_a_character_a_header_cannot_carry_says_so(value):
    with pytest.raises(core.SettingError) as caught:
        account(hmac_signature_expression=value)
    assert str(caught.value) == (
        "hmac_signature_expression: the value after replacement holds a line break, a control "
        "character or a non-ASCII character, which a header cannot carry")


def test_a_signature_value_too_long_after_replacement_says_so():
    # Within the setting's own limit as typed; the 64-character signature takes it over.
    value = "x" * (core.MAX_VALUE_LENGTH - len("${signature}")) + "${signature}"
    with pytest.raises(core.SettingError) as caught:
        account(hmac_signature_expression=value)
    assert str(caught.value) == ("hmac_signature_expression: the value after replacement is longer "
                                 "than %d characters; shorten it" % core.MAX_VALUE_LENGTH)


def test_a_collector_header_with_a_name_the_account_sets_is_refused():
    auth = account(hmac_nonce_header="X-Nonce")
    for name, shown in (("x-signature", "X-Signature"), ("X-TIMESTAMP", "X-Timestamp"),
                        ("x-nonce", "X-Nonce")):
        settings = core.parse_settings({"collect_url": "https://h.example.test/p",
                                        "collect_headers": '[{"name": "%s", "value": "v"}]' % name},
                                       authentication="hmac", has_account=True)
        with pytest.raises(core.SettingError) as caught:
            auth_core.check_against_collector(auth, settings)
        assert str(caught.value) == ("collect_headers: the %s header is set by authentication; "
                                     "remove it from the headers" % shown)


def test_a_collector_cannot_use_token_with_an_hmac_account():
    with pytest.raises(core.SettingError) as caught:
        core.parse_settings({"collect_url": "https://h.example.test/p?t=${token}"},
                            authentication="hmac", has_account=True)
    assert "uses ${token}" in str(caught.value)


def test_the_account_form_describes_every_hmac_setting():
    import restcollector_accountscore as accountscore
    schema = accountscore.account_schema()
    kind = [t for t in schema["types"] if t["id"] == "hmac"][0]
    assert kind["label"] == "HMAC signature"
    fields = {f["name"]: f for f in kind["settings"]}
    assert set(fields) == set(auth_core.ACCOUNT_SETTINGS["hmac"])
    assert fields["hmac_algorithm"]["kind"] == "choice"
    assert fields["hmac_algorithm"]["choices"] == [["sha256", "SHA-256"], ["sha512", "SHA-512"],
                                                   ["sha1", "SHA-1"]]
    assert fields["hmac_encoding"]["choices"][0][0] == "hex"
    assert fields["hmac_key_encoding"]["label"] == "Key encoding"
    assert fields["hmac_key_encoding"]["default"] == "text"
    assert fields["hmac_key_encoding"]["choices"] == [["text", "Text (UTF-8)"], ["base64", "Base64"],
                                                      ["hex", "Hex"]]
    # The form draws the settings in this order: the key's encoding follows the signature's.
    names = [f["name"] for f in kind["settings"]]
    assert names.index("hmac_key_encoding") == names.index("hmac_encoding") + 1
    assert fields["hmac_signature_header"]["default"] == "X-Signature"
    assert [s["name"] for s in kind["secrets"]] == ["hmac_key"]
    assert kind["secrets"][0]["required"] is True


def test_the_key_in_a_template_is_refused_when_the_account_is_saved():
    for name in ("hmac_string_to_sign", "hmac_signature_expression"):
        value = "${secret:hmac_key}" if name == "hmac_string_to_sign" else "${signature}${secret:hmac_key}"
        with pytest.raises(core.SettingError) as caught:
            account(**{name: value})
        # Named by the setting that holds it alone: the account form marks the field the
        # message starts with.
        assert str(caught.value) == "%s: %s" % (name, auth_core.HMAC_KEY_IN_TEMPLATE)
    # another secret of the account is fine
    assert account(hmac_string_to_sign="${secret:api_key}${method}")


@pytest.mark.parametrize("separator", ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"])
def test_every_kind_of_line_break_is_refused_in_the_middle_of_the_string_to_sign(separator):
    with pytest.raises(core.SettingError) as caught:
        account(hmac_string_to_sign="a" + separator + "b")
    assert str(caught.value).startswith("hmac_string_to_sign: must be one line")


def test_a_discover_header_named_like_any_header_the_account_sets_is_refused():
    import restcollector_discovercore as discovercore
    auth = account(hmac_nonce_header="X-Nonce")
    for name, shown in (("x-signature", "X-Signature"), ("X-TIMESTAMP", "X-Timestamp"),
                        ("x-nonce", "X-Nonce")):
        raw = {"collect_url": "https://h.example.test/p", "discover_type": "http_request",
               "discover_url": "https://h.example.test/list", "discover_data_field": "items",
               "discover_headers": '[{"name": "%s", "value": "v"}]' % name}
        settings = core.parse_settings({"collect_url": "https://h.example.test/p?x=${id}"},
                                       item_fields=True, authentication="hmac", has_account=True)
        with pytest.raises(core.SettingError) as caught:
            discovercore.parse_discover(raw, settings, auth)
        assert str(caught.value) == ("discover_headers: the %s header is set by authentication; "
                                     "remove it from the headers" % shown)


# ------------------------------------------------------------- the key's encoding

# RFC 4231 test case 1: the key is 20 bytes of 0x0b and the data "Hi There".
RFC_4231_1 = "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"
RFC_4231_1_KEYS = [("text", "\x0b" * 20), ("hex", "0b" * 20), ("hex", "0B" * 20),
                   ("base64", "CwsLCwsLCwsLCwsLCwsLCwsLCws=")]


@pytest.mark.parametrize("encoding,typed", RFC_4231_1_KEYS)
def test_one_key_in_every_encoding_gives_the_published_signature(encoding, typed):
    auth = account(hmac_key_encoding=encoding, hmac_string_to_sign="${body}")
    key = auth_core.decode_hmac_key(auth.hmac_key_encoding, typed)
    assert key == b"\x0b" * 20
    prepared = auth_core.sign_request(
        auth, request("https://h.example.test/p", "POST", b"Hi There"), key, NOW, NONCE, nothing)
    assert header(prepared, "X-Signature") == RFC_4231_1


@pytest.mark.parametrize("settings", [{}, {"hmac_key_encoding": ""}, {"hmac_key_encoding": None}])
def test_an_account_without_the_setting_takes_the_key_as_text(settings):
    assert account(**settings).hmac_key_encoding == "text"


@pytest.mark.parametrize("word,expected", [(" Base64 ", "base64"), ("HEX", "hex"), ("Text", "text")])
def test_the_key_encoding_is_read_in_any_case(word, expected):
    assert account(hmac_key_encoding=word).hmac_key_encoding == expected


@pytest.mark.parametrize("word", ["base64url", "utf-8", "b64", "\ud800"])
def test_an_unknown_key_encoding_is_refused(word):
    with pytest.raises(core.SettingError) as caught:
        account(hmac_key_encoding=word)
    assert str(caught.value).startswith("hmac_key_encoding: ")
    assert "\ud800" not in str(caught.value)


@pytest.mark.parametrize("encoding", ["text", "base64", "hex"])
def test_every_encoding_is_accepted_as_a_setting_without_reading_a_key(encoding):
    # The settings are checked by signing a sample, whose key is no base64 or hex.
    assert account(hmac_key_encoding=encoding).hmac_key_encoding == encoding


@pytest.mark.parametrize("encoding", ["base64", "hex"])
@pytest.mark.parametrize("around", [" ", "\n", "\t\r\n  ", "\u00a0"])
def test_whitespace_around_a_base64_or_hex_key_is_ignored(encoding, around):
    typed = {"base64": "a2V5", "hex": "6b6579"}[encoding]
    assert auth_core.decode_hmac_key(encoding, around + typed + around) == b"key"


@pytest.mark.parametrize("typed", [" key ", "key\n", " ", "a b", "0b0b", "a2V5", "cl\u00e9", "a\x00b"])
def test_a_text_key_is_taken_exactly_as_typed(typed):
    assert auth_core.decode_hmac_key("text", typed) == typed.encode("utf-8")


BAD_BASE64 = ("hmac_key: is not valid base64, which hmac_key_encoding says it is: copy the key again "
              "as the API issued it (letters, digits, + and /, with = padding; - and _ are not "
              "accepted), or choose another key encoding")
BAD_HEX = ("hmac_key: is not valid hex, which hmac_key_encoding says it is: use an even number of "
           "the characters 0-9 and a-f with nothing between them, or choose another key encoding")


# 3.9 and 3.13 disagree on some of these (b64decode(validate=True) takes "QUI==" and "=" on 3.9)
# and bytes.fromhex takes "0b 0b" on both, so the form is checked before the decoding.
@pytest.mark.parametrize("typed", [
    "QUI", "QUI==", "=", "====", "A", "QQ=", "QQ==QQ==", "QU\nJD", "QU JD", "-_-_", "\u00e9\u00e9\u00e9\u00e9",
    "\ud800", "QUJD\x00", "A" * 8191])
def test_text_that_is_not_base64_is_refused_without_showing_it(typed):
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key("base64", typed)
    assert str(caught.value) == BAD_BASE64
    assert caught.value.__context__ is None  # no decode error that could hold the key


@pytest.mark.parametrize("typed", [
    "0b0", "b", "0x0b", "0b 0b", "0b:0b", "zz", "0b0g", "\u0660\u0661", "\uff10\uff11", "\ud800\ud800",
    "0b\x00", "0" * 8191])
def test_text_that_is_not_hex_is_refused_without_showing_it(typed):
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key("hex", typed)
    assert str(caught.value) == BAD_HEX
    assert caught.value.__context__ is None


@pytest.mark.parametrize("encoding", ["base64", "hex"])
@pytest.mark.parametrize("typed", ["", " ", "\n\t", "\u00a0\u2028"])
def test_a_blank_key_is_refused(encoding, typed):
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key(encoding, typed)
    assert str(caught.value) == ("hmac_key: is blank; type the key in %s, as hmac_key_encoding says "
                                 "it is" % encoding)


def test_an_empty_text_key_is_refused():
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key("text", "")
    assert str(caught.value) == "hmac_key: is blank; type the key"


def test_a_text_key_with_a_surrogate_is_refused_without_showing_it():
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key("text", "secret\ud800tail")
    assert str(caught.value).startswith("hmac_key: holds a character that cannot be stored")
    assert "secret" not in str(caught.value) and caught.value.__suppress_context__


@pytest.mark.parametrize("encoding,typed,length", [
    ("base64", "A" * 8192, 6144), ("hex", "0" * 8192, 4096), ("base64", "QQ==", 1),
    ("base64", "QUI=", 2), ("hex", "00", 1), ("text", "k" * 8192, 8192)])
def test_the_sizes_a_key_may_have(encoding, typed, length):
    assert len(auth_core.decode_hmac_key(encoding, typed)) == length
