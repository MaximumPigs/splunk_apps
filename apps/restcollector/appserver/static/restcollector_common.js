/*
 * REST API Collector - helpers shared by the Inputs and Configuration pages.
 *
 * The dashboards list this file first in their script= attribute, and each page script then asks
 * for the module by id ('restcollector_common'). It is not loaded through a RequireJS path on
 * purpose: only script= files carry the app's [install] build in their URL, so only they are
 * refreshed when the build number is bumped.
 *
 * Every value inserted into a page goes in with text(), val() or attr(), never as HTML, so a
 * collector or account name with markup in it cannot run script in an administrator's session.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
define('restcollector_common', ['jquery', 'splunk.util'], function ($, splunkUtil) {
    'use strict';

    // The signed-in user's saved preferences (theme), through Splunk Web's proxy.
    var PREFS_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/servicesNS/'
        + encodeURIComponent(splunkUtil.getConfigValue('USERNAME'))
        + '/user-prefs/data/user-prefs/general');
    var FILTER_PAUSE_MS = 250;

    // ---------------------------------------------------------------- theme
    //
    // Classic dashboards do not follow the user's theme preference on their own: the page reads
    // the preference first (start; preferredTheme says what it asks for) and reloads once with
    // ?theme= when Splunk drew the other theme (matchSplunkTheme), before any data is fetched.
    // The palette then follows what Splunk drew, measured from the background behind the panel
    // (applyTheme). Links between the app's pages carry ?theme=, so moving between them needs no
    // reload (carryTheme).

    // Relative luminance of an "rgb(...)"/"rgba(...)" colour, or null when it is transparent or
    // unreadable.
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
            // A malformed escape is a value nobody meant: treat it as absent.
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

    // When the preference is light or dark and Splunk drew the other one, reload once with
    // ?theme=<preference>. Returns true when a reload is under way. Loop guard: when the URL
    // already asks for the preferred theme, never reload again, whatever the page looks like.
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
    // Splunk adds an app's stylesheet and scripts only after it has painted its own light page,
    // so a page cannot hide that first screen. What does work is a URL that already says the
    // theme: a page opened with ?theme= is drawn that way from the start. So once the preference
    // is known, the links between the app's own pages carry it.
    var APP_ROOT = splunkUtil.make_url('/app/restcollector');
    // The nav's default view (default/data/ui/nav/default.xml, tied to it by a test). The app
    // home redirects without the query string, so a link to it points at this view instead.
    var DEFAULT_VIEW = 'inputs';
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
        var next = themedHref(anchor.getAttribute('href'), theme, window.location.href);
        if (next !== null) { anchor.setAttribute('href', next); }
    }

    // Puts ?theme=<theme> on every link to one of the app's pages, now and when a link is used
    // (Splunk redraws its app bar, and the page draws links of its own later). The listeners
    // are in the capture phase because the app bar's own handlers may stop the click, and they
    // never cancel anything. mouseover, focusin and mousedown come before a middle click, a
    // context-menu "open in a new tab" and a keyboard Enter. start() calls this once per page.
    // With no theme wanted (null), themedHref leaves every link as it is.
    function carryTheme(theme) {
        var links = document.querySelectorAll('a[href]');
        var i;
        for (i = 0; i < links.length; i += 1) { carryOn(links[i], theme); }
        var onUse = function (event) {
            // An event page code dispatches at the document itself has a target without closest().
            var anchor = event.target.closest ? event.target.closest('a[href]') : null;
            if (anchor) { carryOn(anchor, theme); }
        };
        ['mouseover', 'focusin', 'mousedown', 'click'].forEach(function (type) {
            document.addEventListener(type, onUse, true);
        });
    }

    function applyTheme($root) {
        $root.toggleClass('rc-dark', splunkIsDark($root));
    }

    // Reads the theme preference first and reloads in that theme *before* any data is fetched,
    // so the data is loaded once, not once per theme; then the app's links carry the theme. A
    // preference that cannot be read is not an error: the page stays in the theme Splunk drew,
    // leaves the links alone and loads its data. begin() is what the page does first (draw
    // "Loading..."), load() fetches the page's data.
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

    // ---------------------------------------------------------------- requests

    // The page's endpoints are under /services/restcollector/, reached through Splunk Web's
    // proxy (default/web.conf exposes them). Nothing changes state on GET; a POST carries the
    // CSRF token Splunk Web requires.
    function request(method, path, body, timeoutMs) {
        var options = {
            url: splunkUtil.make_url('/splunkd/__raw/services/restcollector/' + path),
            type: method,
            dataType: 'json',
            cache: false,
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        };
        if (timeoutMs) { options.timeout = timeoutMs; }
        if (method === 'GET') {
            options.data = { output_mode: 'json' };
        } else {
            options.url += '?output_mode=json';
            options.contentType = 'application/json';
            options.data = JSON.stringify(body);
            options.headers['X-Splunk-Form-Key'] = splunkUtil.getFormKey();
        }
        return $.ajax(options);
    }

    // What to tell the person about a failed request: the endpoint's own sentence when it sent
    // one, else what the status means.
    function errorText(xhr) {
        var body = xhr && xhr.responseJSON;
        if (body && body.messages && body.messages.length && body.messages[0].text) {
            return body.messages[0].text;
        }
        if (xhr && xhr.status === 404) {
            return 'The REST API Collector endpoint was not found. Splunk must be restarted once ' +
                'after the app is installed or upgraded before the endpoint is registered.';
        }
        if (xhr && xhr.status === 401) {
            return 'Your Splunk session has ended. Reload the page and sign in again.';
        }
        if (xhr && xhr.status) {
            return 'Request failed with HTTP ' + xhr.status + '.';
        }
        return 'Could not reach Splunk.';
    }

    // ---------------------------------------------------------------- elements

    function el(tag, className, text) {
        var $node = $(document.createElement(tag));
        if (className) { $node.addClass(className); }
        if (text !== undefined && text !== null) { $node.text(text); }
        return $node;
    }

    // Put `text` in `$cell` as text nodes, with a line-break hint (<wbr>) after each run of _ - . : / @ so
    // a name too long for its column wraps between its parts, not in the middle of a word. The hints
    // add no characters: the cell's text is still exactly `text`. Built from nodes, never markup.
    function breakableText($cell, text) {
        if (text === undefined || text === null) { return $cell; }
        var parts = String(text).match(/[^_\-.:\/@]*[_\-.:\/@]+|[^_\-.:\/@]+/g) || [];
        var node = $cell[0];
        parts.forEach(function (part, index) {
            node.appendChild(document.createTextNode(part));
            if (index < parts.length - 1) { node.appendChild(document.createElement('wbr')); }
        });
        return $cell;
    }

    function hasOwn(map, name) {
        return Object.prototype.hasOwnProperty.call(map, name);
    }

    // A button that does one thing: its words are the label, and `label` (when given) is what a
    // screen reader hears, naming the thing it acts on.
    function button(className, text, label, fid) {
        var $button = el('button', 'rc-button ' + className, text).attr('type', 'button');
        if (label) { $button.attr('aria-label', label); }
        if (fid) { $button.attr('data-fid', fid); }
        return $button;
    }

    // Focus the control with this data-fid under $scope. Compared in code, not in a selector, so a
    // name with quotes in it cannot break the lookup.
    function focusFid($scope, fid) {
        if (!fid) { return false; }
        var found = null;
        $scope.find('[data-fid]').each(function () {
            if (found === null && $(this).attr('data-fid') === fid) { found = this; }
        });
        if (!found) { return false; }
        $(found).focus();
        return true;
    }

    function activeFid($root) {
        var active = document.activeElement;
        if (!active || !$root[0] || !$root[0].contains(active)) { return null; }
        var fid = $(active).attr('data-fid');
        return fid === undefined ? null : fid;
    }

    // A whole number with thousands separators (12,345), as Splunk Web shows counts.
    function grouped(count) {
        return String(count).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    }

    function pluralise(count, one, many) {
        return grouped(count) + ' ' + (count === 1 ? one : many || one + 's');
    }

    function pad(number) {
        return (number < 10 ? '0' : '') + number;
    }

    // ---------------------------------------------------------------- live regions

    // A status line and an alert, created once and never redrawn, so a screen reader announces
    // each change. The alert can carry a Retry button. Both are outside the part of the page a
    // redraw replaces.
    function liveRegions($root) {
        var $live = el('div', 'rc-live');
        var $status = el('div', 'rc-status').attr('role', 'status');
        var $alert = el('div', 'rc-alert').attr('role', 'alert');
        var $alertText = el('span', 'rc-alert-text');
        var $retry = button('rc-retry', 'Retry').attr('hidden', 'hidden');
        var retry = null;
        $alert.append($alertText, $retry);
        $live.append($status, $alert);
        $root.append($live);
        $retry.on('click', function () {
            var again = retry;
            if (again) { again(); }
        });
        var api = {
            status: function (text) {
                $status.text(text || '');
                $status.toggleClass('rc-on', !!text);
            },
            alert: function (text, onRetry) {
                $alertText.text(text || '');
                $alert.toggleClass('rc-on', !!text);
                retry = text && onRetry ? onRetry : null;
                if (retry) { $retry.removeAttr('hidden'); } else { $retry.attr('hidden', 'hidden'); }
            },
            clear: function () {
                api.status('');
                api.alert('');
            }
        };
        return api;
    }

    // ---------------------------------------------------------------- words

    // "Every 5 minutes": the schedule as a person says it. The seconds go in the title.
    function intervalText(seconds) {
        if (typeof seconds !== 'number' || !isFinite(seconds) || seconds < 1) { return 'Default'; }
        var units = [[86400, 'day'], [3600, 'hour'], [60, 'minute']];
        var i;
        for (i = 0; i < units.length; i += 1) {
            if (seconds % units[i][0] === 0) {
                var count = seconds / units[i][0];
                return count === 1 ? 'Every ' + units[i][1] : 'Every ' + count + ' ' + units[i][1] + 's';
            }
        }
        return seconds === 1 ? 'Every second' : 'Every ' + seconds + ' seconds';
    }

    function absoluteTime(epochSeconds) {
        var when = new Date(epochSeconds * 1000);
        if (isNaN(when.getTime())) { return ''; }
        return when.getFullYear() + '-' + pad(when.getMonth() + 1) + '-' + pad(when.getDate()) + ' ' +
            pad(when.getHours()) + ':' + pad(when.getMinutes()) + ':' + pad(when.getSeconds());
    }

    function relativeTime(epochSeconds, nowMs) {
        var ago = Math.round((nowMs - epochSeconds * 1000) / 1000);
        if (!isFinite(ago) || ago < 0) { return absoluteTime(epochSeconds); }
        if (ago < 60) { return 'Less than a minute ago'; }
        var minutes = Math.floor(ago / 60);
        if (minutes < 60) { return pluralise(minutes, 'minute') + ' ago'; }
        var hours = Math.floor(minutes / 60);
        if (hours < 48) { return pluralise(hours, 'hour') + ' ago'; }
        return pluralise(Math.floor(hours / 24), 'day') + ' ago';
    }

    // The last run's outcome in words (the colour only repeats it): {text, ok}. A run that succeeded
    // also has `warning`: why it may have left pages uncollected, nothing when it did not.
    function lastResult(run) {
        if (!run) { return { text: 'Not run yet', ok: null }; }
        if (run.ok) {
            var text = 'Succeeded';
            if (typeof run.records === 'number') {
                text = pluralise(run.records, 'record');
                if (typeof run.pages === 'number') { text += ', ' + pluralise(run.pages, 'page'); }
            }
            return { text: text, ok: true, warning: run.message };
        }
        return { text: run.message ? 'Failed: ' + run.message : 'Failed', ok: false };
    }

    // Runs `fn` once, `FILTER_PAUSE_MS` after the last call.
    function debounced(fn) {
        var timer = null;
        return function () {
            if (timer !== null) { window.clearTimeout(timer); }
            timer = window.setTimeout(function () {
                timer = null;
                fn();
            }, FILTER_PAUSE_MS);
        };
    }

    return {
        luminance: luminance,
        splunkIsDark: splunkIsDark,
        urlParam: urlParam,
        preferredTheme: preferredTheme,
        themedHref: themedHref,
        DEFAULT_VIEW: DEFAULT_VIEW,
        matchSplunkTheme: matchSplunkTheme,
        applyTheme: applyTheme,
        start: start,
        request: request,
        errorText: errorText,
        el: el,
        breakableText: breakableText,
        hasOwn: hasOwn,
        button: button,
        focusFid: focusFid,
        activeFid: activeFid,
        pluralise: pluralise,
        liveRegions: liveRegions,
        intervalText: intervalText,
        absoluteTime: absoluteTime,
        relativeTime: relativeTime,
        lastResult: lastResult,
        debounced: debounced
    };
});
