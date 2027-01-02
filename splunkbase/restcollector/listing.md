# restcollector - Splunkbase listing

Copy each section below into the matching field on the Splunkbase upload form.
See ../README.md for the field mapping and why this lives outside apps/.

## Two rules for editing this file

**ASCII only.** No characters above U+007F. Use "-" not an em dash, and
straight quotes. This text is pasted into a third-party web form, so it
survives at least one encoding round-trip outside our control.

**Mind the character limits.** The submission form caps SUMMARY at 3000
characters and SHORT DESCRIPTION at 380 - the summary is the longer of the two,
which is the opposite of what the names suggest. Each section below states its
limit.

**Markdown in the long fields only.** APP NAME is a short plain-text field;
markup there would appear literally. DETAILS, INSTALLATION and TROUBLESHOOTING
take Markdown. SUMMARY and SHORT DESCRIPTION are kept to plain prose, since it
is not confirmed whether those two render Markdown.

**Each field has a job.** Summary explains the purpose and the problem, and
becomes its own tab. Short description sits beside the title and on the app
card, so it has to stand alone. Details carries the settings, options and
examples. Some overlap between summary and details is expected, since a reader
may land on either tab first.

The "Form guidance" line under each heading is Splunkbase's own description of
that field, kept so the next person editing does not have to go and find it.
Everything below the dashed rule is the content to paste.

Keep angle brackets inside fenced code blocks, where they are literal. In
prose, wrap them in backticks so no renderer mistakes them for a tag.

The listing claims only what apps/restcollector/README.md says: the same
numbers and the same message text. Change both together.

Last reviewed against app version 1.24.7.


===============================================================================
APP NAME  (plain text)
===============================================================================

MaximumPigs REST API Collector Add-on

This exact string must also appear as [ui] label in default/app.conf and as
info.title in app.manifest. Splunkbase requires the listing name to correspond
to the label shown in the Splunk user interface.

It follows the required Splunkbase pattern:

    (Company | Brand | Author) [solution name] (App | Add-on | Connector)

so the author comes first, and the Add-on suffix is mandatory. "Add-on" is the
name the owner chose, as the app's pages configure a data input the way an
add-on's do. No "for [technology]" suffix, since that form is only for
interoperating with a third-party product.

This is the display name, not the app ID. The ID and directory stay
"restcollector".


===============================================================================
SUMMARY  (plain text, max 3000 characters)
===============================================================================

Form guidance: "Explain the purpose of the app and clearly indicate the problem
or situation the app addresses. Splunkbase displays this content as the Summary
tab in your app listing."

-------------------------------------------------------------------------------

This app collects data from an HTTPS REST API on a schedule and indexes it, one
event per record. It is for administrators who need the data of an API that has
no add-on of its own, and it is set up on the app's own pages, without editing
a configuration file.

What the app does with your network: it sends requests to third-party HTTPS
endpoints that an administrator configures, with the credentials the
administrator stores, and indexes what they return. It sends requests to
nothing else, and it sends no telemetry. Certificates are always verified, and
plain HTTP is not possible. The Privacy section of the README says the same.

A collector is one input. You give it a URL, how often to run and an index, and
the app does the rest: it asks for the data, follows the API's pages, and writes
each record as an event. Around that it offers:

- accounts that hold credentials once, so a secret is never typed into a
  collector or a configuration file: basic, API token, sign-in, OAuth with
  refresh, Google service account and HMAC request signing;
- five kinds of pagination, from next links to offsets and page numbers;
- discovery, which asks the API for a list first and collects once for each
  item in it;
- retries with backoff that honour the server's Retry-After, bounded so a run
  can never pile up on the next;
- saved state between runs, to carry a cursor or the newest time seen;
- a test run that shows what would be sent and received, with secrets masked,
  and indexes nothing; tick Hide every value to hide the values as well, apart
  from the address you typed and a few standard headers.

Secrets live in Splunk's own credential store. They are never written to a
configuration file, an event or the app's log. The app's log never holds a URL
or a value.

The app runs on a search head or a heavy forwarder, on Splunk Enterprise and
Splunk Cloud Platform. It does not run an external command, use user-supplied
code, or turn certificate checks off. The README's "Not supported" section
gives the reason for each and the nearest alternative.


===============================================================================
SHORT DESCRIPTION  (plain text, max 380 characters)
===============================================================================

Form guidance: "Provide a short overview of your app to display near the title
of the app listing and on the app card. If left empty, Splunkbase displays your
Summary instead." Must stand alone beside the title.

-------------------------------------------------------------------------------

Collects data from an HTTPS REST API on a schedule and indexes it, one event per record, with pagination, authentication, discovery, retries and saved state, set up on the app's own pages. It sends requests to third-party HTTPS endpoints that an administrator configures, and to nothing else.


===============================================================================
DETAILS  (Markdown)
===============================================================================

**MaximumPigs REST API Collector Add-on** collects data from an HTTPS REST API
on a schedule and indexes it, one event per record. It adds the `restcollector`
modular input and two pages, **Inputs** and **Configuration**. The pages follow the
light or dark theme chosen in your Splunk account preferences; with Default
System Theme, the choice an account that never picked a theme has, they follow
the light or dark setting of your operating system or browser.

### Where data goes

