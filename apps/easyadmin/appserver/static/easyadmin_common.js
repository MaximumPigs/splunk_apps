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
    // (start; preferredTheme says what it asks for) and reloads with ?theme=
    // when Splunk drew the other theme (matchSplunkTheme), before any data is
    // fetched. The panel's palette then matches whatever Splunk drew, by
    // measuring the background behind it rather than depending on how a given
    // Splunk version marks its dark theme in the DOM.
    // Links between the app's own pages then carry ?theme=, so moving between them needs no reload.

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
        if (!match) { return null; }
        try {
            return decodeURIComponent(match[1].replace(/\+/g, ' '));
        } catch (error) {
            // A malformed escape (?role=%E0%A4%A) is a value nobody meant: treat it as absent
            // rather than let a URIError stop the page from starting.
            return null;
        }
    }

    // The theme the saved preference asks for: 'light', 'dark' or null (none).
    // 'default_system_theme' is what a user who never chose one has, and Splunk's own pages
    // follow the operating system or browser setting for it, so this app's pages ask the
    // browser too. It is asked once per page load: a setting changed while a page is open
    // applies at the next load, because reloading then could lose unsaved changes.
    function preferredTheme(saved) {
        if (saved === 'light' || saved === 'dark') { return saved; }
        if (saved !== 'default_system_theme') { return null; }
        var dark;
        try {
            dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
        } catch (error) {
            return null;  // no matchMedia, or one that cannot answer
        }
        if (typeof dark !== 'boolean') { return null; }
        return dark ? 'dark' : 'light';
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

    // ---- carrying the theme on the app's own links
    //
    // Splunk adds this app's stylesheet and scripts about 1.4 s after it has painted its own
    // light page (observed on 10.6.1.1), so a page cannot hide itself from the stylesheet: it
    // would be hidden for the last 25 ms only. What does work is a URL that already says the
    // theme: a page opened with ?theme=<preference> is drawn that way from its first frame.
    // Once the preference is known, the links between the app's own pages carry it.
    var APP_ROOT = splunkUtil.make_url('/app/easyadmin');
    // The nav's default view (default/data/ui/nav/default.xml, tied to it by a test). The app
    // home answers 303 to it without the query string, so the home link points at it directly.
    var DEFAULT_VIEW = 'role_management';
    var VIEW_NAME = /^[A-Za-z0-9_]+$/;

    // The href to use for a link so that it opens in `theme`, or null when the link must stay
    // as it is: another theme value than light or dark, a link that is not to one of this app's
    // own pages on this origin, an in-page #fragment, or an href that cannot be read.
    function themedHref(href, theme, pageHref) {
        if (theme !== 'light' && theme !== 'dark') { return null; }
        if (typeof href !== 'string' || !href || href.charAt(0) === '#') { return null; }
        var url;
        var page;
        try {
            page = new URL(pageHref);
            url = new URL(href, page);
        } catch (error) {
            return null;
        }
        if (url.origin !== page.origin || (url.protocol !== 'http:' && url.protocol !== 'https:')) {
            return null;
        }
        var path = url.pathname;
        if (path === APP_ROOT || path === APP_ROOT + '/') {
            path = APP_ROOT + '/' + DEFAULT_VIEW;
        } else if (path.indexOf(APP_ROOT + '/') !== 0 || !VIEW_NAME.test(path.slice(APP_ROOT.length + 1))) {
            return null;
        }
        // The query is edited as text, not through URLSearchParams, which would rewrite every
        // escape (%20 to +) and so change links this code has no business touching.
        var kept = [];
        var named = [];
        url.search.replace(/^\?/, '').split('&').forEach(function (part) {
            if (!part) { return; }
            (part.split('=')[0] === 'theme' ? named : kept).push(part);
        });
        // Already names this theme, and only it: leave the link as Splunk or the page wrote it.
        if (named.length === 1 && named[0] === 'theme=' + theme) {
            return path === url.pathname ? null : path + url.search + url.hash;
        }
        kept.push('theme=' + theme);
        return path + '?' + kept.join('&') + url.hash;
    }

    function carryOn(anchor, theme) {
        var current = anchor.getAttribute('href');
        var next;
        try {
            next = themedHref(current, theme, window.location.href);
        } catch (error) {
            next = null;
        }
        if (next !== null) { anchor.setAttribute('href', next); }
    }

    var carrying = false;

    // Puts ?theme=<theme> on every link to one of the app's pages, now and when a link is used
    // (Splunk redraws its app bar, and the page draws links of its own later). The listeners
    // are in the capture phase because the app bar's own handlers may stop the click, and they
    // never cancel anything. mouseover, focusin and mousedown come before a middle click, a
    // context-menu "open in a new tab" and a keyboard Enter.
    function carryTheme(theme) {
        if (theme !== 'light' && theme !== 'dark') { return; }
        var links = document.querySelectorAll('a[href]');
        var i;
        for (i = 0; i < links.length; i += 1) { carryOn(links[i], theme); }
        if (carrying) { return; }
        carrying = true;
        var onUse = function (event) {
            var node = event.target;
            var anchor = node && node.closest ? node.closest('a[href]') : null;
            if (anchor) { carryOn(anchor, theme); }
        };
        ['mouseover', 'focusin', 'mousedown', 'click'].forEach(function (type) {
            document.addEventListener(type, onUse, true);
        });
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
    // per theme. A preference that cannot be read is not an error: the page
    // stays in the theme Splunk drew and loads its data. begin() is what the
    // page does first (mark itself busy and draw), load() fetches the page's data.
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
            var theme = preferredTheme(entry && entry.content ? entry.content.theme : null);
            if (matchSplunkTheme(theme, $root)) {
                return;  // reloading in the right theme; no data is loaded yet
            }
            carryTheme(theme);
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

    var cellReasons = 0;    // numbers the ids of the hidden reasons

    // Says why a grid cell is shaded or locked, or takes that back when `why` is ''. The title is
    // the hover text. The keyboard is on the box, and a screen reader does not read the cell's title
    // from there, so the same words are the box's description, from a hidden span. The span goes
    // after the box: rowCells and columnCells take the box to be the cell's first child.
    //
    // `locked`: `why` says why this box cannot be changed although the grid can be edited. It is
    // aria-disabled, not disabled, so the arrow keys still reach it and its reason; the handler in
    // watchCellReasons cancels its click.
    function explainCell(td, input, why, locked) {
        if (locked) { input.setAttribute('aria-disabled', 'true'); } else { input.removeAttribute('aria-disabled'); }
        describeCell(td, input, why);
        if (td === reasonCell) { drawReason(); }
    }

    function describeCell(td, input, why) {
        var note = input.nextSibling;
        if (!why) {
            td.removeAttribute('title');
            if (note) {
                td.removeChild(note);
                input.removeAttribute('aria-describedby');
            }
            return;
        }
        td.setAttribute('title', why);
        if (!note) {
            cellReasons += 1;
            note = document.createElement('span');
            note.className = 'ea-sr-only ea-cell-why';
            note.setAttribute('id', 'ea-cell-why-' + cellReasons);
            td.appendChild(note);
            input.setAttribute('aria-describedby', note.getAttribute('id'));
        }
        note.textContent = why;
    }

    // ---------------------------------------------------------------- the reason in view
    //
    // A title shows only under a mouse. The line above a checkbox grid says the same words for the
    // cell the keyboard is on, or that was clicked or tapped, for a person who has no hover.

    var reasonCell = null;   // the cell the line speaks of
    var reasonBox = null;    // the line on the page

    // A new, empty line for the page to put above its grid. Its height is fixed by the stylesheet,
    // empty or not: a box takes focus as the mouse goes down on it, and a grid that moved then
    // would lose the click. No live region: a screen reader already has the words as the box's
    // description.
    function reasonLine() {
        reasonBox = el('div', 'ea-cell-reason')[0];
        return reasonBox;
    }

    function drawReason() {
        if (!reasonBox) { return; }
        var why = reasonCell && reasonCell.getAttribute('title');
        var $line = $(reasonBox).empty();
        if (why) {
            $line.append(el('span', 'ea-cell-reason-name',
                reasonCell.firstChild.getAttribute('aria-label') + ':'),
            el('span', 'ea-cell-reason-why', why));
        }
    }

    function showReason(td) {
        reasonCell = td;
        drawReason();
    }

    // For a page to call before it draws its grid again: the cell the line speaks of is going.
    function clearReason() {
        showReason(null);
    }

    // The checkbox cell a node is, or is in; a settings table is not a grid and has no line.
    function reasonCellOf(node) {
        return node.closest('table[role="grid"] td.ea-cell');
    }

    // Binds the delegated handlers once on the page root. On the root, not the document: iOS Safari
    // is known for not sending the document a click from a plain cell (not tried here).
    function watchCellReasons($root) {
        var doc = $root[0].ownerDocument;
        $root.on('focusin', function (event) { showReason(reasonCellOf(event.target)); });
        // Also when focus goes to nothing, which no focusin follows.
        $root.on('focusout', clearReason);
        $root.on('click', function (event) {
            var td = reasonCellOf(event.target);
            if (td) {
                // Cancelled, the browser puts the tick back and sends no change.
                if (event.target.getAttribute('aria-disabled') === 'true') { event.preventDefault(); }
                showReason(td);
            } else if (!(reasonCell && reasonCell.contains(doc.activeElement))) {
                // Should focus stay on the box when something that takes none is clicked, so does its
                // reason.
                clearReason();
            }
        });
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

    // ---------------------------------------------------------------- copy to selected rows
    //
    // Index, User and Role management tick rows and copy one row's setting to them: a staged one,
    // or the saved one of the cell that has focus. The counting and the words live here so the pages
    // cannot drift. A row is anything with a ``name``; the nouns ("selected index", "selected users")
    // are each page's.

    function plural(count, one, many) {
        return count + ' ' + (count === 1 ? one : many);
    }

    // The page's message when its data could not be read. ``message`` is what a save has just said (null
    // on a first load or Reload): it is still true, so it stays, above why ``shown`` is out of date.
    function readFailed(message, what, shown, reason) {
        if (!message) { return { kind: 'error', lines: [reason] }; }
        message.kind = 'error';
        message.lines.push('The ' + what + ' could not be read again, so the ' + shown + ' may show ' +
            'values from before the save: ' + reason);
        return message;
    }

    // What is selected among the rows on show: how many can be ticked, how many are, and which.
    // Computed once per pass so a table of thousands is not walked once per button.
    function selectionStats(rows, selected, tickable) {
        var stats = { eligible: 0, ticked: 0, names: newMap() };
        $.each(rows, function (i, row) {
            if (!tickable(row)) { return; }
            stats.eligible += 1;
            if (selected[row.name]) {
                stats.ticked += 1;
                stats.names[row.name] = true;
            }
        });
        return stats;
    }

    // How many rows a copy from ``name`` reaches: the ticked ones on show, never the source.
    function targetCount(stats, name) {
        return stats.ticked - (stats.names[name] ? 1 : 0);
    }

    // The header box of the tick column, and its words. ``one`` / ``many`` name what the rows are.
    // ``none`` says why it is disabled when no row shown can be ticked (default: the account may not).
    function setSelectAllBox($box, stats, one, many, none) {
        none = none || 'No ' + one + ' shown can be changed by your account';
        $box.each(function () { setSelectBox(this, stats.ticked, stats.eligible); });
        $box.attr({
            title: stats.eligible ? 'Select every ' + one + ' shown that you can change' : none,
            'aria-label': stats.eligible ? 'Select all ' + plural(stats.eligible, one, many) +
                ' shown that you can change' : none
        });
    }

    // A copied value as it is said aloud or in a message: a long one (a full name can be 1,023
    // characters) is cut as in the review, never between the two halves of a surrogate pair.
    function copiedValue(value) {
        var text = String(value);
        if (!reviewIsLong(text)) { return text; }
        return text.slice(0, REVIEW_CUT).replace(/[\uD800-\uDBFF]$/, '') + REVIEW_ELLIPSIS;
    }

    // "Copy to N selected": the visible words, and the accessible name, which starts with them
    // (WCAG label in name) and then says what is copied.
    function copyLabel(count, label, value, one, many) {
        var text = 'Copy to ' + count + ' selected';
        return { text: text, name: text + ': ' + label + ' ' + copiedValue(value) + ' to ' +
            plural(count, one, many) };
    }

    // Shows a copy button with its words (copyLabel), or hides it when ``label`` is null. One only
    // keeping its place (copyCell) is left as it is: emptying it would move the rows.
    function showCopyButton($button, label) {
        if (label) {
            $button.removeAttr('hidden').text(label.text).attr('aria-label', label.name);
        } else if (!$button.hasClass('ea-copy-room')) {
            $button.attr('hidden', 'hidden').text('').removeAttr('aria-label');
        }
    }

    // The lines of the message after a copy. told: copied, already (held it, so nothing staged),
    // hidden (selected but not on show), label, value, one, many.
    function copyOutcome(told) {
        var what = told.label + ' ' + copiedValue(told.value);
        var lines = [];
        if (told.copied) {
            lines.push('Copied ' + what + ' to ' + plural(told.copied, told.one, told.many) + '.');
        }
        if (told.already && !told.copied) {
            lines.push('Nothing was staged: ' + plural(told.already, told.one + ' already holds ',
                told.many + ' already hold ') + what + '.');
        } else if (told.already) {
            lines.push(told.already + (told.already === 1 ? ' already holds it, so nothing was staged for it.'
                : ' already hold it, so nothing was staged for them.'));
        }
        if (told.hidden) {
            lines.push(plural(told.hidden, told.one + ' is', told.many + ' are') +
                ' hidden by the filters and ' + (told.hidden === 1 ? 'was' : 'were') + ' not changed.');
        }
        return lines;
    }

    // ---------------------------------------------------------------- redraws during a click

    // A field's "change" fires as the mouse goes down on whatever is clicked next. Taking a message
    // away above the table, or making a row taller, right then moves that control from under the
    // pointer before the button comes up, and the click is lost. The returned function runs a redraw
    // at once, or, while the main button is held, just after the click (several run in the order they
    // were asked for). A redraw must draw what the state holds when it runs, not when it was asked for.
    function afterPress($root) {
        var held = false;
        var waiting = [];
        $root.on('mousedown', function (event) {
            // A select opens its list on mousedown, so it has no click to lose, and a choice made in
            // the list must not wait for a mouseup.
            if (!event.button && !$(event.target).closest('select').length) { held = true; }
        });
        // A drag (of a link, or of selected text) ends with dragend and no mouseup.
        $(document).on('mouseup dragend', function () {
            held = false;
            if (!waiting.length) { return; }
            var redraws = waiting;
            waiting = [];
            // After the click, which follows mouseup in the same turn.
            window.setTimeout(function () {
                $.each(redraws, function (i, redraw) { redraw(); });
            }, 0);
        });
        return function (redraw) {
            if (held) { waiting.push(redraw); } else { redraw(); }
        };
    }

    // ---------------------------------------------------------------- the saved value's button

    // "Copy to N selected" is always under a staged value, and under a saved one only while its cell
    // has focus: a button under every value would bury the table. This keeps which settings cell
    // that is. ``ownerAttr`` is the attribute naming a control's row ('data-role');
    // page.offers(row, field) says whether the cell has something to copy now, and
    // page.sync($settingRow, row, field) brings its button in line.
    function copyCell($root, redrawAfterPress, ownerAttr, page) {
        var doc = $root[0].ownerDocument;
        var focused = null;
        var pressed = null;   // the cell (or control) last pressed, while the pointer may still be on it

        // Takes away the buttons with nothing to offer any more. Removing one shrinks its row, so a
        // field being clicked in a row below would slide up from under the pointer, and the second
        // click of a double-click would press a copy button. While something is pressed the button
        // keeps its place instead, unseen and out of the tab order (ea-copy-room).
        function sweep() {
            $root.find('.ea-copy-selected').each(function () {
                if (page.offers(this.getAttribute(ownerAttr), this.getAttribute('data-field'))) {
                    $(this).removeClass('ea-copy-room');
                } else if (pressed) {
                    $(this).addClass('ea-copy-room');
                } else {
                    $(this).remove();
                }
            });
        }

        // Focus on the field, or on a button of its cell. Unlock and Require a new password are
        // cells of the same class with no settings field.
        function settle() {
            var active = doc.activeElement;
            var td = $root[0].contains(active) ? active.closest('td.ea-setting-cell') : null;
            var input = td && td.querySelector('.ea-setting-input');
            focused = input ? { row: input.getAttribute(ownerAttr), field: input.getAttribute('data-field') } : null;
            sweep();
            if (input) { page.sync($(input).closest('.ea-setting-row'), focused.row, focused.field); }
        }

        // Not at once: on "focusout" the next control does not have focus yet, so the button would
        // go before Tab reached it; and a touch tap sends "mouseover" and "mousedown" together.
        // Nor under a pressed mouse button.
        function later(redraw) {
            window.setTimeout(function () { redrawAfterPress(redraw); }, 0);
        }

        $root.on('focusin focusout', function () { later(settle); });
        $(doc).on('mousedown', function (event) { pressed = event.target.closest('td') || event.target; });
        // After Tab there is no pointer to keep still for. Typing does not count: the pointer may
        // still be on the field typed into.
        $(doc).on('keydown', function (event) {
            if ((event.originalEvent || event).key === 'Tab') { pressed = null; }
        });
        $(doc).on('mouseover', function (event) {
            if (!pressed || pressed.contains(event.target)) { return; }
            pressed = null;
            later(sweep);
        });

        return {
            is: function (row, field) { return !!focused && focused.row === row && focused.field === field; },
            // For a page that draws its table again: the focused control is gone, which a browser
            // may not report, and the rows are new, so no place is kept.
            recheck: function () {
                pressed = null;
                later(settle);
            }
        };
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

    // A name (or a filter, or a box's label) inside a page's message: quoted, so one that is an
    // ordinary word ("user") still reads as a name. For words only: the quotes that make a filter
    // an exact name are part of what the filter means and do not come from here.
    function quoted(name) {
        return '"' + name + '"';
    }

    // '"A", "B", "C"'
    function quotedList(names) {
        return $.map(names, quoted).join(', ');
    }

    // "A", "B" or "C": how the pages name the boxes to untick, the way their labels read.
    function orList(names) {
        if (names.length < 2) { return names.join(''); }
        return names.slice(0, -1).join(', ') + ' or ' + names[names.length - 1];
    }

    function csvText(rows) {
        // The byte order mark makes spreadsheet programs read the file as
        // UTF-8; written as an escape to keep this source ASCII.
        return '\uFEFF' + $.map(rows, function (row) {
            return $.map(row, csvCell).join(',') + '\r\n';
        }).join('');
    }

    // ------------------------------------------------------ effective access
    //
    // What a user ends up with across all their roles, for the panel on User management. The
    // twin of easyadmin_users_core.effective_access: same keys, same order, same values (a shared
    // test runs both over the same cases). The rules are the ones observed on Splunk 10.6.1,
    // listed above that function; the merge runs here because staged role ticks exist only in the
    // browser, and it costs only the one user's roles, so it can run on every tick.

    var COMBINED_LIMITS = ['srchJobsQuota', 'rtSrchJobsQuota', 'srchTimeWin', 'srchTimeEarliest'];
    var PER_ROLE_LIMITS = ['srchDiskQuota', 'cumulativeSrchJobsQuota', 'cumulativeRTSrchJobsQuota'];
    var SYSTEM_DEFAULT_APP = 'launcher';

    function hasOwn(map, name) {
        return Object.prototype.hasOwnProperty.call(map, name);
    }

    // Code-unit order, as Python's sorted() on the ASCII names splunkd stores.
    function byText(a, b) {
        return a < b ? -1 : (a > b ? 1 : 0);
    }

    function sortedUnique(names) {
        var seen = newMap();
        var out = [];
        var i;
        for (i = 0; i < names.length; i += 1) {
            if (names[i] !== '' && !seen[names[i]]) {
                seen[names[i]] = true;
                out.push(names[i]);
            }
        }
        return out.sort(byText);
    }

    // Does an index entry cover a name? '*' is the only wildcard, and an entry that does not start
    // with an underscore never matches an internal index (easyadmin_core.pattern_matches). A
    // linear walk with one backtrack point, not a RegExp: a role's entry is admin-typed text and a
    // pattern of many '*' must not make the page hang.
    function globMatch(pattern, name) {
        if (pattern.indexOf('*') < 0) { return pattern === name; }
        if (name.charAt(0) === '_' && pattern.charAt(0) !== '_') { return false; }
        var p = 0;
        var n = 0;
        var star = -1;
        var resume = 0;
        while (n < name.length) {
            if (p < pattern.length && pattern.charAt(p) === '*') {
                star = p;
                resume = n;
                p += 1;
            } else if (p < pattern.length && pattern.charAt(p) === name.charAt(n)) {
                p += 1;
                n += 1;
            } else if (star >= 0) {
                resume += 1;
                n = resume;
                p = star + 1;
            } else {
                return false;
            }
        }
        while (p < pattern.length && pattern.charAt(p) === '*') { p += 1; }
        return p === pattern.length;
    }

    function globCovers(pattern, name) {
        return pattern === name || (name.indexOf('*') < 0 && globMatch(pattern, name));
    }

    function listOf(value) {
        var out = [];
        var i;
        if (typeof value === 'string') { return value === '' ? [] : [value]; }
        if (!value || typeof value.length !== 'number') { return out; }
        for (i = 0; i < value.length; i += 1) {
            if (value[i] !== null && value[i] !== undefined && String(value[i]) !== '') {
                out.push(String(value[i]));
            }
        }
        return out;
    }

    function textOf(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    // The held roles, the roles reached through their imports (each with the held role it comes
    // through) and the names the model does not hold. A cycle cannot loop.
    function reachedRoles(roleNames, rolesByName) {
        var held = sortedUnique(roleNames);
        var direct = [];
        var unknown = [];
        var seen = newMap();
        var imported = newMap();
        var importedNames = [];
        var i;
        for (i = 0; i < held.length; i += 1) {
            seen[held[i]] = true;
            (hasOwn(rolesByName, held[i]) ? direct : unknown).push(held[i]);
        }
        for (i = 0; i < direct.length; i += 1) {
            var stack = listOf(rolesByName[direct[i]].imported_roles);
            while (stack.length) {
                var current = stack.pop();
                if (seen[current]) { continue; }
                seen[current] = true;
                if (!hasOwn(rolesByName, current)) {
                    unknown.push(current);
                    continue;
                }
                imported[current] = direct[i];
                importedNames.push(current);
                stack = stack.concat(listOf(rolesByName[current].imported_roles));
            }
        }
        return {direct: direct, imported: imported, importedNames: importedNames.sort(byText),
                unknown: unknown.sort(byText)};
    }

    function combineLimit(reached, field) {
        var best = null;
        var zero = null;
        var i;
        for (i = 0; i < reached.length; i += 1) {
            var value = reached[i].access[field];
            if (typeof value !== 'number' || value < 0) { continue; }
            if (value === 0) {
                if (!zero) { zero = reached[i]; }
            } else if (!best || value > best.access[field]) {
                best = reached[i];   // strictly greater: a tie goes to the role first by name
            }
        }
        var winner = zero || best;
        if (!winner) { return {value: null, source: null, no_limit: false}; }
        return {value: zero ? 0 : winner.access[field],
                source: {role: winner.role, via: winner.via}, no_limit: !!zero};
    }

    function effectiveAccess(roleNames, rolesByName, userDefaultApp) {
        var found = reachedRoles(listOf(roleNames), rolesByName);
        var roles = [];
        var reached = [];
        var i;
        for (i = 0; i < found.direct.length; i += 1) {
            roles.push({name: found.direct[i], via: null});
        }
        for (i = 0; i < found.importedNames.length; i += 1) {
            roles.push({name: found.importedNames[i], via: found.imported[found.importedNames[i]]});
        }
        for (i = 0; i < roles.length; i += 1) {
            reached.push({role: roles[i].name, via: roles[i].via,
                          access: rolesByName[roles[i].name].access || {}});
        }
        reached.sort(function (a, b) { return byText(a.role, b.role); });

        function collect(field) {
            var sources = newMap();
            var names = [];
            var r;
            var j;
            for (r = 0; r < reached.length; r += 1) {
                var list = listOf(reached[r].access[field]);
                for (j = 0; j < list.length; j += 1) {
                    if (!sources[list[j]]) {
                        sources[list[j]] = [];
                        names.push(list[j]);
                    }
                    sources[list[j]].push({role: reached[r].role, via: reached[r].via});
                }
            }
            return $.map(names.sort(byText), function (name) {
                return {name: name, sources: sources[name]};
            });
        }

        var allowed = collect('srchIndexesAllowed');
        var dflt = collect('srchIndexesDefault');
        var disallowed = collect('srchIndexesDisallowed');
        var blocked = [];
        var entries = sortedUnique($.map(allowed.concat(dflt), function (e) { return e.name; }));
        for (i = 0; i < entries.length; i += 1) {
            var by = [];
            var d;
            for (d = 0; d < disallowed.length; d += 1) {
                if (globCovers(disallowed[d].name, entries[i])) {
                    var s;
                    for (s = 0; s < disallowed[d].sources.length; s += 1) {
                        by.push(disallowed[d].sources[s].role);
                    }
                }
            }
            if (by.length) { blocked.push({name: entries[i], by: sortedUnique(by)}); }
        }

        var filters = [];
        for (i = 0; i < reached.length; i += 1) {
            var filter = textOf(reached[i].access.srchFilter);
            if (filter.trim() !== '') {
                filters.push({filter: filter, source: {role: reached[i].role, via: reached[i].via}});
            }
        }

        var defaultApp = {value: SYSTEM_DEFAULT_APP, source: null, kind: 'system'};
        if (textOf(userDefaultApp) !== '') {
            defaultApp = {value: textOf(userDefaultApp), source: null, kind: 'user'};
        } else {
            for (i = 0; i < found.direct.length; i += 1) {
                var app = textOf((rolesByName[found.direct[i]].access || {}).defaultApp);
                if (app !== '') {
                    defaultApp = {value: app, source: found.direct[i], kind: 'role'};
                    break;
                }
            }
        }

        var limits = {};
        var perRole = {};
        for (i = 0; i < COMBINED_LIMITS.length; i += 1) {
            limits[COMBINED_LIMITS[i]] = combineLimit(reached, COMBINED_LIMITS[i]);
        }
        for (i = 0; i < PER_ROLE_LIMITS.length; i += 1) {
            var field = PER_ROLE_LIMITS[i];
            perRole[field] = [];
            var k;
            for (k = 0; k < reached.length; k += 1) {
                var value = reached[k].access[field];
                if (typeof value === 'number') {
                    perRole[field].push({role: reached[k].role, via: reached[k].via, value: value});
                }
            }
        }

        return {
            roles: roles,
            unknown_roles: found.unknown,
            indexes_allowed: allowed,
            indexes_default: dflt,
            indexes_disallowed: disallowed,
            blocked: blocked,
            capabilities: collect('capabilities'),
            filters: filters,
            limits: limits,
            per_role: perRole,
            default_app: defaultApp
        };
    }

    // ------------------------------------------------- what splunkd will report as imported

    // The settings splunkd reports an imported_<field> for, and how it combines the roles reached.
    // Observed on Splunk 10.6.1 (tests/live/easyadmin/test_easyadmin_imported_live.py holds each rule
    // against splunkd). It reports none for a default app or for the two cumulative quotas.
    var IMPORTED_RULES = {
        srchJobsQuota: 'quota', rtSrchJobsQuota: 'quota', srchDiskQuota: 'quota',
        srchTimeWin: 'window', srchTimeEarliest: 'earliest', srchFilter: 'filter',
        srchFederatedProvidersAllowed: 'union', srchFederatedProvidersDefault: 'union'
    };

    // splunkd's order, by code point. JavaScript's own is by UTF-16 unit, which puts a character
    // beyond the basic plane before U+E000 to U+FFFF.
    function byCodePoint(a, b) {
        var i = 0;
        while (i < a.length && i < b.length) {
            var x = a.codePointAt(i);
            var y = b.codePointAt(i);
            if (x !== y) { return x - y; }
            i += x > 0xffff ? 2 : 1;
        }
        return a.length - b.length;
    }

    // What splunkd will report as imported_<field> for a role that reaches `sources`: one
    // {role, value} for each role reached through imported_roles at any depth, never the role
    // itself, the value in the model's shape. Text or a list, like the model's `imported`; null for
    // a field with no rule, and for a number that is not a whole one.
    // This is what splunkd *reports*, not what a user is held to, so combineLimit is no help: here a
    // 0 on either time field is reported as -1, and the earliest time is not a limit at all but the
    // value of whichever role comes last by name.
    function importedSetting(field, sources) {
        var rule = hasOwn(IMPORTED_RULES, field) ? IMPORTED_RULES[field] : null;
        var i;
        if (!rule) { return null; }
        if (rule === 'union' || rule === 'filter') {
            var seen = newMap();
            var found = [];
            var add = function (item) {
                if (item !== '' && !seen[item]) { seen[item] = true; found.push(item); }
            };
            for (i = 0; i < sources.length; i += 1) {
                if (rule === 'filter') {
                    add(textOf(sources[i].value));
                } else {
                    listOf(sources[i].value).forEach(add);
                }
            }
            found.sort(byCodePoint);
            return rule === 'union' ? found : found.join(' OR ');
        }
        var numbers = [];
        var last = null;
        for (i = 0; i < sources.length; i += 1) {
            var text = textOf(sources[i].value);
            if (!/^-?[0-9]+$/.test(text)) { return null; }
            numbers.push(Number(text));
            if (!last || byCodePoint(sources[i].role, last.role) > 0) {
                last = {role: sources[i].role, number: Number(text)};
            }
        }
        if (rule === 'earliest') { return String(last && last.number > 0 ? last.number : -1); }
        var unlimited = numbers.indexOf(0) >= 0;
        var highest = numbers.reduce(function (a, b) { return Math.max(a, b); }, 0);
        if (rule === 'quota') { return String(unlimited ? 0 : highest); }
        return String(unlimited || highest === 0 ? -1 : highest);
    }

    // ------------------------------------------------------ review before saving
    //
    // Save on the two management pages opens this panel instead of a browser confirm box: every
    // staged change as a line, grouped by role or user, each with its own x. The pages work out the
    // lines from their staged state (what a line means differs per page); the drawing, the order and
    // the keyboard handling live here once. Everything drawn goes in with textContent and
    // setAttribute: names and values come from the server and from what an admin typed.

    // A value longer than this is cut with an ellipsis; the full text shows on hover and on focus.
    var REVIEW_CUT = 60;
    var REVIEW_ARROW = ' → ';
    var REVIEW_ELLIPSIS = '…';

    function reviewIsLong(text) {
        return String(text).length > REVIEW_CUT;
    }

    // A staged value as one line of text: a list joined with ", ", nothing as ``emptyText``.
    function reviewValueText(value, emptyText) {
        var text;
        if (value === null || value === undefined) {
            text = '';
        } else if (typeof value === 'object' && typeof value.length === 'number') {
            text = Array.prototype.join.call(value, ', ');
        } else {
            text = String(value);
        }
        return text === '' ? (emptyText === undefined ? '(empty)' : emptyText) : text;
    }

    // [{owner, ...}] -> [{owner, lines}]: owners by name regardless of case, each one's lines by tab,
    // then attribute, then item. A stable order, so the list does not jump about as lines are discarded.
    function reviewGroups(lines) {
        var order = [];
        var i;
        for (i = 0; i < lines.length; i += 1) { order.push({ line: lines[i], at: i }); }
        var low = function (text) { return String(text).toLowerCase(); };
        order.sort(function (a, b) {
            var x = a.line;
            var y = b.line;
            return byText(low(x.owner), low(y.owner)) || byText(x.owner, y.owner) ||
                (x.tabIndex - y.tabIndex) || (x.fieldIndex - y.fieldIndex) ||
                byText(String(x.item || ''), String(y.item || '')) || (a.at - b.at);
        });
        var groups = [];
        for (i = 0; i < order.length; i += 1) {
            var last = groups[groups.length - 1];
            if (!last || last.owner !== order[i].line.owner) {
                last = { owner: order[i].line.owner, lines: [] };
                groups.push(last);
            }
            last.lines.push(order[i].line);
        }
        return groups;
    }

    function reviewNode(tag, className, text) {
        var node = document.createElement(tag);
        if (className) { node.className = className; }
        if (text !== undefined && text !== null) { node.textContent = text; }
        return node;
    }

    // A value in a line: cut when long, and then a stop in the tab order carrying the whole text.
    function reviewValueNode(text) {
        var node = reviewNode('span', 'ea-review-value');
        if (reviewIsLong(text)) {
            node.className += ' ea-review-cut';
            node.setAttribute('tabindex', '0');
            node.setAttribute('title', text);
            node.textContent = text.slice(0, REVIEW_CUT) + REVIEW_ELLIPSIS;
        } else {
            node.textContent = text;
        }
        return node;
    }

    // The words of a line, for the x's label.
    function reviewLineText(line) {
        var parts = [];
        if (line.where) { parts.push(line.where); }
        if (line.item) { parts.push(line.item); }
        var what = line.change || (line.to !== undefined ? line.from + REVIEW_ARROW + line.to : '');
        return line.owner + ': ' + parts.concat(what ? [what] : []).join(', ');
    }

    function reviewLineNode(line, onDiscard) {
        var li = reviewNode('li', 'ea-review-line');
        li.setAttribute('data-owner', line.owner);
        li.setAttribute('data-kind', line.kind);
        if (line.tab) { li.setAttribute('data-tab', line.tab); }
        if (line.field) { li.setAttribute('data-field', line.field); }
        if (line.item) { li.setAttribute('data-item', line.item); }
        var text = reviewNode('span', 'ea-review-text');
        if (line.where) { text.appendChild(reviewNode('span', 'ea-review-where', line.where)); }
        if (line.item) { text.appendChild(reviewNode('span', 'ea-review-item', line.item)); }
        if (line.change || line.to !== undefined) {
            var change = reviewNode('span', 'ea-review-change');
            if (line.change) {
                change.textContent = line.change;
            } else {
                change.appendChild(reviewValueNode(line.from));
                change.appendChild(document.createTextNode(REVIEW_ARROW));
                change.appendChild(reviewValueNode(line.to));
            }
            text.appendChild(change);
        }
        if (line.note) { text.appendChild(reviewNode('span', 'ea-review-line-note', line.note)); }
        if (line.hidden) {
            var badge = reviewNode('span', 'ea-badge ea-review-hidden', 'hidden by filter');
            badge.setAttribute('title', 'A filter hides this on the page. It is still saved.');
            text.appendChild(badge);
        }
        li.appendChild(text);
        var x = reviewNode('button', 'ea-discard-one ea-review-discard', '×');
        x.setAttribute('type', 'button');
        x.setAttribute('aria-label', 'Discard: ' + reviewLineText(line));
        // A line the page cannot discard (it would undo into a state the grid refuses) keeps a disabled
        // x that says why, as the grid's own locked box does; the line's note says what to do instead.
        if (line.locked) {
            x.disabled = true;
            x.setAttribute('title', line.locked);
        } else {
            x.setAttribute('title', 'Discard this change');
        }
        $(x).on('click', function () {
            if (!x.disabled) { onDiscard(line); }
        });
        li.appendChild(x);
        return li;
    }

    var REVIEW_KEYS = 'keydown.easyadmin-review';

    // Draws the review panel into ``$root`` (replacing one already there), or removes it when ``opts``
    // is null. opts: {summary, notes: [{text, error}], lines, applyLabel, onApply, onKeep,
    // onDiscard(line, index), focusIndex}. A line with ``locked`` (the reason, as text) has a disabled x.
    // ``index`` is the line's place in the list as drawn; the page gives it back as focusIndex after a
    // discard so focus moves to the next x that can be used (else the one before, else the heading).
    // Without it focus lands on the heading.
    function reviewPanel($root, opts) {
        var old = $root.find('.ea-review');
        var scroll = old.length ? (old.find('.ea-review-list')[0] || {}).scrollTop || 0 : 0;
        old.remove();
        $root.find('.ea-review-backdrop').remove();
        $(document).off(REVIEW_KEYS);
        if (!opts) { return; }

        var backdrop = reviewNode('div', 'ea-review-backdrop');
        $(backdrop).on('click', function () { opts.onKeep(); });
        var panel = reviewNode('aside', 'ea-review');
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');
        panel.setAttribute('aria-labelledby', 'ea-review-title');
        var title = reviewNode('h2', 'ea-review-title', 'Review changes');
        title.setAttribute('id', 'ea-review-title');
        title.setAttribute('tabindex', '-1');
        panel.appendChild(title);
        panel.appendChild(reviewNode('p', 'ea-review-summary', opts.summary));
        var i;
        for (i = 0; i < opts.notes.length; i += 1) {
            var note = reviewNode('p', 'ea-review-note' + (opts.notes[i].error ? ' ea-review-note-error' : ''),
                opts.notes[i].text);
            if (opts.notes[i].error) { note.setAttribute('role', 'alert'); }
            panel.appendChild(note);
        }

        var list = reviewNode('div', 'ea-review-list');
        var flat = [];
        var groups = reviewGroups(opts.lines);
        var discard = function (line) { opts.onDiscard(line, flat.indexOf(line)); };
        var g;
        for (g = 0; g < groups.length; g += 1) {
            var section = reviewNode('section', 'ea-review-group');
            section.setAttribute('data-owner', groups[g].owner);
            section.appendChild(reviewNode('h3', 'ea-review-owner', groups[g].owner));
            var ul = reviewNode('ul', 'ea-review-lines');
            var j;
            for (j = 0; j < groups[g].lines.length; j += 1) {
                flat.push(groups[g].lines[j]);
                ul.appendChild(reviewLineNode(groups[g].lines[j], discard));
            }
            section.appendChild(ul);
            list.appendChild(section);
        }
        panel.appendChild(list);

        var actions = reviewNode('div', 'ea-review-actions');
        var keep = reviewNode('button', 'btn ea-review-keep', 'Keep editing');
        keep.setAttribute('type', 'button');
        $(keep).on('click', function () { opts.onKeep(); });
        var apply = reviewNode('button', 'btn btn-primary ea-review-apply', opts.applyLabel);
        apply.setAttribute('type', 'button');
        $(apply).on('click', function () { opts.onApply(); });
        actions.appendChild(keep);
        actions.appendChild(apply);
        panel.appendChild(actions);

        $root.append($(backdrop)).append($(panel));
        list.scrollTop = scroll;

        // Escape closes, and Tab stays inside while the panel is open (it is modal). On the document,
        // not the panel: after a click on plain text focus is on the body, and Escape must still work.
        $(document).on(REVIEW_KEYS, function (event) {
            if (event.key === 'Escape') {
                event.preventDefault();
                opts.onKeep();
                return;
            }
            if (event.key !== 'Tab') { return; }
            var stops = $.grep(panel.querySelectorAll('button, [tabindex="0"]'), function (node) {
                return !node.disabled;
            });
            var first = stops[0];
            var last = stops[stops.length - 1];
            var at = document.activeElement;
            var inside = panel.contains(at);
            if (event.shiftKey && (!inside || at === first || at === title)) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && (!inside || at === last)) {
                event.preventDefault();
                first.focus();
            }
        });

        // A disabled button cannot take focus, so it would be lost to the page behind the panel.
        var buttons = panel.querySelectorAll('.ea-review-discard');
        var target = title;
        if (typeof opts.focusIndex === 'number') {
            var k;
            for (k = Math.min(opts.focusIndex, buttons.length - 1); k >= 0 && target === title; k -= 1) {
                if (!buttons[k].disabled) { target = buttons[k]; }
            }
            for (k = opts.focusIndex; k < buttons.length && target === title; k += 1) {
                if (!buttons[k].disabled) { target = buttons[k]; }
            }
        }
        target.focus();
    }

    // ---------------------------------------------------------------- legend
    //
    // The key above a grid: a row of sample cells, each with a short label that names the look
    // in words (colour is never the only cue). A sample is decoration for the eye: hidden from
    // assistive technology, inert (not focusable, not clickable) and carrying no data-* attribute
    // or cell class, so none of the grid's delegated handlers can ever see it. The page gives it
    // the grid's own state classes, and the stylesheet shares the grid's rules with it.
    function keySample(className, $inner) {
        var $sample = el('span', 'ea-key-sample' + (className ? ' ' + className : ''))
            .attr({'aria-hidden': 'true', inert: ''});
        if ($inner) { $sample.append($inner); }
        // A browser without inert still must not toggle a sample or let the click out.
        $sample.on('click', function (event) {
            event.preventDefault();
            event.stopPropagation();
        });
        return $sample;
    }

    function keyCheckbox(checked) {
        return el('input').attr({type: 'checkbox', tabindex: '-1'}).prop('checked', !!checked);
    }

    // items: [{sample: $node, label: text}] in the order shown.
    function keyList(items) {
        var $list = el('ul', 'ea-key').attr('aria-label', 'Key');
        $.each(items, function (i, item) {
            $list.append(el('li').append(item.sample, el('span', 'ea-key-label', item.label)));
        });
        return $list;
    }

    // The wording that explains the page, behind a native disclosure (keyboard and screen readers
    // for free). Built closed; the page keeps the open state in memory (not stored) and passes it
    // back in, because the page is redrawn on most actions and a fresh element is closed.
    function helpDisclosure(isOpen, onToggle, text) {
        var $help = el('details', 'ea-help');
        if (isOpen) { $help.attr('open', ''); }
        $help.append(el('summary', null, 'How this page works').attr('data-fid', 'help'));
        $help.append(el('p', null, text));
        $help.on('toggle', function () { onToggle(this.open); });
        return $help;
    }

    // ------------------------------------------------ the column under the pointer
    //
    // On a checkbox grid the cell under the pointer (or holding keyboard focus) lights its whole
    // column as the row already is lit, so the eye does not have to trace an angled name down the
    // page. The styles are in each page's stylesheet ("the column under the pointer").
    //
    // Cost: the grid has one <col> per column (colGroup), and lighting a column puts a class on
    // that <col> only (one element; the browser paints its background under every transparent
    // cell), on the column's header, and on the shaded or amber cells (they have their own hover
    // shades, so a <col> cannot show through them). A class on every cell of a 5000-row grid took
    // about 47 ms per move; this takes about 16 ms (median, headless Chromium, real stylesheet).

    var COLUMN_CLASS = 'ea-col-hover';

    // The <colgroup> of a matrix grid: one <col> for the row headers and one per column.
    function colGroup(count) {
        var $group = el('colgroup');
        var i;
        for (i = 0; i <= count; i += 1) { $group.append(el('col')); }
        return $group;
    }

    function tagIs(node, tag) {
        return !!node && node.nodeType === 1 && node.tagName.toLowerCase() === tag;
    }

    // Binds the delegated handlers once on the page root (never on grid elements: a redraw
    // replaces the whole table). A settings table, a row header and the corner light nothing.
    function columnHighlight($root) {
        var root = $root[0];
        var pointer = null;   // {table, index} under the pointer
        var focused = null;   // {table, index} holding keyboard focus
        var shown = null;     // {table, index} drawn as lit
        var marked = [];      // the elements carrying the class, so clearing needs no search

        function tableOf(node) {
            while (node && !tagIs(node, 'table')) { node = node.parentNode; }
            return node && node.classList.contains('ea-table') && !node.classList.contains('ea-settings') &&
                root.contains(node) ? node : null;
        }

        // The column a node is in, or null for a row header, the corner or anything not in a grid.
        function columnOf(node) {
            while (node && !tagIs(node, 'td') && !tagIs(node, 'th')) { node = node.parentNode; }
            if (!node || !(node.classList.contains('ea-cell') || node.classList.contains('ea-column'))) {
                return null;
            }
            var table = tableOf(node);
            return table ? { table: table, index: node.cellIndex } : null;
        }

        function same(a, b) {
            return (!a && !b) || (!!a && !!b && a.table === b.table && a.index === b.index);
        }

        function mark(node) {
            if (node) {
                node.classList.add(COLUMN_CLASS);
                marked.push(node);
            }
        }

        function clear() {
            var i;
            for (i = 0; i < marked.length; i += 1) { marked[i].classList.remove(COLUMN_CLASS); }
            marked = [];
        }

        function show() {
            // The pointer is what the person is looking at, so it wins; focus comes back when it leaves.
            var want = pointer || focused;
            // A grid that was redrawn is no longer in the page: nothing to light until the next move.
            if (want && !root.contains(want.table)) { want = null; }
            if (same(want, shown)) { return; }
            clear();
            shown = want;
            if (!want) { return; }
            var table = want.table;
            var i;
            for (i = 0; i < table.children.length; i += 1) {
                if (tagIs(table.children[i], 'colgroup')) { mark(table.children[i].children[want.index]); }
            }
            if (table.tHead && table.tHead.rows[0]) { mark(table.tHead.rows[0].cells[want.index]); }
            var rows = table.tBodies.length ? table.tBodies[0].rows : [];
            for (i = 0; i < rows.length; i += 1) {
                var cell = rows[i].cells[want.index];
                if (cell && (cell.classList.contains('ea-effective') || cell.classList.contains('ea-added'))) {
                    mark(cell);
                }
            }
        }

        $root.on('mouseover', function (event) {
            pointer = columnOf(event.target);
            show();
        });
        // Moving between cells, or onto a cell's own box, stays inside the table: the mouseover
        // that follows says where. Only leaving the table clears the pointer.
        $root.on('mouseout', function (event) {
            var table = tableOf(event.target);
            if (table && !(event.relatedTarget && table.contains(event.relatedTarget))) {
                pointer = null;
                show();
            }
        });
        $root.on('focusin', function (event) {
            focused = columnOf(event.target);
            show();
        });
        // Focus passing to another box is followed by its focusin: use where it goes, so the
        // column is not cleared and drawn again in between.
        $root.on('focusout', function (event) {
            focused = event.relatedTarget ? columnOf(event.relatedTarget) : null;
            show();
        });
    }

    // ------------------------------------------------ arrow keys in a checkbox grid
    //
    // A checkbox grid is one tab stop (a roving tabindex): the arrow keys move between its
    // controls, Home and End go to the ends of a row, Ctrl+Home and Ctrl+End to the first and last
    // box, and Tab leaves the grid. The controls are the boxes (row header, column header, cells)
    // and the buttons in the headers (Clone..., the x on a new role or an added column, a user's
    // name). Only the tab stop has tabindex 0; the page sets -1 on every other one while it
    // builds the grid (one pass, no second walk over tens of thousands of boxes).
    //
    // gridTarget is pure: it works on an accessor, so the rules are unit-tested in Node. Row 0 is
    // the header row. A position is {row, cell, stop}: the control `stop` of cell number `cell`
    // (its index in the row) in row `row`.

    // The first enabled control from a position in one direction along a row, the position
    // itself included. Omit cell and stop to start at the row's end.
    function scanRow(grid, row, dir, cell, stop) {
        var count = grid.cells(row);
        var c = cell === undefined ? (dir > 0 ? 0 : count - 1) : cell;
        var first = stop !== undefined;
        while (c >= 0 && c < count) {
            var stops = grid.stops(row, c);
            var s = first ? stop : (dir > 0 ? 0 : stops.length - 1);
            first = false;
            for (; s >= 0 && s < stops.length; s += dir) {
                if (stops[s].enabled) { return { row: row, cell: c, stop: s }; }
            }
            c += dir;
        }
        return null;
    }

    // A control of the cell for a move that arrives from another row: the same kind as the one
    // left (a box to a box, a button to a button) and else the other kind, enabled either way.
    function pickStop(stops, kind) {
        var other = -1;
        var i;
        for (i = 0; i < stops.length; i += 1) {
            if (!stops[i].enabled) { continue; }
            if (stops[i].kind === kind) { return i; }
            if (other < 0) { other = i; }
        }
        return other;
    }

    // The first (dir 1) or last (dir -1) box of a body cell: the first role's first column, or
    // the last role's last. Never a header box, so Space there cannot discard an added column.
    function gridEdge(grid, dir) {
        var rows = grid.rows;
        var r = dir > 0 ? 1 : rows - 1;
        for (; r >= 1 && r < rows; r += dir) {
            var count = grid.cells(r);
            var c = dir > 0 ? 1 : count - 1;
            for (; c >= 1 && c < count; c += dir) {
                var stops = grid.stops(r, c);
                var s = dir > 0 ? 0 : stops.length - 1;
                for (; s >= 0 && s < stops.length; s += dir) {
                    if (stops[s].enabled && stops[s].kind === 'input') { return { row: r, cell: c, stop: s }; }
                }
            }
        }
        return null;
    }

    // Where the tab stop goes when the grid has none: the first cell, else (no enabled box in
    // a body cell: a read-only grid) the first enabled control anywhere.
    function gridStart(grid) {
        var found = gridEdge(grid, 1);
        var r;
        for (r = 1; !found && r < grid.rows; r += 1) { found = scanRow(grid, r, 1); }
        return found || (grid.rows ? scanRow(grid, 0, 1) : null);
    }

    // The control a key moves to, or null (an edge, nothing enabled that way, a key that is not
    // ours). key: {key: 'ArrowUp', ctrl: bool}.
    function gridTarget(grid, from, key) {
        var name = key.key;
        var dir;
        if (name === 'ArrowRight') { return scanRow(grid, from.row, 1, from.cell, from.stop + 1); }
        if (name === 'ArrowLeft') { return scanRow(grid, from.row, -1, from.cell, from.stop - 1); }
        if (name === 'Home' || name === 'End') {
            dir = name === 'Home' ? 1 : -1;
            return key.ctrl ? gridEdge(grid, dir) : scanRow(grid, from.row, dir);
        }
        if (name === 'ArrowUp' || name === 'ArrowDown') {
            dir = name === 'ArrowDown' ? 1 : -1;
            var kind = grid.stops(from.row, from.cell)[from.stop].kind;
            var r;
            for (r = from.row + dir; r >= 0 && r < grid.rows; r += dir) {
                if (from.cell >= grid.cells(r)) { continue; }
                var stops = grid.stops(r, from.cell);
                var at = pickStop(stops, kind);
                if (at >= 0) { return { row: r, cell: from.cell, stop: at }; }
            }
        }
        return null;
    }

    // The same on a plain nested array, shape[row][cell] = [{kind, enabled}], for the Node tests.
    function gridTargetIn(shape, from, key) {
        return gridTarget({
            rows: shape.length,
            cells: function (r) { return shape[r].length; },
            stops: function (r, c) { return shape[r][c]; }
        }, from, key);
    }

    // ---- the DOM side

    var gridMemory = newMap();   // grid id -> the control last held: {row, col, kind, index}
    // Whether focus was in a grid and on what; pointer: a mouse button went down in this turn.
    var gridFocus = { inside: false, last: null, pointer: false };

    // A link is a control too: Role management's row header holds a user-count link, and an
    // extra Tab stop on every row would undo the grid's single one.
    var CONTROLS = 'input, button, a[href]';

    function gridStops(cell) {
        return Array.prototype.slice.call(cell.querySelectorAll(CONTROLS));
    }

    function rowNumber(table, tr) {
        return typeof tr.rowIndex === 'number' ? tr.rowIndex : Array.prototype.indexOf.call(table.rows, tr);
    }

    function gridAccessor(table) {
        return {
            rows: table.rows.length,
            cells: function (r) { return table.rows[r].cells.length; },
            stops: function (r, c) {
                return gridStops(table.rows[r].cells[c]).map(function (node) {
                    return { kind: node.tagName.toLowerCase(), enabled: !node.disabled };
                });
            }
        };
    }

    function gridOf(node) {
        var table = node && node.closest ? node.closest('table') : null;
        return table && table.getAttribute('role') === 'grid' ? table : null;
    }

    function isControl(node) {
        return !!node && node.nodeType === 1 && (tagIs(node, 'input') || tagIs(node, 'button') ||
        (tagIs(node, 'a') && node.hasAttribute('href')));
    }

    function positionOf(table, node) {
        var cell = node.closest('td, th');
        if (!cell) { return null; }
        return {
            row: rowNumber(table, cell.parentNode),
            cell: cell.cellIndex,
            stop: gridStops(cell).indexOf(node)
        };
    }

    function controlAt(table, pos) {
        return pos ? gridStops(table.rows[pos.row].cells[pos.cell])[pos.stop] : null;
    }

    // Moves tabindex 0 to this control, or takes it from the grid when node is null. The table
    // remembers its tab stop, because a selector that looks for it tests every box of the grid (on
    // 100,000 boxes that was nearly all the time an arrow key took, more with shaded cells). So a
    // page draws every control with -1, leaves tabindex to this, and redraws the table rather than
    // replace a control inside it.
    function moveStop(table, node) {
        var held = table.eaTabStop;
        if (held) { held.setAttribute('tabindex', '-1'); }
        if (node) { node.setAttribute('tabindex', '0'); }
        table.eaTabStop = node;
    }

    // Makes this control the grid's one tab stop, and remembers its place for the next redraw.
    function setStop(table, node) {
        moveStop(table, node);
        var id = table.getAttribute('data-grid');
        var pos = positionOf(table, node);
        if (id && pos) {
            var head = table.rows[0].cells[pos.cell];
            var same = gridStops(node.closest('td, th')).filter(function (other) {
                return other.tagName === node.tagName;
            });
            gridMemory[id] = {
                row: table.rows[pos.row].getAttribute('data-row') || '',
                col: head ? head.getAttribute('data-col') || '' : '',
                kind: node.tagName.toLowerCase(),
                index: same.indexOf(node)
            };
        }
    }

    // The remembered control, if its row and column are still drawn. Rows and columns are found
    // by comparing attributes in script, never with a selector built from a name.
    function recall(table, memory) {
        var head = table.rows[0].cells;
        var column = -1;
        var r;
        var c;
        for (c = 0; c < head.length; c += 1) {
            if ((head[c].getAttribute('data-col') || '') === memory.col) { column = c; break; }
        }
        if (column < 0) { return null; }
        for (r = 0; r < table.rows.length; r += 1) {
            if ((table.rows[r].getAttribute('data-row') || '') !== memory.row) { continue; }
            var cell = table.rows[r].cells[column];
            var same = cell ? gridStops(cell).filter(function (node) {
                return node.tagName.toLowerCase() === memory.kind && !node.disabled;
            }) : [];
            return same[memory.index] || same[0] || null;
        }
        return null;
    }

    // Keeps the tab stop on an enabled control: when its box became disabled (a user's last
    // role), it moves to the nearest enabled one in its row, else the grid's first.
    function ensureStop(table) {
        var current = table.eaTabStop;
        if (current && !current.disabled) { return; }
        var grid = gridAccessor(table);
        var pos = current ? positionOf(table, current) : null;
        var target = null;
        if (pos) {
            target = scanRow(grid, pos.row, 1, pos.cell, pos.stop + 1) ||
                scanRow(grid, pos.row, -1, pos.cell, pos.stop - 1);
        }
        target = target || gridStart(grid);
        moveStop(table, controlAt(table, target));
    }

    // Scrolls the grid's own box so the cell is not under the sticky header row or the sticky
    // row header, then lets the page scroll if the grid itself is off screen. Without layout
    // (the Node harness) there is nothing to do.
    function reveal(node) {
        var cell = node.closest ? node.closest('td, th') : null;
        var wrap = cell ? cell.closest('.ea-table-wrap') : null;
        if (!cell || !cell.getBoundingClientRect) { return; }
        if (wrap) {
            var box = wrap.getBoundingClientRect();
            var at = cell.getBoundingClientRect();
            var row = cell.parentNode;
            var inHead = !!row.parentNode && tagIs(row.parentNode, 'thead');
            var table = cell.closest('table');
            var top = box.top + wrap.clientTop;
            var left = box.left + wrap.clientLeft;
            if (!inHead && table.tHead) { top += table.tHead.getBoundingClientRect().height; }
            if (cell.cellIndex > 0) { left += row.cells[0].getBoundingClientRect().width; }
            var bottom = box.top + wrap.clientTop + wrap.clientHeight;
            var right = box.left + wrap.clientLeft + wrap.clientWidth;
            if (!inHead) {
                if (at.top < top) { wrap.scrollTop -= top - at.top; }
                else if (at.bottom > bottom) { wrap.scrollTop += at.bottom - bottom; }
            }
            if (cell.cellIndex > 0) {
                if (at.left < left) { wrap.scrollLeft -= left - at.left; }
                else if (at.right > right) { wrap.scrollLeft += at.right - right; }
            }
        }
        if (cell.scrollIntoView) { cell.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
    }

    function focusControl(node) {
        node.focus({ preventScroll: true });
        reveal(node);
    }

    function anyEnabled(table) {
        var controls = table.querySelectorAll(CONTROLS);
        var i;
        for (i = 0; i < controls.length; i += 1) {
            if (!controls[i].disabled) { return true; }
        }
        return false;
    }

    // Called by a page after each grid it draws is in the document: the tab stop goes back to
    // the control last held (same row and column, when still drawn), else the first cell. Focus
    // is moved only when it was in the grid before the redraw took the element away.
    function gridReady(table, gridId) {
        table.setAttribute('data-grid', gridId);
        var target = gridMemory[gridId] ? recall(table, gridMemory[gridId]) : null;
        // A read-only grid has no enabled control at all, and gridStart would walk every cell to
        // find that out (about 170 ms on 100,000 boxes, on every redraw): one flat pass says so.
        if (!target && anyEnabled(table)) {
            var start = gridStart(gridAccessor(table));
            target = controlAt(table, start);
        }
        if (target) {
            setStop(table, target);
            ensureStop(table);
        }
        var doc = table.ownerDocument;
        var lost = gridFocus.inside && gridFocus.last && !doc.documentElement.contains(gridFocus.last) &&
            (!doc.activeElement || doc.activeElement === doc.body);
        if (lost) {
            var stop = table.eaTabStop;
            if (stop) { focusControl(stop); gridFocus.last = stop; }
        }
    }

    var GRID_KEYS = { ArrowUp: 1, ArrowDown: 1, ArrowLeft: 1, ArrowRight: 1, Home: 1, End: 1 };

    // Binds the delegated handlers once on the page root. Call it after the page's own change
    // handlers, so the tab stop sees the boxes' disabled state they set.
    function gridKeys($root) {
        var root = $root[0];

        $root.on('keydown', function (event) {
            var native = event.originalEvent || event;
            var name = native.key;
            var node = event.target;
            if (!GRID_KEYS[name] || native.altKey || native.metaKey || native.shiftKey) { return; }
            if (native.ctrlKey && name !== 'Home' && name !== 'End') { return; }
            var table = isControl(node) ? gridOf(node) : null;
            if (!table || !root.contains(table)) { return; }
            var pos = positionOf(table, node);
            if (!pos || pos.stop < 0) { return; }
            event.preventDefault();   // at an edge too: the page must not scroll
            var to = gridTarget(gridAccessor(table), pos, { key: name, ctrl: !!native.ctrlKey });
            var next = controlAt(table, to);
            if (!next) { return; }
            setStop(table, next);
            gridFocus.inside = true;
            gridFocus.last = next;
            focusControl(next);
        });
        $root.on('focusin', function (event) {
            var node = event.target;
            var table = isControl(node) ? gridOf(node) : null;
            if (table && root.contains(table) && positionOf(table, node)) {
                setStop(table, node);
                gridFocus.inside = true;
                gridFocus.last = node;
                // Tab (or Shift+Tab) back into the grid lands on the box last held, which the
                // grid's own scrolling may since have put under the sticky header row or role
                // column: a browser only brings a focused element inside the scroll box, so it
                // would stay hidden (WCAG 2.4.11). Not on a click: scrolling between mousedown and
                // mouseup would move the box out from under the pointer and lose the click.
                if (!gridFocus.pointer) { reveal(node); }
            } else {
                gridFocus.inside = false;
                gridFocus.last = null;
            }
        });
        // A click on bare page, or on a button a browser does not focus on click, is the person
        // leaving the grid: a later redraw must not take them back. (Not focusout: a browser sends
        // that, with nothing as the next target, just before it removes a focused element in a
        // redraw, which is exactly when focus has to be put back.)
        $(root.ownerDocument).on('mousedown', function (event) {
            var node = event.target;
            // The focus a click gives is moved before this turn ends; anything later is not it.
            gridFocus.pointer = true;
            setTimeout(function () { gridFocus.pointer = false; }, 0);
            if (!(isControl(node) && gridOf(node))) {
                gridFocus.inside = false;
                gridFocus.last = null;
            }
        });
        $root.on('change', function (event) {
            var table = gridOf(event.target);
            if (table && root.contains(table)) { ensureStop(table); }
        });
    }

    // ---------------------------------------------------------------- name forms
    //
    // The inline form New role and New index share: a heading, a help line, a name field, optional
    // extra controls, Stage and Cancel, and a live note under the field that says why the name will
    // not do. What a name must look like, and what staging does, stay with each page; this only
    // draws the form and the note. ``cls`` is the page's class prefix ("ea-new-role", "ea-new-index"),
    // so each page keeps its own selectors and its own styles.

    var nameFormSeq = 0;

    // The first free "<source>_copy", "<source>_copy_2", ... of at most ``max`` characters; the
    // source is cut so the suffix fits. ``isTaken(name)`` says whether a name is in use.
    function copyName(source, max, isTaken) {
        var n = 1;
        for (;;) {
            var suffix = n === 1 ? '_copy' : '_copy_' + n;
            var name = source.slice(0, max - suffix.length) + suffix;
            if (!isTaken(name)) { return name; }
            n += 1;
        }
    }

    // opts: cls, heading, help, label (the name field's), name (its text), stageLabel, extra (jQuery
    // nodes put between the field and the buttons), onInput(text), onStage(), onCancel(). Enter
    // stages and Escape cancels. The caller draws the box into the page, then calls nameFormNote.
    function nameForm(opts) {
        nameFormSeq += 1;
        var cls = opts.cls;
        var $box = el('div', cls).attr({ role: 'group', 'aria-label': opts.heading });
        $box.append(el('h3', cls + '-title', opts.heading));
        $box.append(el('p', cls + '-help', opts.help));
        var inputId = cls + '-name-' + nameFormSeq;
        var $input = el('input', cls + '-name').attr({
            type: 'text', id: inputId, spellcheck: 'false', autocomplete: 'off'
        }).val(opts.name).on('input', function () {
            opts.onInput($(this).val());
        }).on('keydown', function (event) {
            // key names the key in current browsers; which is the older way and what jQuery fills in.
            if (event.key === 'Enter' || event.which === 13) {
                event.preventDefault();
                opts.onStage();
            } else if (event.key === 'Escape' || event.which === 27) {
                opts.onCancel();
            }
        });
        var $row = el('div', cls + '-row')
            .append(el('label', 'ea-label', opts.label).attr('for', inputId))
            .append($input);
        $.each(opts.extra || [], function (i, $node) { $row.append($node); });
        $row.append(el('button', 'btn btn-primary ' + cls + '-stage', opts.stageLabel)
            .attr('type', 'button').on('click', opts.onStage));
        $row.append(el('button', 'btn ' + cls + '-cancel', 'Cancel').attr('type', 'button')
            .on('click', opts.onCancel));
        return $box.append($row);
    }

    // The note under the name field, created when there is something to say and updated in place
    // while the person keeps typing; the field is marked invalid and points at it. Stage is disabled
    // while the name will not do, and its title says why (even before anything is typed).
    // check: {valid, message}; opts: busy, validTitle, emptyTitle.
    function nameFormNote($root, cls, check, opts) {
        var $box = $root.find('.' + cls);
        var $input = $box.find('.' + cls + '-name');
        var $note = $box.find('.' + cls + '-note');
        $box.find('.' + cls + '-stage').prop('disabled', !!opts.busy || !check.valid)
            .attr('title', check.valid ? opts.validTitle : (check.message || opts.emptyTitle));
        if (!check.message) {
            $input.removeAttr('aria-invalid aria-describedby');
            $note.remove();
            return;
        }
        if (!$note.length) {
            $note = el('div', cls + '-note').attr({ role: 'alert', id: cls + '-note-' + nameFormSeq });
            $box.find('.' + cls + '-row').after($note);
        }
        $note.text(check.message);
        $input.attr({ 'aria-invalid': 'true', 'aria-describedby': $note.attr('id') });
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
        preferredTheme: preferredTheme,
        matchSplunkTheme: matchSplunkTheme,
        DEFAULT_VIEW: DEFAULT_VIEW,
        themedHref: themedHref,
        carryTheme: carryTheme,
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
        explainCell: explainCell,
        reasonLine: reasonLine,
        clearReason: clearReason,
        watchCellReasons: watchCellReasons,
        updateLineBox: updateLineBox,
        refreshSelectBoxes: refreshSelectBoxes,
        lineChanged: lineChanged,
        plural: plural,
        readFailed: readFailed,
        selectionStats: selectionStats,
        targetCount: targetCount,
        setSelectAllBox: setSelectAllBox,
        copyLabel: copyLabel,
        showCopyButton: showCopyButton,
        copyCell: copyCell,
        copyOutcome: copyOutcome,
        afterPress: afterPress,
        csvCell: csvCell,
        csvText: csvText,
        quoted: quoted,
        quotedList: quotedList,
        orList: orList,
        pad: pad,
        copyName: copyName,
        nameForm: nameForm,
        nameFormNote: nameFormNote,
        keySample: keySample,
        keyCheckbox: keyCheckbox,
        keyList: keyList,
        helpDisclosure: helpDisclosure,
        colGroup: colGroup,
        columnHighlight: columnHighlight,
        gridTarget: gridTarget,
        gridTargetIn: gridTargetIn,
        gridKeys: gridKeys,
        gridReady: gridReady,
        REVIEW_CUT: REVIEW_CUT,
        reviewIsLong: reviewIsLong,
        reviewValueText: reviewValueText,
        reviewGroups: reviewGroups,
        reviewPanel: reviewPanel,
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
        settingProblem: settingProblem,
        globMatch: globMatch,
        effectiveAccess: effectiveAccess,
        byCodePoint: byCodePoint,
        importedSetting: importedSetting
    };
});
