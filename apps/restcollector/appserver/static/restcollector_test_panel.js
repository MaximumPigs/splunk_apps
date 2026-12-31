/*
 * REST API Collector - the Test run section of the collector form.
 *
 * Runs the settings as they are on the form (saved or not) through /services/restcollector/testrun,
 * which sends the collector's real requests under small caps and indexes nothing, and shows what was
 * sent and received and the records that would be indexed. Earliest and Latest are optional; the page
 * turns what is typed (a Splunk relative time, an ISO 8601 time or epoch seconds) into the epoch
 * seconds the endpoint takes. "Hide every value" asks for an answer that keeps names and leaves out
 * values; the endpoint does the hiding, and the page draws nothing from an answer that does not say it did.
 *
 * The page only decides what to draw. The endpoint checks again who may test, and which settings and
 * times are valid, and it redacts every secret before an answer leaves splunkd; this file adds no
 * un-redaction and inserts every string it receives with text(), val() or attr(), never as HTML.
 * Hiding the section from someone who may not change collectors is the form's doing (it is not opened
 * for them) and only a display matter: the endpoint answers 403 to them.
 *
 * No secret is on the page: a collector names its account, and the server reads the account's
 * secrets itself.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped. The pure functions (parseTime,
 * testRange, howToFix, cutShort, otherNotes) touch no browser API except Date, so a test can run them
 * in Node.
 */
