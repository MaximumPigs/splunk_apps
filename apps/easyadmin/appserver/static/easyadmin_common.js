/*
 * Easy Admin - helpers shared by the role, user and app management pages.
 *
 * The pages used to carry their own copy of these functions, so a fix made on one
 * could silently miss the other. They live here once, as the named module
 * 'easyadmin_common'. The dashboards list this file first in their script= attribute and
 * the page script then asks for the module by id. It is not loaded through a RequireJS
 * path on purpose: only script= files carry the app's [install] build in their URL, so
 * only they are refreshed when the build number is bumped.
 *
 * Anything that differs between the pages is passed in (the page root, the rule for
 * which cells a select-all box covers, what to do before loading), never read from a
 * closure, so the pages cannot pick up each other's behaviour.
 *
 * Every value inserted into the page goes in with text(), val() or attr(), never as HTML.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
define('easyadmin_common', ['jquery', 'splunk.util'], function ($, splunkUtil) {
    'use strict';

    // The signed-in user's saved preferences (theme), through Splunk Web's proxy.
    var PREFS_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/servicesNS/'
        + encodeURIComponent(splunkUtil.getConfigValue('USERNAME'))
        + '/user-prefs/data/user-prefs/general');
    // Joins a role or user, a field and an item into one key. NUL cannot occur in any of them.
    var SEP = '\u0000';

    // ---------------------------------------------------------------- theme
    //
    // The page follows the user's theme preference. Classic dashboards do
    // not pick it up on their own, so the page reads the preference first
    // (start) and reloads with ?theme= when Splunk drew the other theme
    // (matchSplunkTheme), before any data is fetched. The panel's palette
    // then matches whatever Splunk drew, by measuring the background behind
    // it rather than depending on how a given Splunk version marks its dark
    // theme in the DOM.

    // Relative luminance of an "rgb(...)"/"rgba(...)" colour, or null when it
    // is transparent or unreadable.
    function luminance(css) {
        var parts = /rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+%?))?/.exec(css || '');
        if (!parts) { return null; }
        if (parts[4] !== undefined && parseFloat(parts[4]) === 0) { return null; }
        var channel = function (value) {
            var c = parseFloat(value) / 255;
            return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
        };
        return 0.2126 * channel(parts[1]) + 0.7152 * channel(parts[2]) + 0.0722 * channel(parts[3]);
    }

    // True when the first opaque background behind the panel is dark.
    function splunkIsDark($root) {
        var node = $root[0] && $root[0].parentNode;
        while (node && node.nodeType === 1) {
            var lum = luminance(window.getComputedStyle(node).backgroundColor);
            if (lum !== null) { return lum < 0.2; }
            node = node.parentNode;
        }
        return false;
    }

    // Value of a query-string parameter in the page URL, or null.
    function urlParam(name) {
        var match = new RegExp('[?&]' + name + '=([^&#]*)').exec(window.location.search);
        return match ? decodeURIComponent(match[1].replace(/\+/g, ' ')) : null;
    }

    // Classic dashboards take their theme from the dashboard itself or the
    // ?theme= URL parameter, not from the user's theme preference. When the
    // preference (from user-prefs) is light or dark and Splunk drew
    // the other one, reload once with ?theme=<preference>. Returns true when
    // a reload is under way.
    //
    // Loop guard: if the URL already asks for the preferred theme, never
    // reload again, even if the page still looks wrong.
    function matchSplunkTheme(preference, $root) {
        if (preference !== 'light' && preference !== 'dark') { return false; }
        if (urlParam('theme') === preference) { return false; }
        if (splunkIsDark($root) === (preference === 'dark')) { return false; }
        var search = window.location.search.replace(/([?&])theme=[^&#]*&?/, '$1').replace(/[?&]$/, '');
        search += (search ? '&' : '?') + 'theme=' + encodeURIComponent(preference);
        window.location.replace(window.location.pathname + search + window.location.hash);
        return true;
    }

    function applyTheme($root) {
        $root.toggleClass('ea-dark', splunkIsDark($root));
    }

    // ---------------------------------------------------------------- helpers

    // A prototype-less object, so an item called "constructor" is just a key.
    function newMap() {
        return Object.create(null);
    }

    function key() {
        return Array.prototype.join.call(arguments, SEP);
    }

    function size(map) {
        var count = 0;
        var name;
        for (name in map) { count += 1; }
        return count;
    }

    function el(tag, className, text) {
        var $node = $(document.createElement(tag));
        if (className) { $node.addClass(className); }
        if (text !== undefined && text !== null) { $node.text(text); }
        return $node;
    }

    function errorText(xhr) {
        var body = xhr && xhr.responseJSON;
        if (body && body.messages && body.messages.length && body.messages[0].text) {
            return body.messages[0].text;
        }
        if (xhr && xhr.status === 404) {
            return 'The Easy Admin endpoint was not found. Splunk must be restarted once after ' +
                'the app is installed or upgraded before the endpoint is registered.';
        }
        if (xhr && xhr.status) {
            return 'Request failed with HTTP ' + xhr.status + '.';
        }
        return 'Could not reach Splunk.';
    }

    // Reads the theme preference from the user's own user-prefs through Splunk
    // Web's proxy (the model endpoint does not report it), and reloads in that
    // theme *before* the model is fetched, so the data is loaded once, not once
    // per theme. A preference
    // that cannot be read is not an error: the page stays in the theme Splunk
    // drew and loads its data. begin() is what the page does first (mark itself busy and draw),
    // load() fetches the page's data.
    function start($root, begin, load) {
        begin();
        $.ajax({
            url: PREFS_ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false,
            timeout: 5000
        }).done(function (prefs) {
            var entry = prefs && prefs.entry && prefs.entry[0];
            if (matchSplunkTheme(entry && entry.content ? entry.content.theme : null, $root)) {
                return;  // reloading in the right theme; no data is loaded yet
            }
            load();
        }).fail(function () {
            load();
        });
    }

    // Column names are drawn out of the flow at LABEL_ANGLE degrees, so they take no room
    // in the header row: size the row for the longest one (its width times sin(angle), plus
    // a line's height times cos(angle), the tick box below and some slack for a late web
    // font). Every width is read before the one write, so a big grid is measured once.
    var LABEL_ANGLE = 40;
    var LABEL_MAX_WIDTH = 220;
    // LABEL_BELOW must equal the CSS `bottom: 28px` of the name and of the slanted grid-line strip.
    var LABEL_BELOW = 28;
    // The name starts this far along the column's right-hand line (the CSS translate).
    var LABEL_INSET = 4;
    var LABEL_SLACK = 4;

    function fitColumnHeads(table) {
        var labels = table.tHead.querySelectorAll('.ea-column-label');
        if (!labels.length) { return; }
        var radians = LABEL_ANGLE * Math.PI / 180;
        var widest = 0;
        var tallest = 0;
        var i;
        for (i = 0; i < labels.length; i += 1) {
            widest = Math.max(widest, labels[i].offsetWidth);
            // A label holding an x is taller than a line of text.
            tallest = Math.max(tallest, labels[i].offsetHeight);
        }
        // A grid in a hidden container measures 0: assume the longest allowed name.
        if (!widest) { widest = LABEL_MAX_WIDTH; }
        var line = tallest || 18;
        table.tHead.rows[0].style.height = Math.ceil(
            (widest + LABEL_INSET) * Math.sin(radians) + (line + 1) * Math.cos(radians)) + LABEL_BELOW + LABEL_SLACK + 'px';
    }

    // ---------------------------------------------------------------- select-all boxes

    // Checked when every cell it covers is ticked, half-ticked when some are,
    // disabled when it covers nothing the person may change.
    function setSelectBox(box, ticked, eligible) {
        box.disabled = !eligible;
        box.checked = eligible > 0 && ticked === eligible;
        box.indeterminate = ticked > 0 && ticked < eligible;
    }

    function rowCells(tr) {
        var inputs = [];
        var i;
        for (i = 1; i < tr.cells.length; i += 1) { inputs.push(tr.cells[i].firstChild); }
        return inputs;
    }

    function columnCells(table, index) {
        var rows = table.tBodies[0].rows;
        var inputs = [];
        var i;
        for (i = 0; i < rows.length; i += 1) { inputs.push(rows[i].cells[index + 1].firstChild); }
        return inputs;
    }

    function updateLineBox(box, inputs, cellEligible) {
        var ticked = 0;
        var eligible = 0;
        var i;
        for (i = 0; i < inputs.length; i += 1) {
            if (cellEligible(inputs[i])) {
                eligible += 1;
                if (inputs[i].checked) { ticked += 1; }
            }
        }
        setSelectBox(box, ticked, eligible);
    }

    // Every header box, in one pass over the cells.
    function refreshSelectBoxes(table, cellEligible) {
        var rows = table.tBodies[0].rows;
        var heads = table.tHead.rows[0].cells;
        var columns = heads.length - 1;
        var ticked = [];
        var eligible = [];
        var i;
        var j;
        for (j = 0; j < columns; j += 1) { ticked.push(0); eligible.push(0); }
        for (i = 0; i < rows.length; i += 1) {
            var rowTicked = 0;
            var rowEligible = 0;
            for (j = 0; j < columns; j += 1) {
                var input = rows[i].cells[j + 1].firstChild;
                if (cellEligible(input)) {
                    rowEligible += 1;
                    eligible[j] += 1;
                    if (input.checked) { rowTicked += 1; ticked[j] += 1; }
                }
            }
            setSelectBox(rows[i].cells[0].querySelector('.ea-select-row'), rowTicked, rowEligible);
        }
        for (j = 0; j < columns; j += 1) {
            setSelectBox(heads[j + 1].querySelector('.ea-select-column'), ticked[j], eligible[j]);
        }
    }

    // After one cell moved: its row's box and its column's box.
    function lineChanged(input, cellEligible) {
        var td = input.parentNode;
        var tr = td.parentNode;
        var table = tr.parentNode.parentNode;
        updateLineBox(tr.cells[0].querySelector('.ea-select-row'), rowCells(tr), cellEligible);
        updateLineBox(table.tHead.rows[0].cells[td.cellIndex].querySelector('.ea-select-column'),
            columnCells(table, td.cellIndex - 1), cellEligible);
    }

    // ---------------------------------------------------------------- request cap

    // The whole request body in UTF-8 bytes; mirrors easyadmin_core.MAX_REQUEST_BYTES, which
    // refuses a larger save with HTTP 413 (a unit test keeps the two equal). The server is the
    // backstop; the page refuses first so the person keeps their edits and gets the reason.
    var MAX_REQUEST_BYTES = 16 * 1024 * 1024;

    function requestBytes(text) {
        return new TextEncoder().encode(text).length;
    }

    // The cap in force. A positive integer in ?ea_max_request_bytes can only lower it: a
    // test hook, so a UI test need not stage 16 MB. The server enforces its own 16 MB
    // whatever the page does.
    function requestLimit() {
        var text = urlParam('ea_max_request_bytes');
        var asked = text !== null && /^[0-9]{1,15}$/.test(text) ? parseInt(text, 10) : 0;
        return asked > 0 && asked < MAX_REQUEST_BYTES ? asked : MAX_REQUEST_BYTES;
    }

    // "16 MB", "17.2 MB": as easyadmin_core.megabytes, which is Python's round(): a size exactly
    // half-way between two tenths (0.25 MB) goes to the even one ("0.2 MB"), where Math.round
    // goes up ("0.3 MB"). A size is a whole number of bytes, so dividing by 2^20 and multiplying
    // by ten is exact and a tie is seen as one.
    function roundedTenths(tenths) {
        var floor = Math.floor(tenths);
        if (tenths - floor === 0.5) { return floor % 2 === 0 ? floor : floor + 1; }
        return Math.round(tenths);
    }

    function megabytes(count) {
        var value = roundedTenths(count / (1024 * 1024) * 10) / 10;
        return (value === Math.floor(value) ? String(value) : value.toFixed(1)) + ' MB';
    }

    // A size for a message: in MB under the real cap, in bytes under one lowered by the hook
    // (which may be under 0.1 MB).
    function sizeText(count, limit) {
        return limit === MAX_REQUEST_BYTES ? megabytes(count) : count + ' bytes';
    }

    // The sentence the server's 413 gives, for a body of ``bytes`` over ``limit``.
    function sizeRefusal(bytes, limit, action) {
        return 'This ' + action + ' is ' + sizeText(bytes, limit) + ', and one ' + action +
            ' can send at most ' + sizeText(limit, limit) + '. ' +
            action.charAt(0).toUpperCase() + action.slice(1) + ' the changes in smaller batches.';
    }

    // ---------------------------------------------------------------- value length

    // The most characters the endpoints read in one value; mirrors easyadmin_core.MAX_VALUE_LENGTH,
    // which refuses a longer one with HTTP 400 for the whole save (a unit test keeps the two
    // equal). A field Splunk stores less of brings its own, smaller limit (the users endpoint
    // sends max_length with each text field); this is the default for one that does not.
    var MAX_VALUE_LENGTH = 4096;

    // Characters as the server counts them: Python's len() counts code points, while a string's
    // .length (and the maxlength attribute) count UTF-16 units, so an emoji is 1 here and 2 there.
    // A lone surrogate counts as one, as Python sees it after json.loads.
    function valueLength(text) {
        // A loop, not a regex match: a multi-megabyte paste must not build a match array.
        var count = text.length;
        var i;
        for (i = 0; i + 1 < text.length; i += 1) {
            var high = text.charCodeAt(i);
            var low = text.charCodeAt(i + 1);
            if (high >= 0xD800 && high <= 0xDBFF && low >= 0xDC00 && low <= 0xDFFF) {
                count -= 1;
                i += 1;
            }
        }
        return count;
    }

    // True when the text is over ``limit`` characters (MAX_VALUE_LENGTH when none is given).
    // Typed on every keystroke, so the answer is cheap unless the length is in the one band where
    // units and characters can disagree: at most N units is at most N characters, and over 2N
    // units is over N characters.
    function tooLong(text, limit) {
        var most = limit || MAX_VALUE_LENGTH;
        if (text.length <= most) { return false; }
        if (text.length > 2 * most) { return true; }
        return valueLength(text) > most;
    }

    // A count for a message, with thousands separators: "5,242,880", not "5242880".
    function grouped(count) {
        return String(count).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    }

    // The most values a list setting may hold; mirrors easyadmin_core.MAX_LIST_VALUES, which
    // counts the list as sent (a unit test keeps the two equal).
    var MAX_LIST_VALUES = 1000;

    // A comma-separated list as the page sends it: trimmed, empty entries dropped, repeats
    // dropped, first-seen order kept. De-duplicated with a map, not a search of the list so
    // far: that was quadratic (40,000 values took 1.5 s, against 17 ms) and this runs on every
    // keystroke of a paste.
    function parseList(text) {
        var seen = newMap();
        var items = [];
        var parts = String(text).split(',');
        var i;
        for (i = 0; i < parts.length; i += 1) {
            var part = parts[i].trim();
            if (part && !seen[part]) {
                seen[part] = true;
                items.push(part);
            }
        }
        return items;
    }

    // Why a whole number would be refused, as a sentence, or ''. ``value`` is the trimmed text,
    // already known to fit the length limit; ``range`` is the field's {minimum, maximum}, as the
    // endpoint's model sends them. The sign is read from the text: Number('-0') < 0 is false, yet
    // splunkd refuses '-0' for a field that may not be negative.
    function wholeNumberProblem(value, range) {
        var signed = !!range && range.minimum < 0;
        if (range && range.minimum >= 0 && value.charAt(0) === '-') {
            return 'Cannot be negative. Enter 0 or more.';
        }
        if (!/^-?[0-9]+$/.test(value)) {
            return signed ?
                'Not a whole number. Enter digits, with a minus sign if negative, such as 3600 or -1.' :
                'Not a whole number. Enter digits only, such as 10.';
        }
        if (!range) { return ''; }
        // Number() rounds, but rounding is monotonic and the limits are exact in a double
        // (2^53 - 1), so a rounded value is over the maximum exactly when the integer is.
        var number = Number(value);
        if (number > range.maximum) {
            return 'Too large to save. Easy Admin saves at most ' + grouped(range.maximum) + '.';
        }
        if (number < range.minimum) {
            return 'Too small to save. Easy Admin saves at least ' + grouped(range.minimum) + '.';
        }
        return '';
    }

    // Why the server would refuse what the person typed into a setting field, as a sentence, or
    // '' when it would not. ``kind`` is 'list', 'int' or anything else (text); ``range`` is the
    // {minimum, maximum} of a whole-number field (without it only the format is checked). The
    // server is the authority; this only says so before the save. A list is judged as the page
    // sends it (see parseList): the count first, as the server checks it first, then each value.
    function settingProblem(text, kind, range) {
        var limit = grouped(MAX_VALUE_LENGTH);
        var value;
        if (kind !== 'list') {
            value = String(text).trim();
            if (tooLong(value)) {
                return 'Too long to save: ' + grouped(valueLength(value)) +
                    ' characters. Easy Admin saves at most ' + limit + '.';
            }
            return kind === 'int' ? wholeNumberProblem(value, range) : '';
        }
        // Under 2 * MAX_LIST_VALUES characters there cannot be more than MAX_LIST_VALUES values
        // (each needs a comma), and no value can be over the limit: the common case costs nothing.
        if (String(text).length <= 2 * MAX_LIST_VALUES - 1) { return ''; }
        var values = parseList(text);
        if (values.length > MAX_LIST_VALUES) {
            return 'Too many values to save: ' + grouped(values.length) +
                '. Easy Admin saves at most ' + grouped(MAX_LIST_VALUES) + '.';
        }
        var longest = 0;
        var i;
        for (i = 0; i < values.length; i += 1) {
            if (tooLong(values[i])) { longest = Math.max(longest, valueLength(values[i])); }
        }
        if (!longest) { return ''; }
        return 'Too long to save: one value is ' + grouped(longest) +
            ' characters. Easy Admin saves at most ' + limit + ' per value.';
    }

    // ---------------------------------------------------------------- export

    // Spreadsheet programs run a cell that starts with one of these as a
    // formula, so a role's own text (a search filter, a default app) could
    // act on whoever opens the file. A leading apostrophe makes it text. A
    // plain whole number stays as it is: -1 is a real value here.
    function csvCell(value) {
        var text = value === null || value === undefined ? '' : String(value);
        if (/^[=+\-@\t\r]/.test(text) && !/^-?\d+$/.test(text)) {
            text = "'" + text;
        }
        if (/[",\r\n]/.test(text)) {
            text = '"' + text.replace(/"/g, '""') + '"';
        }
        return text;
    }

    function csvText(rows) {
        // The byte order mark makes spreadsheet programs read the file as
        // UTF-8; written as an escape to keep this source ASCII.
        return '\uFEFF' + $.map(rows, function (row) {
            return $.map(row, csvCell).join(',') + '\r\n';
        }).join('');
    }

    function pad(number) {
        return (number < 10 ? '0' : '') + number;
    }

    return {
        SEP: SEP,
        LABEL_ANGLE: LABEL_ANGLE,
        LABEL_MAX_WIDTH: LABEL_MAX_WIDTH,
        LABEL_BELOW: LABEL_BELOW,
        LABEL_INSET: LABEL_INSET,
        LABEL_SLACK: LABEL_SLACK,
        luminance: luminance,
        splunkIsDark: splunkIsDark,
        urlParam: urlParam,
        matchSplunkTheme: matchSplunkTheme,
        applyTheme: applyTheme,
        newMap: newMap,
        key: key,
        size: size,
        el: el,
        errorText: errorText,
        start: start,
        fitColumnHeads: fitColumnHeads,
        setSelectBox: setSelectBox,
        rowCells: rowCells,
        columnCells: columnCells,
        updateLineBox: updateLineBox,
        refreshSelectBoxes: refreshSelectBoxes,
        lineChanged: lineChanged,
        csvCell: csvCell,
        csvText: csvText,
        pad: pad,
        MAX_REQUEST_BYTES: MAX_REQUEST_BYTES,
        requestBytes: requestBytes,
        requestLimit: requestLimit,
        megabytes: megabytes,
        sizeText: sizeText,
        sizeRefusal: sizeRefusal,
        MAX_VALUE_LENGTH: MAX_VALUE_LENGTH,
        valueLength: valueLength,
        tooLong: tooLong,
        grouped: grouped,
        MAX_LIST_VALUES: MAX_LIST_VALUES,
        parseList: parseList,
        settingProblem: settingProblem
    };
});