The app sends requests to **third-party HTTPS endpoints that an administrator
configures**, with the credentials the administrator stores, and indexes what
they return. These are the only places it calls (besides the Splunk instance
it runs on): each collector's `collect_url` and `discover_url`, an account's
`login_url` or `refresh_url`, the token host of a Google service account (one
of Google's own), the next pages those requests name on the same host and port,
and the `https://` redirects they answer with. There is no telemetry and no
call home. Certificates and host names are always verified; there is no setting
that turns that off, and no plain HTTP. Credentials stay in `storage/passwords`.

### Your first collector

1. If the API needs credentials, open **Configuration**, the **Accounts** tab,
   and add an account.
2. Open **Inputs** and click **Add collector**.
3. Type a **Name**, an **Interval in seconds**, the **URL** (it must start with
   `https://`) and, if the records are inside the response, the **Records
   field**, for example `data.items`.
4. Under **Results**, type the **Index**.
5. Click **Save**. Splunk runs the collector at once and then at every interval.

The collector's row shows the last run, such as `3 records`, or
`Failed:` and the reason. A run that stopped paging early adds a warning, such as
`Incomplete: stopped at page_limit`. Search the events:

```spl
index=<your index> source="restcollector://<name>"
```

and the log, if a run failed:

```spl
index=_internal source=*restcollector.log "collector <name>:"
```

### What it offers

| Feature | What it does |
| --- | --- |
| Authentication | An account holds the credentials once and a collector chooses it by name: `basic`, `token` (an API token in a header or the body), `login` (sign in and use the token), `oauth` (client credentials sent as form fields or as HTTP Basic, with refresh and refresh-token rotation), `google_service_account` and `hmac` (request signing, with a key given as text, base64 or hex). For a service account, the pages show the email address and key ID of the stored key. |
| Pagination | `response_body`, `response_header`, `rfc5988`, `offset_limit` and `page_size`, with a stop rule for each and a guard against a next link that repeats. |
| Discover | Collects once per item of a list the app finds first: a fixed list, a JSON value, or the response of a request. |
| Templates and conditions | `${earliest}`, `${latest}`, `${secret:<name>}`, `${state.<key>}` and filters such as `urlencode` and `iso8601`, in a small language the app parses itself. Nothing is passed to `eval` or any interpreter. |
| Retries | Backoff or a fixed wait for the status codes you choose (`429,503` by default), Retry-After honoured up to 20 seconds, and a run never longer than 90% of its interval. |
| Saved state | Values from the records kept between runs, to resume where the last run ended. |
| Test run | A Test button on the collector form shows the requests and answers of the settings on it, saved or not, with secrets masked, and indexes nothing. Tick Hide every value to show names, status codes, counts and times with values hidden; a record or request body that is not JSON or a form is hidden whole. Names, five standard headers, the host and the path parts typed in a URL setting are still shown. |

### Limits

| Limit | Value |
| --- | --- |
| Response size | 16 MiB |
| Pages in one run | 50 by default, at most 1000 (`page_limit`) |
| Items one discover step returns | 1000 |
| A run, retries included | 90% of `interval`, at most 3600 seconds |
| A `Retry-After` wait | 20 seconds |
| Redirects followed | 5 |
| Wait for the server | 30 seconds by default, 1 to 300 (`request_timeout`) |
| A test run | 3 items, 2 pages, 20 records, 25 seconds |
| Saved state | 24 keys, 2,048 characters a value, 64 KB a record |

### Not supported

Each of these is left out on purpose; the README gives the reason and the
nearest alternative for each.

- Running an external command on results.
- Turning certificate checks off.
- Plain HTTP.
- User-supplied code.
- Output throttling.
- Custom event-breaking rules (set the `sourcetype` and use its `props.conf`).

### What a role needs

`admin`, `sc_admin` or a role with `admin_all_objects` adds, changes, clones,
deletes and tests collectors, and manages accounts, their secrets and saved
state. Any role can see the list of collectors. Collecting
itself needs no role.

### Compatibility

- Splunk Enterprise 9.3 or later, including 10.x, and Splunk Cloud Platform.
- Runs on Python 3.9 and Python 3.13.
- Search heads and heavy forwarders. Not a search head cluster: every member
  would run the input and index each record once per member.
- Tested on Splunk Enterprise 10.6.1 only.


===============================================================================
INSTALLATION  (Markdown)
===============================================================================

Install the app on a search head or a heavy forwarder, using whichever method
you normally use. Do not install it on a search head cluster: every member
would run each collector and index each record once per member.

**Restart Splunk once after the first install.** The app registers its
endpoints and a KV store collection with splunkd, and that takes a restart.
Until then the Inputs and Configuration pages show an error with a Retry
button.

Then follow "Your first collector" in the Details tab. State tracking needs the
KV store to be running where the input runs.

### Upgrading

Install the new version over the old one, using the same method as the first
install.


===============================================================================
TROUBLESHOOTING  (Markdown)
===============================================================================

Every collector's lines are in the app's log:

```spl
index=_internal source=*restcollector.log "collector <name>:"
```

**429 Too Many Requests**

The API is limiting how often it is called. A 429 is retried by default, and a
`Retry-After` is waited for up to 20 seconds. A longer wait ends the run with
`the server asked to wait 120 s, more than the 20 s a run waits`, and the next
run covers the same window again, so nothing is lost. Raise `interval`, lower
`page_limit` or `record_limit`, or change the `retry_*` settings.

**"the TLS connection failed or the server's certificate was not trusted"**

The server's certificate chain or host name did not verify. It is never
retried and there is no setting to turn the check off. Fix the server: it must
send its intermediate certificates and carry the host name used in the URL.

**A value with `&` or a space changes the request**

In `collect_url` a placeholder's value goes in as it is. Put `|urlencode` on
that value only, for example `/logs/${id|urlencode}/entries`, never on the whole
URL. Values in `collect_params` are encoded by the app, so `|urlencode` there
encodes twice.

**"Not run yet" for every collector**

The input runs on one node and the Inputs page reads the last-run record from
the node that serves it. When they differ the page cannot see it: search the
log instead.

**The pages show an error and a Retry button**

The first install needs one splunkd restart.