define('restcollector_test_panel', ['jquery', 'restcollector_common'], function ($, common) {
    'use strict';

    var el = common.el;
    var MAX_EPOCH = 4102444800;      // 2100-01-01, what the endpoint accepts
    var MAX_TIME_TEXT = 64;
    var MAX_RECORDS_SHOWN = 20;
    var NOTHING_INDEXED = 'Test run: nothing was indexed.';
    var HIDE_LABEL = 'Hide every value';
    var HIDE_HELP = 'Shows names, status codes, counts and times, and ******** for values, so a secret the usual rules ' +
        'do not recognise is not shown. A record or request body that is not JSON or a form is one ********. Still ' +
        'shown: field, parameter and header names (a secret an API uses as a name would show), each address\'s host ' +
        'and the parts of its path typed in a URL setting, and the Accept, Content-Length, Content-Type, Host and ' +
        'User-Agent headers.';
    var VALUES_HIDDEN = 'Values are hidden in this result: ******** stands in for a value, and is not what was sent ' +
        'or received.';
    var CUT_TITLE = 'The test was cut short:';
    var STALE = 'The settings have changed since this test. Test again to see their effect.';
    var UNREADABLE = 'The test endpoint answered something this page cannot read. Reload the page; if this keeps ' +
        'happening, reinstall the REST API Collector app.';
    var HELP = 'Runs the settings shown here, saved or not, and indexes nothing. At most 3 discovered items, 2 pages ' +
        'each, 20 sample records and 25 seconds. Blank Earliest and Latest test the range the next run would cover.';
    var TIME_HELP = 'A relative time such as -1h or -7d@d, an ISO 8601 time such as 2026-12-01T09:00 (local time ' +
        'unless it ends in Z or an offset), or epoch seconds. Blank is the range the next run would cover.';
    var TIME_FORMS = 'Use a relative time such as -1h or -7d@d, an ISO 8601 time such as 2026-12-01T09:00, or epoch ' +
        'seconds.';
    var TIME_RANGE = 'That time is outside the years 1970 to 2100.';
    var TIME_ORDER = 'Earliest must be before Latest.';
    var TIME_FUTURE = 'Earliest must be in the past when Latest is blank. Set Latest, or an earlier Earliest.';
    var TIME_ZERO = 'Latest must be after 1970-01-01 when Earliest is blank. Set Earliest, or a later Latest.';
    var TIMED_OUT = 'Splunk did not answer in time. The test itself stops at 25 seconds: try again, or test a ' +
        'shorter range with Earliest and Latest.';
    var TEST_TIMEOUT_MS = 45000;      // the test's own 25 seconds, and Splunk Web's margin
    var TRUNCATED = '(truncated at 1,024 characters)';
    var MORE_HEADERS = '(more headers not shown)';
    // The server's sentence when the 25-second limit ended a run (testruncore.LIMIT_NOTE); a unit test holds
    // this copy to the server's.
    var LIMIT_PATTERN = /^The test stopped at its [0-9]+-second limit\.$/;
    // A request's error when the connection closed before the whole answer (core.describe_error); a unit
    // test holds this copy to the server's too.
    var CLOSED_EARLY = 'the connection was closed before the response was complete';
    var STAGE_LABELS = { authentication: 'Authentication', discover: 'Discover', collect: 'Collect' };

    // ---------------------------------------------------------------- times (pure)

    var UNITS = {
        s: 's', sec: 's', secs: 's', second: 's', seconds: 's',
        m: 'm', min: 'm', mins: 'm', minute: 'm', minutes: 'm',
        h: 'h', hr: 'h', hrs: 'h', hour: 'h', hours: 'h',
        d: 'd', day: 'd', days: 'd',
        w: 'w', week: 'w', weeks: 'w',
        mon: 'mon', month: 'mon', months: 'mon',
        y: 'y', yr: 'y', yrs: 'y', year: 'y', years: 'y'
    };
    // One anchored pattern with no nested quantifier that can overlap: each term starts with its own sign.
    var RELATIVE = /^(now)?((?:[+-][0-9]{1,9}[a-z]+)*)(?:@([a-z]+)([0-7])?)?$/;
    var TERM = /([+-])([0-9]{1,9})([a-z]+)/g;
    var ISO = /^([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]{1,9})?)?(Z|[+-][0-9]{2}:[0-9]{2})?)?$/;

    function hasOwn(map, key) { return Object.prototype.hasOwnProperty.call(map, key); }

    function unitOf(word) { return hasOwn(UNITS, word) ? UNITS[word] : null; }

    function daysIn(year, month) { return new Date(Date.UTC(year, month, 0)).getUTCDate(); }

    // The date after `n` of `unit` from `date` (local time for days and longer, so a day is a calendar day).
    function shift(date, unit, n) {
        if (unit === 's') { date.setTime(date.getTime() + n * 1000); }
        else if (unit === 'm') { date.setTime(date.getTime() + n * 60000); }
        else if (unit === 'h') { date.setTime(date.getTime() + n * 3600000); }
        else if (unit === 'd') { date.setDate(date.getDate() + n); }
        else if (unit === 'w') { date.setDate(date.getDate() + 7 * n); }
        else if (unit === 'mon') { date.setMonth(date.getMonth() + n); }
        else { date.setFullYear(date.getFullYear() + n); }
    }

    // The start of the unit in local time. Weeks start on Sunday (Splunk's @w and @w0); @w1 is Monday, @w7 Sunday.
    function snap(date, unit, day) {
        if (unit === 'm') { date.setSeconds(0, 0); return true; }
        if (unit === 'h') { date.setMinutes(0, 0, 0); return true; }
        if (unit === 's') { date.setMilliseconds(0); return true; }
        if (unit === 'w') {
            date.setHours(0, 0, 0, 0);
            date.setDate(date.getDate() - ((date.getDay() - ((day || 0) % 7) + 7) % 7));
            return true;
        }
        if (day !== undefined) { return false; }
        date.setHours(0, 0, 0, 0);
        if (unit === 'mon') { date.setDate(1); }
        else if (unit === 'y') { date.setMonth(0, 1); }
        return unit === 'd' || unit === 'mon' || unit === 'y';
    }

    function inRange(ms) {
        var seconds = Math.floor(ms / 1000);
        if (isNaN(seconds) || seconds < 0 || seconds > MAX_EPOCH) { return { problem: TIME_RANGE }; }
        return { epoch: seconds };
    }

    function parseRelative(match, nowMs) {
        var date = new Date(nowMs);
        var terms = match[2];
        var found;
        TERM.lastIndex = 0;
        while ((found = TERM.exec(terms)) !== null) {
            var unit = unitOf(found[3]);
            if (!unit) { return { problem: TIME_FORMS }; }
            shift(date, unit, (found[1] === '-' ? -1 : 1) * parseInt(found[2], 10));
            if (isNaN(date.getTime())) { return { problem: TIME_RANGE }; }
        }
        if (match[3] !== undefined) {
            var snapUnit = unitOf(match[3]);
            if (!snapUnit || !snap(date, snapUnit, match[4] === undefined ? undefined : parseInt(match[4], 10))) {
                return { problem: TIME_FORMS };
            }
        }
        return inRange(date.getTime());
    }

    function parseIso(match) {
        var year = parseInt(match[1], 10);
        var month = parseInt(match[2], 10);
        var day = parseInt(match[3], 10);
        var hour = match[4] === undefined ? 0 : parseInt(match[4], 10);
        var minute = match[5] === undefined ? 0 : parseInt(match[5], 10);
        var second = match[6] === undefined ? 0 : parseInt(match[6], 10);
        if (month < 1 || month > 12 || day < 1 || day > daysIn(year, month) || hour > 23 || minute > 59 ||
                second > 59) {
            return { problem: TIME_FORMS };
        }
        if (year < 1970 || year > 2100) { return { problem: TIME_RANGE }; }
        var zone = match[7];
        if (zone === undefined) { return inRange(new Date(year, month - 1, day, hour, minute, second).getTime()); }
        var shiftMs = 0;
        if (zone !== 'Z') {
            var zh = parseInt(zone.slice(1, 3), 10);
            var zm = parseInt(zone.slice(4, 6), 10);
            if (zh > 23 || zm > 59) { return { problem: TIME_FORMS }; }
            shiftMs = (zone.charAt(0) === '-' ? -1 : 1) * (zh * 60 + zm) * 60000;
        }
        return inRange(Date.UTC(year, month - 1, day, hour, minute, second) - shiftMs);
    }

    // What a person typed in Earliest or Latest: {blank: true}, {epoch: n} (whole seconds, 0 to 2100) or
    // {problem: 'what to do'}. `nowMs` is the time "now" means. Bounded: the text is cut before it is read.
    function parseTime(text, nowMs) {
        if (typeof text !== 'string') { return { problem: TIME_FORMS }; }
        var value = text.replace(/^\s+|\s+$/g, '');
        if (!value) { return { blank: true }; }
        if (value.length > MAX_TIME_TEXT) { return { problem: TIME_FORMS }; }
        if (/^[0-9]{1,10}$/.test(value)) { return inRange(parseInt(value, 10) * 1000); }
        var iso = ISO.exec(value);
        if (iso) { return parseIso(iso); }
        var relative = RELATIVE.exec(value.toLowerCase());
        if (relative && (relative[1] || relative[2] || relative[3] !== undefined)) { return parseRelative(relative, nowMs); }
        return { problem: TIME_FORMS };
    }

    // The range to send: {earliest?, latest?} (only what was given), or {problems: {earliest?, latest?}}.
    function testRange(earliestText, latestText, nowMs) {
        var first = parseTime(earliestText, nowMs);
        var last = parseTime(latestText, nowMs);
        var problems = {};
        if (first.problem) { problems.earliest = first.problem; }
        if (last.problem) { problems.latest = last.problem; }
        if (!problems.earliest && !problems.latest && first.epoch !== undefined && last.epoch !== undefined &&
                first.epoch >= last.epoch) {
            problems.earliest = TIME_ORDER;
        }
        // What the endpoint refuses for a range with one end (testruncore.test_range), said at the field.
        if (!problems.earliest && !problems.latest) {
            if (first.epoch !== undefined && last.blank && first.epoch >= Math.floor(nowMs / 1000)) {
                problems.earliest = TIME_FUTURE;
            } else if (last.epoch === 0 && first.blank) {
                problems.latest = TIME_ZERO;
            }
        }
        if (problems.earliest || problems.latest) { return { problems: problems }; }
        var range = {};
        if (first.epoch !== undefined) { range.earliest = first.epoch; }
        if (last.epoch !== undefined) { range.latest = last.epoch; }
        return range;
    }

    // ---------------------------------------------------------------- what the answer says (pure)

    function isObject(value) { return value !== null && typeof value === 'object' && !$.isArray(value); }

    function isAnswer(answer) { return isObject(answer) && $.isArray(answer.exchanges); }

    function strings(list) {
        var found = [];
        $.each($.isArray(list) ? list : [], function (i, text) { if (typeof text === 'string') { found.push(text); } });
        return found;
    }

    // The lines that say a cap or the time limit ended the run early.
    function cutShort(answer) { return isObject(answer) ? strings(answer.cut_short) : []; }

    // The other notes: every note that is not a cut (the cut lines are also in `notes`, and shown apart).
    function otherNotes(answer) {
        var cuts = cutShort(answer);
        return $.grep(isObject(answer) ? strings(answer.notes) : [], function (text) { return $.inArray(text, cuts) < 0; });
    }

    function sectionLabel(schema, id) {
        var label = null;
        $.each(schema.sections || [], function (i, section) { if (section.id === id) { label = section.label; } });
        return label;
    }

    // The label of the form section a setting is in, or null for a name the schema does not know.
    function sectionOf(schema, setting) {
        var found = null;
        $.each(schema.settings || [], function (i, item) { if (item.name === setting) { found = sectionLabel(schema, item.section); } });
        return found;
    }

    function failing(exchange) {
        if (exchange.error) { return true; }
        return !!exchange.response && typeof exchange.response.status === 'number' && exchange.response.status >= 400;
    }

    function lastFailing(answer) {
        var found = null;
        $.each(answer.exchanges || [], function (i, exchange) { if (isObject(exchange) && failing(exchange)) { found = exchange; } });
        return found;
    }

    function timedOut(answer) {
        var hit = LIMIT_PATTERN.test(typeof answer.message === 'string' ? answer.message : '');
        $.each(cutShort(answer), function (i, text) { if (LIMIT_PATTERN.test(text)) { hit = true; } });
        return hit;
    }

    // The section a request belongs to: its setting's, Pagination from the second page on.
    function exchangeSection(schema, exchange) {
        if (exchange.stage === 'collect' && typeof exchange.page === 'number' && exchange.page > 1) {
            return sectionLabel(schema, 'pagination') || 'Pagination';
        }
        return sectionOf(schema, exchange.setting) || (exchange.stage === 'discover' ? 'Discover' : 'Collect');
    }

    // One sentence on what to do about a failed test, a pure function of the answer and the form's schema.
    // `answer` needs `message` and `exchanges`; `account` is the collector's account name, or ''.
    function howToFix(answer, schema, account) {
        var message = typeof answer.message === 'string' ? answer.message : '';
        var named = /^([A-Za-z_][A-Za-z0-9_]*):/.exec(message);
        if (named && sectionOf(schema, named[1])) {
            return 'Correct ' + named[1] + ' in the ' + sectionOf(schema, named[1]) + ' section, then test again.';
        }
        if (timedOut(answer)) {
            return 'The API did not finish within the test\'s 25 seconds. Test a shorter range with Earliest and ' +
                'Latest, or check that the API answers quickly.';
        }
        var exchange = lastFailing(answer);
        // Before the rest: the server was reached and no credential was judged, so neither is what to check.
        if (exchange && exchange.error === CLOSED_EARLY) {
            return 'The connection closed before the whole answer arrived. Test again; if it keeps happening, ' +
                'check the API, and any proxy or load balancer between it and Splunk.';
        }
        if (exchange && exchange.stage === 'authentication') {
            return 'Check the account ' + (account ? '"' + account + '" ' : '') + 'on the Configuration page: its ' +
                'credentials and sign-in URL.';
        }
        if (exchange) {
            var section = exchangeSection(schema, exchange);
            var status = exchange.response ? exchange.response.status : null;
            if (status === null) {
                return 'Check the URL\'s host in the ' + section + ' section, and that this Splunk server can reach it.';
            }
            if (status === 401 || status === 403) {
                return 'The API refused the credentials: check the account and the headers in the ' + section + ' section.';
            }
            if (status === 404) { return 'Check the URL in the ' + section + ' section.'; }
            if (status === 429 || status >= 500) {
                return 'The API is busy or failing: test again later, or set retries in the ' +
                    (sectionOf(schema, 'retry_type') || 'Retries') + ' section.';
            }
            return 'Check the request in the ' + section + ' section: the API did not accept it.';
        }
        var all = answer.exchanges || [];
        if (all.length && isObject(all[all.length - 1])) {
            return 'Check how the response is read in the ' + exchangeSection(schema, all[all.length - 1]) +
                ' section (for example data_field).';
        }
        return 'Check the settings the message names, then test again.';
    }

    // The words the sentence on the failure line starts with.
    function outcomeLine(answer) {
        var message = typeof answer.message === 'string' ? answer.message : '';
        if (answer.ok) { return message || 'Test finished.'; }
        return message ? 'The test failed: ' + message : 'The test failed.';
    }

    function exchangeLabel(exchange) {
        var parts = [STAGE_LABELS[exchange.stage] || 'Request'];
        if (typeof exchange.item === 'string' && exchange.item) { parts.push(exchange.item); }
        if (typeof exchange.page === 'number' && exchange.page > 0) { parts.push('page ' + exchange.page); }
        return parts.join(', ');
    }

    function exchangeLine(exchange) {
        var request = isObject(exchange.request) ? exchange.request : {};
        var line = String(request.method || '') + ' ' + String(request.url || '');
        var response = exchange.response;
        if (isObject(response)) {
            line += ' - ' + response.status + (typeof response.elapsed_ms === 'number' ? ' in ' + response.elapsed_ms + ' ms' : '');
        } else {
            line += ' - no answer';
        }
        return line;
    }

    // ---------------------------------------------------------------- the section

    function field($host, id, labelText, placeholder) {
        var $field = el('div', 'rc-test-field').attr('data-test-field', id);
        var $input = el('input', 'rc-input rc-test-input').attr('type', 'text').attr('autocomplete', 'off').attr('spellcheck', 'false')
            .attr('placeholder', placeholder).attr('id', 'rc-test-' + id).attr('aria-invalid', 'false')
            .attr('maxlength', String(MAX_TIME_TEXT)).attr('aria-describedby', 'rc-test-' + id + '-help rc-test-' + id + '-hint rc-test-' + id + '-error');
        var $help = el('div', 'rc-test-help', TIME_HELP).attr('id', 'rc-test-' + id + '-help');
        var $hint = el('div', 'rc-test-hint').attr('id', 'rc-test-' + id + '-hint');
        var $error = el('div', 'rc-test-field-error').attr('id', 'rc-test-' + id + '-error');
        $field.append(el('label', 'rc-test-label', labelText).attr('for', 'rc-test-' + id), $input, $help, $hint, $error);
        $host.append($field);
        return { $input: $input, $hint: $hint, $error: $error };
    }

    // options: $host, $form (the form's element, to see where focus goes), schema, live, request() -> {body, account}
    // | {refused: 'sentence', pointsAt: 'settings' | 'json'} (account is the collector's account name; pointsAt is what
    // the sentence sends the person to), fieldFor(setting, text) marks the form's field a 400 names, reveal(setting)
    // opens the form's section that holds it. Returns {markChanged, refusalMended, destroy, isRunning}.
    function attach(options) {
        var schema = options.schema;
        var live = options.live;
        var closed = false;
        var running = false;
        var shown = false;          // a result is on the page
        var changedWhileRunning = false;
        var askedHidden = false;    // the test under way was asked to hide every value
        var movedAway = false;      // focus left the Test section while the test ran
        var lastAccount = '';
        var pointsAt = '';          // what the shown refusal points at: 'times', 'settings', 'json' or ''
        var announced = false;      // the page's status line or alert holds what this section said
        var $section = el('fieldset', 'rc-section rc-test-section');
        $section.append(el('legend', 'rc-legend', 'Test run'), el('p', 'rc-section-help', HELP));
        var inputs = {
            earliest: field($section, 'earliest', 'Earliest (optional)', '-1h'),
            latest: field($section, 'latest', 'Latest (optional)', 'now')
        };
        var $hide = el('input', 'rc-checkbox').attr('type', 'checkbox').attr('id', 'rc-test-hide')
            .attr('aria-describedby', 'rc-test-hide-help');
        $section.append(el('div', 'rc-test-field').attr('data-test-field', 'hide').append(
            el('label', 'rc-test-check', null).attr('for', 'rc-test-hide').append($hide, el('span', null, HIDE_LABEL)),
            el('div', 'rc-test-help', HIDE_HELP).attr('id', 'rc-test-hide-help')));
        $hide.on('change', markChanged);
        var $actions = el('div', 'rc-test-actions');
        var $error = el('div', 'rc-test-error').attr('role', 'alert');
        var $button = common.button('rc-test', 'Test', null, 'test');
        // The page's status line (read out as the test starts) is at the top of the page, out of sight from here.
        var $progress = el('span', 'rc-test-progress').attr('aria-hidden', 'true');
        $actions.append($error, $button, $progress);
        var $results = el('div', 'rc-test-results').attr('hidden', 'hidden');
        $section.append($actions, $results);
        options.$host.append($section);
        // A person who carries on editing is not pulled back to the result when it lands.
        options.$form.on('focusin', function (event) {
            if (running && !$section[0].contains(event.target)) { movedAway = true; }
        });

        function nowMs() { return new Date().getTime(); }

        function showHint(which) {
            var parsed = parseTime(inputs[which].$input.val(), nowMs());
            var text = '';
            if (parsed.problem) { text = parsed.problem; }
            else if (parsed.epoch !== undefined) { text = '= ' + common.absoluteTime(parsed.epoch); }
            inputs[which].$hint.text(text);
            inputs[which].$error.text('');
            inputs[which].$input.attr('aria-invalid', 'false');
            if (!inputs.earliest.$error.text() && !inputs.latest.$error.text()) { dropRefusal('times'); }
        }

        $.each(['earliest', 'latest'], function (i, which) {
            inputs[which].$input.on('input', function () { showHint(which); });
        });

        // A refusal that points at marked fields or a list goes with them; any other message stays.
        function dropRefusal(kind) {
            if (pointsAt === kind) { setError(''); }
        }

        function setError(text, fix) {
            pointsAt = '';
            $error.empty();
            if (text) {
                $error.append(el('p', 'rc-test-error-text', text));
                if (fix) { $error.append(el('p', 'rc-test-fix', 'How to fix: ' + fix)); }
            }
        }

        function list(items, className) {
            var $list = el('ul', className);
            $.each(items, function (i, text) { $list.append(el('li', null, text)); });
            return $list;
        }

        function mark(text) { return el('span', 'rc-truncated', ' ' + text); }

        function headerList(headers, cut) {
            var $list = el('ul', 'rc-test-headers');
            var count = 0;
            $.each($.isArray(headers) ? headers : [], function (i, header) {
                if (isObject(header)) {
                    $list.append(el('li', null, String(header.name) + ': ' + String(header.value)));
                    count += 1;
                }
            });
            if (!count) { $list.append(el('li', 'rc-test-none', 'No headers')); }
            if (cut) { $list.append(el('li', 'rc-truncated', MORE_HEADERS)); }
            return $list;
        }

        function exchangeNode(exchange, number, open) {
            var request = isObject(exchange.request) ? exchange.request : {};
            var response = isObject(exchange.response) ? exchange.response : null;
            var cuts = strings(request.truncated);
            var $details = el('details', 'rc-exchange').attr('data-exchange', String(number));
            if (open) { $details.attr('open', 'open'); }
            var $summary = el('summary', 'rc-exchange-summary');
            $summary.append(el('span', 'rc-exchange-label', exchangeLabel(exchange) + ': '));
            var retried = typeof exchange.retry === 'number' && exchange.retry > 0;
            if (retried) { $summary.append(el('span', 'rc-retry-mark', 'Retry #' + exchange.retry)); }
            // A leading space after the mark: the summary reads "Collect: Retry #1 GET ..." as text too.
            $summary.append(el('span', 'rc-exchange-line', (retried ? ' ' : '') + exchangeLine(exchange)));
            var $body = el('div', 'rc-exchange-body');
            $body.append(el('h5', 'rc-test-subtitle', 'Request'));
            var $url = el('p', 'rc-exchange-url', String(request.method || '') + ' ' + String(request.url || ''));
            if ($.inArray('url', cuts) >= 0) { $url.append(mark(TRUNCATED)); }
            $body.append($url, headerList(request.headers, $.inArray('headers', cuts) >= 0));
            if (typeof request.body === 'string') {
                var $text = el('pre', 'rc-test-text', request.body);
                $body.append($text);
                if ($.inArray('body', cuts) >= 0) { $body.append(el('p', 'rc-truncated', TRUNCATED)); }
            } else {
                $body.append(el('p', 'rc-test-none', 'No body'));
            }
            $body.append(el('h5', 'rc-test-subtitle', 'Response'));
            if (response) {
                $body.append(el('p', 'rc-exchange-status', 'Status ' + response.status +
                    (typeof response.elapsed_ms === 'number' ? ', ' + response.elapsed_ms + ' ms' : '')));
                $body.append(headerList(response.headers, $.inArray('headers', strings(response.truncated)) >= 0));
            } else {
                $body.append(el('p', 'rc-test-none', 'No answer'));
            }
            if (typeof exchange.error === 'string' && exchange.error) {
                $body.append(el('p', 'rc-exchange-error', exchange.error));
            }
            $details.append($summary, $body);
            return $details;
        }

        function draw(answer, stale) {
            var account = lastAccount;
            var $title = el('h4', 'rc-test-title', 'Test results').attr('tabindex', '-1');
            $results.empty().append($title);
            $results.append(el('p', 'rc-test-banner', NOTHING_INDEXED));
            // Said from the answer, not from the box, which can have been changed since.
            if (answer.values_hidden === true) { $results.append(el('p', 'rc-test-hidden', VALUES_HIDDEN)); }
            var cuts = cutShort(answer);
            if (cuts.length) {
                $results.append(el('div', 'rc-test-cut').attr('role', 'note').append(el('p', 'rc-test-cut-title', CUT_TITLE),
                    list(cuts, 'rc-test-cuts')));
            }
            var $stale = el('p', 'rc-test-stale', stale ? STALE : '').attr('role', 'status');
            $results.append($stale);
            var $outcome = el('div', 'rc-test-outcome rc-test-' + (answer.ok ? 'ok' : 'failed'));
            $outcome.append(el('p', 'rc-test-outcome-text', outcomeLine(answer)));
            if (!answer.ok) { $outcome.append(el('p', 'rc-test-fix', 'How to fix: ' + howToFix(answer, schema, account))); }
            $results.append($outcome);
            var range = answer.range;
            if (isObject(range) && typeof range.earliest === 'number' && typeof range.latest === 'number') {
                $results.append(el('p', 'rc-test-range', 'Range: ' + common.absoluteTime(range.earliest) + ' to ' +
                    common.absoluteTime(range.latest)));
            }
            var exchanges = $.grep(answer.exchanges, isObject);
            $results.append(el('h4', 'rc-test-heading', 'Requests (' + exchanges.length + ')'));
            var $exchanges = el('ol', 'rc-test-exchanges');
            $.each(exchanges, function (i, exchange) {
                $exchanges.append(el('li', 'rc-test-exchange').append(exchangeNode(exchange, i + 1, i === 0 || failing(exchange))));
            });
            $results.append($exchanges);
            var records = $.grep($.isArray(answer.records) ? answer.records : [], isObject);
            var $records = el('div', 'rc-test-records');
            var total = typeof answer.records_total === 'number' ? answer.records_total : records.length;
            $records.append(el('h4', 'rc-test-heading', records.length
                ? 'Records that would be indexed: ' + records.length + ' of ' + total + ' shown' : 'No records.'));
            $.each(records.slice(0, MAX_RECORDS_SHOWN), function (i, record) {
                var $block = el('div', 'rc-test-record').append(el('pre', 'rc-test-text', String(record.text)));
                if (record.truncated) { $block.append(el('p', 'rc-truncated', TRUNCATED)); }
                $records.append($block);
            });
            $results.append($records);
            var notes = otherNotes(answer);
            if (notes.length) { $results.append(el('h4', 'rc-test-heading', 'Notes'), list(notes, 'rc-test-notes')); }
            var messages = strings(answer.messages);
            if (messages.length) { $results.append(el('h4', 'rc-test-heading', 'Warnings from the run'), list(messages, 'rc-test-messages')); }
            $results.removeAttr('hidden');
            shown = true;
            focusResult($title);
            return outcomeLine(answer);
        }

        function finish() {
            running = false;
            $button.prop('disabled', false);
            $progress.text('');
        }

        // Focus goes to the result or the refusal, unless the person has gone on to edit the form meanwhile.
        function focusResult($target) {
            if (!movedAway) { $target.focus(); }
        }

        function failed(xhr, textStatus) {
            if (closed) { return; }
            finish();
            // A 200 that is not JSON (a proxy's page, say) is an answer this page cannot read, not a failed request.
            var text = textStatus === 'timeout' ? TIMED_OUT : (xhr && xhr.status === 200 ? UNREADABLE : common.errorText(xhr));
            var named = /^([A-Za-z_][A-Za-z0-9_]*):/.exec(text);
            var fix = null;
            if (xhr && xhr.status === 400 && named && sectionOf(schema, named[1])) {
                fix = howToFix({ message: text, exchanges: [] }, schema, lastAccount);
                options.fieldFor(named[1], text);
            }
            setError(text, fix);
            live.status('');
            focusResult($button);
        }

        function succeeded(answer) {
            if (closed) { return; }
            finish();
            // Hidden values were asked for: an answer that does not say it hid them is not drawn.
            if (!isAnswer(answer) || (askedHidden && answer.values_hidden !== true)) {
                setError(UNREADABLE);
                live.status('');
                focusResult($button);
                return;
            }
            // "Correct <setting> in the <section> section" is no help while that section is closed. Opened before the
            // result is drawn and focused, so the page has its new height when it scrolls there.
            var named = !answer.ok && /^([A-Za-z_][A-Za-z0-9_]*):/.exec(typeof answer.message === 'string' ? answer.message : '');
            if (named) { options.reveal(named[1]); }
            var said = draw(answer, changedWhileRunning);
            // A failure is said in the page's alert, not in its status line, which is drawn as a success.
            if (answer.ok) { live.status(said); } else { live.status(''); live.alert(said); }
        }

        function timesOrRefuse() {
            var range = testRange(inputs.earliest.$input.val(), inputs.latest.$input.val(), nowMs());
            if (!range.problems) { return range; }
            var first = null;
            $.each(['earliest', 'latest'], function (i, which) {
                if (!range.problems[which]) { return; }
                inputs[which].$error.text(range.problems[which]);
                inputs[which].$input.attr('aria-invalid', 'true');
                if (!first) { first = which; }
            });
            setError('The test did not run: ' + (range.problems.earliest && range.problems.latest
                ? 'Earliest and Latest need attention.' : (range.problems.earliest ? 'Earliest needs attention.'
                    : 'Latest needs attention.')));
            pointsAt = 'times';
            inputs[first].$input.focus();
            return null;
        }

        function run() {
            if (running || closed) { return; }
            setError('');
            $.each(inputs, function (which, input) { input.$error.text(''); input.$input.attr('aria-invalid', 'false'); });
            var range = timesOrRefuse();
            if (!range) { return; }
            var asked = options.request();
            if (asked.refused) {
                setError(asked.refused);
                pointsAt = asked.pointsAt || '';
                return;
            }
            askedHidden = $hide.prop('checked');
            var body = $.extend({}, asked.body, range, askedHidden ? { hide_values: true } : {});
            running = true;
            changedWhileRunning = false;
            movedAway = false;
            lastAccount = typeof asked.account === 'string' ? asked.account : '';
            // A failure the last test put in the page's alert is not left beside the new test's progress.
            if (announced) { live.alert(''); }
            announced = true;
            $button.prop('disabled', true);
            $progress.text('Testing... this can take up to 25 seconds.');
            live.status('Testing...');
            common.request('POST', 'testrun', body, TEST_TIMEOUT_MS).done(succeeded).fail(failed);
        }

        // A setting or the box changed: a result already shown no longer describes the form.
        function markChanged() {
            if (running) { changedWhileRunning = true; }
            if (shown) { $results.find('.rc-test-stale').text(STALE); }
        }

        $button.on('click', run);

        return {
            markChanged: markChanged,
            // What a refusal pointed at is gone: 'settings' (no setting a test asks for is marked) or 'json' (its list).
            refusalMended: dropRefusal,
            // The form closed: an answer that arrives later draws nothing.
            destroy: function () {
                // Nothing a test said ("Testing...", its outcome) is left above the list once its form is gone.
                if (announced) { live.clear(); }
                closed = true;
                running = false;
            },
            isRunning: function () { return running; }
        };
    }

    return {
        attach: attach,
        parseTime: parseTime,
        testRange: testRange,
        howToFix: howToFix,
        cutShort: cutShort,
        otherNotes: otherNotes,
        outcomeLine: outcomeLine,
        LIMIT_PATTERN: LIMIT_PATTERN,
        NOTHING_INDEXED: NOTHING_INDEXED
    };
});
