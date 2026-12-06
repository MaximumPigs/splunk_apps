/*
 * Easy Admin - role management page.
 *
 * Renders the role model returned by the app's REST endpoint as tabs:
 *
 *   matrix tabs    a grid of checkboxes, roles down the side and items
 *                  (indexes, capabilities, roles) across the top
 *   settings tabs  a grid of fields, roles down the side and settings across
 *
 * It tracks every cell the user has changed, on every tab, and submits all of
 * them in one request.
 *
 * Rendering only: what a cell means, validation and the writes themselves all
 * live server-side in bin/easyadmin_core.py, where they are unit tested.
 *
 * Every name and value shown here comes from the server and is inserted with
 * text(), val() or attr(), never as HTML, so a role, index or setting with
 * markup in it cannot inject script into an administrator's session.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
require([
    'jquery',
    'splunk.util',
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil) {
    'use strict';

    // Splunk Web's proxy to splunkd; default/web.conf exposes this endpoint.
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/roles');
    // The signed-in user's saved preferences (theme), through Splunk Web's proxy.
    var PREFS_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/servicesNS/'
        + encodeURIComponent(splunkUtil.getConfigValue('USERNAME'))
        + '/user-prefs/data/user-prefs/general');
    // Joins role, field and item into one key. NUL cannot occur in any of them.
    var SEP = '\u0000';

    var $root = $('#easyadmin-roles');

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
    function splunkIsDark() {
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
    // preference (from the app's endpoint) is light or dark and Splunk drew
    // the other one, reload once with ?theme=<preference>. Returns true when
    // a reload is under way.
    //
    // Loop guard: if the URL already asks for the preferred theme, never
    // reload again, even if the page still looks wrong.
    function matchSplunkTheme(preference) {
        if (preference !== 'light' && preference !== 'dark') { return false; }
        if (urlParam('theme') === preference) { return false; }
        if (splunkIsDark() === (preference === 'dark')) { return false; }
        var search = window.location.search.replace(/([?&])theme=[^&#]*&?/, '$1').replace(/[?&]$/, '');
        search += (search ? '&' : '?') + 'theme=' + encodeURIComponent(preference);
        window.location.replace(window.location.pathname + search + window.location.hash);
        return true;
    }

    function applyTheme() {
        $root.toggleClass('ea-dark', splunkIsDark());
    }

    var state = {
        data: null,          // last model from the server
        tabId: null,         // the tab on show
        fieldByTab: {},      // matrix tab id -> the attribute it is showing
        filterByTab: {},     // matrix tab id -> column filter text the grid shows
        filterDraftByTab: {},// matrix tab id -> what its Filter columns field holds
        roleFilter: '',      // role filter text the grid shows (every tab)
        roleFilterDraft: '', // what the Filter roles field holds
        hideInternal: true,      // Hide internal indexes (page-wide, not remembered)
        hideEmptyRows: false,    // Hide rows with no ticks
        hideEmptyColumns: false, // Hide columns with no ticks
        grid: null,              // what the matrix on show was drawn with (see shownGrid)
        extraColumns: {},    // matrix tab id -> names typed in by the user
        matrixPending: newMap(),   // role+field+item -> true (grant) / false (revoke)
        settingsPending: newMap(), // role+field -> {value, previous}
        explicit: newMap(),  // role+field+item -> true for entries listed on the role
        exportInheritance: true,   // CSV: mark inherited cells and add (imported) columns
        busy: false,
        message: null        // {kind: 'error' | 'success' | 'info', lines: [..]}
    };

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

    function pendingCount() {
        return size(state.matrixPending) + size(state.settingsPending);
    }

    function listsColumn(tab, name) {
        var found = false;
        $.each(tab.columns, function (i, column) {
            if (column.name === name) { found = true; }
        });
        return found;
    }

    // Columns typed in by the user that no role has on the server yet: staged
    // changes of their own, counted from the model so the count cannot drift.
    function addedColumnCount() {
        var count = 0;
        if (!state.data) { return 0; }
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type !== 'matrix') { return; }
            $.each(state.extraColumns[tab.id] || [], function (j, name) {
                if (!listsColumn(tab, name)) { count += 1; }
            });
        });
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

    function currentTab() {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.id === state.tabId) { found = tab; }
        });
        return found;
    }

    // Lists are compared as sets: splunkd stores them sorted, not as written.
    function sameList(a, b) {
        if (a.length !== b.length) { return false; }
        var seen = newMap();
        $.each(a, function (i, item) { seen[item] = true; });
        for (var i = 0; i < b.length; i += 1) {
            if (!seen[b[i]]) { return false; }
        }
        return true;
    }

    function parseList(text) {
        var items = [];
        $.each(String(text).split(','), function (i, part) {
            part = $.trim(part);
            if (part && $.inArray(part, items) === -1) { items.push(part); }
        });
        return items;
    }

    // ---------------------------------------------------------------- data

    function indexExplicit(data) {
        var map = newMap();
        $.each(data.tabs, function (i, tab) {
            if (tab.type !== 'matrix') { return; }
            $.each(tab.cells, function (role, fields) {
                $.each(fields, function (field, cell) {
                    $.each(cell.explicit, function (k, item) {
                        map[key(role, field, item)] = true;
                    });
                });
            });
        });
        return map;
    }

    function settingValue(role, field) {
        var found = null;
        $.each(state.data.tabs, function (i, tab) {
            if (tab.type === 'settings' && tab.values[role] && tab.values[role][field]) {
                found = tab.values[role][field].value;
            }
        });
        return found;
    }

    // Reads the theme preference from the user's own user-prefs through Splunk
    // Web's proxy (the same splunkd endpoint the app's server side reads, with
    // the same token), and reloads in that theme *before* the model is
    // fetched, so the data is loaded once, not once per theme. A preference
    // that cannot be read is not an error: the page stays in the theme Splunk
    // drew and loads its data.
    function start() {
        state.busy = true;
        render();
        $.ajax({
            url: PREFS_ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false,
            timeout: 5000
        }).done(function (prefs) {
            var entry = prefs && prefs.entry && prefs.entry[0];
            if (matchSplunkTheme(entry && entry.content ? entry.content.theme : null)) {
                return;  // reloading in the right theme; no data is loaded yet
            }
            load();
        }).fail(function () {
            load();
        });
    }

    function load() {
        state.busy = true;
        render();
        $.ajax({
            url: ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false
        }).done(function (data) {
            state.data = data;
            state.explicit = indexExplicit(data);
            if (!state.tabId && data.tabs.length) {
                state.tabId = data.tabs[0].id;
            }
            $.each(data.tabs, function (i, tab) {
                if (tab.type === 'matrix' && !state.fieldByTab[tab.id]) {
                    state.fieldByTab[tab.id] = tab.fields[0].name;
                }
            });
            // A column the server now lists (a save gave it to a role) is an
            // ordinary column, not an added one: forget it, or it would come
            // back as "added here" when its last tick is removed.
            $.each(data.tabs, function (i, tab) {
                if (tab.type !== 'matrix' || !state.extraColumns[tab.id]) { return; }
                state.extraColumns[tab.id] = $.grep(state.extraColumns[tab.id], function (name) {
                    return !listsColumn(tab, name);
                });
            });
            // A pending change the server state now already satisfies is no
            // longer a change (someone else made it, or the save applied it).
            var name;
            for (name in state.matrixPending) {
                if (state.matrixPending[name] === (state.explicit[name] === true)) {
                    delete state.matrixPending[name];
                }
            }
            for (name in state.settingsPending) {
                var parts = name.split(SEP);
                var now = settingValue(parts[0], parts[1]);
                var wanted = state.settingsPending[name].value;
                if (now !== null && ($.isArray(now) ? sameList(now, wanted) : now === wanted)) {
                    delete state.settingsPending[name];
                }
            }
        }).fail(function (xhr) {
            state.message = { kind: 'error', lines: [errorText(xhr)] };
        }).always(function () {
            state.busy = false;
            render();
        });
    }

    function collectChanges() {
        var changes = [];
        var name;
        var parts;
        for (name in state.matrixPending) {
            parts = name.split(SEP);
            changes.push({ role: parts[0], field: parts[1], item: parts[2],
                grant: state.matrixPending[name] });
        }
        for (name in state.settingsPending) {
            parts = name.split(SEP);
            changes.push({ role: parts[0], field: parts[1],
                value: state.settingsPending[name].value,
                previous: state.settingsPending[name].previous });
        }
        return changes;
    }

    function save() {
        var changes = collectChanges();
        if (!changes.length) { return; }

        var roles = newMap();
        $.each(changes, function (i, change) { roles[change.role] = true; });
        var own = $.grep(state.data.user_roles || [], function (role) { return roles[role]; });

        // Role edits take effect immediately for every user holding the role,
        // so make the size of the submit explicit before it happens. Editing a
        // role you hold yourself can remove your own access, so say so.
        var prompt = 'Apply ' + changes.length + ' change(s) to ' + size(roles) + ' role(s)?';
        if (own.length) {
            prompt += '\n\nThis changes role(s) you hold yourself (' + own.join(', ') +
                '). Removing capabilities from them can lock you out of this page.';
        }
        if (!window.confirm(prompt)) {
            return;
        }

        state.busy = true;
        state.message = null;
        render();
        $.ajax({
            url: ENDPOINT + '?output_mode=json',
            type: 'POST',
            contentType: 'application/json',
            data: JSON.stringify({ changes: changes }),
            dataType: 'json',
            // Splunk Web rejects a state-changing request without its CSRF token.
            headers: {
                'X-Splunk-Form-Key': splunkUtil.getFormKey(),
                'X-Requested-With': 'XMLHttpRequest'
            }
        }).done(function (body) {
            var failed = newMap();
            var lines = [];
            $.each(body.results || [], function (i, result) {
                if (result.status === 'error') {
                    failed[result.role] = true;
                    lines.push(result.role + ': ' + result.message);
                }
            });
            // Keep the edits for roles that failed, so they can be retried or
            // corrected; everything else has been applied.
            $.each([state.matrixPending, state.settingsPending], function (i, map) {
                var pendingName;
                for (pendingName in map) {
                    if (!failed[pendingName.split(SEP)[0]]) {
                        delete map[pendingName];
                    }
                }
            });
            if (body.failed) {
                lines.unshift('Updated ' + body.updated + ' role(s); ' + body.failed +
                    ' could not be updated and still show as unsaved:');
                state.message = { kind: 'error', lines: lines };
            } else {
                state.message = { kind: 'success', lines: ['Updated ' + body.updated + ' role(s).'] };
            }
            load();
        }).fail(function (xhr) {
            state.busy = false;
            state.message = { kind: 'error', lines: ['Nothing was saved. ' + errorText(xhr)] };
            render();
        });
    }

    // -------------------------------------------------------------- render

    var KIND_LABELS = {
        wildcard: 'wildcard',
        unknown: 'not known here',
        added: 'added here'
    };

    function updateSaveButtons() {
        var count = pendingCount();
        $root.find('.ea-save').prop('disabled', state.busy || !count)
            .text(count ? 'Save ' + count + ' change(s)' : 'Save changes');
        $root.find('.ea-discard').prop('disabled', state.busy || !(count || addedColumnCount()));
    }

    function renderTabs() {
        var $tabs = el('div', 'ea-tabs').attr('role', 'tablist');
        $.each(state.data.tabs, function (i, tab) {
            var count = 0;
            var name;
            var fields = newMap();
            $.each(tab.fields, function (j, field) { fields[field.name] = true; });
            $.each([state.matrixPending, state.settingsPending], function (j, map) {
                for (name in map) {
                    if (fields[name.split(SEP)[1]]) { count += 1; }
                }
            });
            var $tab = el('button', 'ea-tab', tab.label).attr({
                type: 'button', role: 'tab', 'aria-selected': tab.id === state.tabId ? 'true' : 'false'
            }).toggleClass('ea-tab-active', tab.id === state.tabId).on('click', function () {
                state.tabId = tab.id;
                render();
            });
            if (count) { $tab.append(el('span', 'ea-tab-count', String(count))); }
            $tabs.append($tab);
        });
        return $tabs;
    }

    function renderToolbar(tab) {
        var $bar = el('div', 'ea-toolbar');
        var canEdit = state.data.can_edit;

        if (tab.type === 'matrix') {
            if (tab.fields.length > 1) {
                var $field = el('select', 'ea-field').attr('aria-label', 'Attribute');
                $.each(tab.fields, function (i, field) {
                    $field.append(el('option', null, field.label + ' (' + field.name + ')')
                        .attr('value', field.name));
                });
                $field.val(state.fieldByTab[tab.id]).on('change', function () {
                    state.fieldByTab[tab.id] = $(this).val();
                    render();
                });
                $bar.append(el('label', 'ea-label', 'Show ')).append($field);
            } else {
                $bar.append(el('span', 'ea-label', tab.fields[0].label + ' (' + tab.fields[0].name + ')'));
            }
        }

        var $roleFilter = el('input', 'ea-role-filter')
            .attr({
                type: 'text', placeholder: 'Filter roles', 'aria-label': 'Filter roles',
                title: 'Shows only the roles whose name contains the text, on every tab'
            })
            .val(state.roleFilterDraft)
            .on('input', function () {
                state.roleFilterDraft = $(this).val();
                filterSoon();
            });
        $bar.append($roleFilter);

        if (tab.type === 'matrix') {
            var $filter = el('input', 'ea-filter ea-column-filter')
                .attr({
                    type: 'text', placeholder: 'Filter columns', 'aria-label': 'Filter columns',
                    title: 'Shows only the columns whose name contains the text, on this tab'
                })
                .val(state.filterDraftByTab[tab.id] || '')
                .on('input', function () {
                    // Indexes can have hundreds of columns: wait for a pause, as Filter roles does.
                    state.filterDraftByTab[tab.id] = $(this).val();
                    filterSoon();
                });
            $bar.append($filter);
        }

        if (canEdit && tab.type === 'matrix') {
            var $add = el('input', 'ea-add')
                .attr({ type: 'text', placeholder: 'Add a column by name', 'aria-label': 'Add a column by name' });
            var addColumn = function () {
                var name = $.trim($add.val());
                var extra = state.extraColumns[tab.id] = state.extraColumns[tab.id] || [];
                if (name && $.inArray(name, extra) === -1 && !listsColumn(tab, name)) { extra.push(name); }
                $add.val('');
                renderBody(tab);
                updateSaveButtons();
            };
            $add.on('keydown', function (event) {
                if (event.which === 13) { addColumn(); }
            });
            $bar.append($add).append(el('button', 'btn', 'Add column').on('click', addColumn));
        }

        var $actions = el('span', 'ea-actions');
        // Export reads only saved data and changes nothing, so a read-only
        // user gets it too.
        $actions.append(el('input', 'ea-export-inherit').attr({ type: 'checkbox', id: 'ea-export-inherit' })
            .prop('checked', state.exportInheritance).on('change', function () {
                state.exportInheritance = this.checked;
            }));
        $actions.append(el('label', 'ea-export-inherit-label', 'Show inheritance in CSV')
            .attr('for', 'ea-export-inherit'));
        $actions.append(el('button', 'btn ea-export', 'Export CSV')
            .attr('type', 'button')
            .attr('title', 'Saved values of the roles and columns shown, as a CSV file')
            .on('click', function () { exportCsv(currentTab()); }));
        $actions.append(el('button', 'btn', 'Reload').prop('disabled', state.busy).on('click', function () {
            state.message = null;
            load();
        }));
        if (canEdit) {
            $actions.append(el('button', 'btn ea-discard', 'Discard changes').on('click', function () {
                state.matrixPending = newMap();
                state.settingsPending = newMap();
                state.extraColumns = {};
                state.message = null;
                render();
            }));
            $actions.append(el('button', 'btn btn-primary ea-save', 'Save changes').on('click', save));
        }
        $bar.append($actions);
        return $bar;
    }

    function renderMessage() {
        // role=status and role=alert make a screen reader announce the outcome of
        // a save, an error, and the read-only notice.
        var $box = el('div', 'ea-messages').attr({ role: 'status', 'aria-live': 'polite' });
        if (state.busy) {
            $box.append(el('div', 'ea-message ea-info', 'Working...'));
        }
        if (state.message) {
            var $message = el('div', 'ea-message ea-' + state.message.kind);
            if (state.message.kind === 'error') { $message.attr('role', 'alert'); }
            $.each(state.message.lines, function (i, line) {
                $message.append(el('div', null, line));
            });
            $box.append($message);
        }
        if (state.data && !state.data.can_edit) {
            $box.append(el('div', 'ea-message ea-info',
                'Read-only: your account does not hold the edit_roles or edit_roles_grantable capability.'));
        }
        return $box;
    }

    // withBox: a checkbox tab's row header gets the tick-all box; the settings
    // tabs have no cells to tick. The name sits in its own span so the header's
    // text stays exactly the role name.
    function roleHeader(role, withBox) {
        var $name = el('th', 'ea-role').attr('scope', 'row');
        if (withBox) {
            $name.append(el('input', 'ea-select-row').attr({
                type: 'checkbox',
                'aria-label': 'Tick or untick every column shown for ' + role.name,
                title: 'Tick or untick every column shown for ' + role.name
            }));
        }
        $name.append(el('span', 'ea-role-name', role.name));
        if (role.imported_roles.length) {
            $name.attr('title', role.name + ' inherits from: ' + role.imported_roles.join(', '));
        }
        return $name;
    }

    function visibleColumns(tab) {
        var columns = tab.columns.slice();
        var known = newMap();
        $.each(columns, function (i, column) { known[column.name] = true; });
        $.each(state.extraColumns[tab.id] || [], function (i, name) {
            if (!known[name]) {
                columns.push({ name: name, kind: 'added', internal: false, disabled: false });
            }
        });
        var needle = (state.filterByTab[tab.id] || '').toLowerCase();
        if (!needle) { return columns; }
        return $.grep(columns, function (column) {
            return column.name.toLowerCase().indexOf(needle) !== -1;
        });
    }

    // The roles the grid shows: every role whose name contains the role filter.
    function visibleRoles() {
        var needle = state.roleFilter.toLowerCase();
        return $.grep(state.data.roles, function (role) {
            return !needle || role.name.toLowerCase().indexOf(needle) !== -1;
        });
    }

    // ------------------------------------------------ hide boxes (matrix tabs)
    //
    // What the grid draws, in this order:
    //   a. the columns the column filter leaves, less internal indexes when
    //      "Hide internal indexes" is ticked (a wildcard such as _* is a grant,
    //      not an index, and a column with an unsaved change stays);
    //   b. the roles the role filter leaves;
    //   c. "Hide rows with no ticks": of (b), the roles with a tick or an
    //      unsaved change among the columns of (a);
    //   d. "Hide columns with no ticks": of (a), the columns with a tick or an
    //      unsaved change among the roles of (b); an added column stays, it
    //      has no ticks by definition.
    // (c) reads (a) and (d) reads (b), so a ticked cell keeps both its row and
    // its column and no second pass is needed. A tick is a box shown ticked
    // (saved or staged); a shaded, inherited cell is not one.

    function cellTicked(role, field, column) {
        var cellKey = key(role, field, column);
        return cellKey in state.matrixPending || state.explicit[cellKey] === true;
    }

    function hasInternal(tab) {
        return $.grep(tab.columns, function (column) { return column.internal; }).length > 0;
    }

    function shownGrid(tab) {
        var field = state.fieldByTab[tab.id];
        var named = visibleColumns(tab);
        var namedRoles = visibleRoles();
        var columns = named;
        var roles = namedRoles;
        var hidden = { internal: 0, rows: 0, columns: 0 };
        var staged = newMap();
        var name;

        if (state.hideInternal) {
            for (name in state.matrixPending) {
                var parts = name.split(SEP);
                if (parts[1] === field) { staged[parts[2]] = true; }
            }
            columns = $.grep(named, function (column) {
                return !(column.internal && column.kind !== 'wildcard' && !staged[column.name]);
            });
            hidden.internal = named.length - columns.length;
        }
        if (state.hideEmptyRows) {
            roles = $.grep(namedRoles, function (role) {
                var i;
                for (i = 0; i < columns.length; i += 1) {
                    if (cellTicked(role.name, field, columns[i].name)) { return true; }
                }
                return false;
            });
            hidden.rows = namedRoles.length - roles.length;
        }
        if (state.hideEmptyColumns) {
            var before = columns.length;
            columns = $.grep(columns, function (column) {
                var i;
                if (column.kind === 'added') { return true; }
                for (i = 0; i < namedRoles.length; i += 1) {
                    if (cellTicked(namedRoles[i].name, field, column.name)) { return true; }
                }
                return false;
            });
            hidden.columns = before - columns.length;
        }
        return { roles: roles, columns: columns, hidden: hidden,
            namedRoles: namedRoles.length, namedColumns: named.length };
    }

    function anyHidden(grid) {
        return !!(grid && (grid.hidden.internal || grid.hidden.rows || grid.hidden.columns));
    }

    // The text under the boxes: what they hid, so a short grid is never a mystery.
    function hiddenNote(grid) {
        var parts = [];
        if (grid.hidden.internal) { parts.push(grid.hidden.internal + ' internal index column(s)'); }
        if (grid.hidden.rows) { parts.push(grid.hidden.rows + ' row(s) with no ticks'); }
        if (grid.hidden.columns) { parts.push(grid.hidden.columns + ' column(s) with no ticks'); }
        return parts.length ? 'Hidden: ' + parts.join(', ') + '.' : '';
    }

    // The ticked boxes, in a fixed order, stamped on the grid's wrap so a test
    // can wait for the redraw a box causes.
    function hideStamp(tab) {
        var on = [];
        if (state.hideInternal && hasInternal(tab)) { on.push('internal'); }
        if (state.hideEmptyRows) { on.push('rows'); }
        if (state.hideEmptyColumns) { on.push('columns'); }
        return on.join(',');
    }

    // "A", "B" or "C": the boxes that are ticked, named the way their labels read.
    function orList(names) {
        if (names.length < 2) { return names.join(''); }
        return names.slice(0, -1).join(', ') + ' or ' + names[names.length - 1];
    }

    // The message when the boxes (not the name filters) left nothing to draw.
    // When no column is left no row has a tick either, so the rows box is named too.
    function emptyByBoxes(tab, grid) {
        var boxes = [];
        if (!grid.columns.length) {
            if (state.hideEmptyColumns) { boxes.push('"Hide columns with no ticks"'); }
            if (state.hideInternal && hasInternal(tab)) { boxes.push('"Hide internal indexes"'); }
            if (state.hideEmptyRows) { boxes.push('"Hide rows with no ticks"'); }
            return 'No column shown has a tick. Untick ' + orList(boxes) + ' to see them.';
        }
        return 'No role shown has a tick. Untick "Hide rows with no ticks" to see them.';
    }

    function renderViewOptions(tab) {
        var $row = el('div', 'ea-view-options');
        var options = [
            { cls: 'ea-hide-empty-rows', prop: 'hideEmptyRows', label: 'Hide rows with no ticks',
                title: 'Hides roles with no tick in the columns shown. A role with an unsaved change stays.' },
            { cls: 'ea-hide-empty-columns', prop: 'hideEmptyColumns', label: 'Hide columns with no ticks',
                title: 'Hides columns with no tick for the roles shown. A column with an unsaved change stays.' }
        ];
        if (hasInternal(tab)) {
            options.push({ cls: 'ea-hide-internal', prop: 'hideInternal', label: 'Hide internal indexes',
                title: 'Hides indexes whose name starts with an underscore. A wildcard such as _* ' +
                    'is not an index and stays. A column with an unsaved change stays.' });
        }
        $.each(options, function (i, option) {
            var $input = el('input', option.cls).attr('type', 'checkbox')
                .prop('checked', state[option.prop]).on('change', function () {
                    state[option.prop] = this.checked;
                    renderBody(tab);
                });
            $row.append(el('label', 'ea-check').attr('title', option.title)
                .append($input).append(el('span', null, option.label)));
        });
        $row.append(el('span', 'ea-hidden-note'));
        return $row;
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

    function renderMatrix(tab, $wrap) {
        var grid = shownGrid(tab);
        state.grid = { tab: tab.id, grid: grid };
        var columns = grid.columns;
        var roles = grid.roles;
        var field = state.fieldByTab[tab.id];
        var canEdit = state.data.can_edit;
        $root.find('.ea-hidden-note').text(hiddenNote(grid));

        if (!grid.namedRoles || !grid.namedColumns) {
            $wrap.append(el('p', 'ea-empty',
                !grid.namedRoles && !grid.namedColumns
                    ? 'No roles match "' + state.roleFilter + '" and no columns match "' + columnFilterText(tab) + '".'
                    : !grid.namedRoles ? 'No roles match "' + state.roleFilter + '".'
                        : 'No columns match "' + columnFilterText(tab) + '".'));
            return;
        }
        if (!roles.length || !columns.length) {
            $wrap.append(el('p', 'ea-empty', emptyByBoxes(tab, grid)));
            return;
        }

        var $table = el('table', 'ea-table');
        var $head = el('tr');
        $head.append(el('th', 'ea-corner', 'Role').attr('scope', 'col'));
        $.each(columns, function (i, column) {
            var $th = el('th', 'ea-column').attr('scope', 'col');
            var $label = el('span', 'ea-column-label');
            // First, before the name: the label is capped in width and clipped, so an x after
            // a long name would be cut off. Inside the label, so the column stays one box wide.
            if (column.kind === 'added' && canEdit) {
                $label.append(el('button', 'ea-discard-one ea-discard-column', '\u00d7')
                    .prop('disabled', state.busy).attr({
                        type: 'button',
                        'data-item': column.name,
                        'aria-label': 'Discard the added column ' + column.name,
                        title: 'Discard this added column and its unsaved ticks'
                    }));
            }
            $label.append(el('span', 'ea-column-name', column.name));
            if (KIND_LABELS[column.kind]) {
                $label.append(el('span', 'ea-badge', KIND_LABELS[column.kind]));
            } else if (column.disabled) {
                $label.append(el('span', 'ea-badge', 'disabled'));
            }
            $th.attr('title', column.name);
            if (column.kind === 'added') { $th.addClass('ea-column-added'); }
            $th.append($label);
            $th.append(el('input', 'ea-select-column').attr({
                type: 'checkbox',
                'data-col-index': String(i),
                'aria-label': 'Tick or untick ' + column.name + ' for every role shown',
                title: 'Tick or untick ' + column.name + ' for every role shown'
            }));
            $head.append($th);
        });
        $table.append(el('thead').append($head));

        // Built detached and attached once: a large grid is tens of thousands
        // of cells, and appending them live reflows on every row.
        var $body = el('tbody');
        $.each(roles, function (j, role) {
            var $tr = el('tr').append(roleHeader(role, true));
            var cell = (tab.cells[role.name] || {})[field] || { explicit: [], effective: {} };
            $.each(columns, function (i, column) {
                var cellKey = key(role.name, field, column.name);
                var explicit = state.explicit[cellKey] === true;
                var checked = cellKey in state.matrixPending ? state.matrixPending[cellKey] : explicit;
                var reason = cell.effective[column.name];
                var $td = el('td', 'ea-cell');
                var $box = el('input').attr({
                    type: 'checkbox',
                    'data-role': role.name,
                    'data-field': field,
                    'data-item': column.name,
                    'aria-label': role.name + ' / ' + column.name
                }).prop('checked', checked).prop('disabled', !canEdit);
                if (reason) {
                    $td.addClass('ea-effective').attr('title', reason);
                }
                if (column.kind === 'added') {
                    $td.addClass('ea-added');
                }
                if (cellKey in state.matrixPending) {
                    $td.addClass('ea-changed');
                }
                $tr.append($td.append($box));
            });
            $body.append($tr);
        });
        $table.append($body);
        refreshSelectBoxes($table[0]);
        $wrap.append($table);
        fitColumnHeads($table[0]);
    }

    // ------------------------------------------------- tick boxes in headers
    //
    // The box in a column header ticks that column for every role shown, the
    // box in a row header ticks every column shown for that role. They work on
    // the drawn table, which holds exactly the rows and columns the filters
    // leave, and read the boxes' own state, so there is no second copy of it.
    // Anything new that reads state.matrixPending while drawing must also be
    // brought up to date in lineChanged / refreshSelectBoxes (pattern
    // large-list-filter-debounce: grep every reader first).

    // A role cannot import itself, so that one cell is left out of "tick all".
    function cellEligible(input) {
        if (!state.data.can_edit) { return false; }
        return !(input.getAttribute('data-field') === 'imported_roles' &&
            input.getAttribute('data-item') === input.getAttribute('data-role'));
    }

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

    function updateLineBox(box, inputs) {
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
    function refreshSelectBoxes(table) {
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
    function lineChanged(input) {
        var td = input.parentNode;
        var tr = td.parentNode;
        var table = tr.parentNode.parentNode;
        updateLineBox(tr.cells[0].querySelector('.ea-select-row'), rowCells(tr));
        updateLineBox(table.tHead.rows[0].cells[td.cellIndex].querySelector('.ea-select-column'),
            columnCells(table, td.cellIndex - 1));
    }

    function displayValue(field, value) {
        return field.kind === 'list' ? value.join(', ') : value;
    }

    // The x beside a staged free-text change: discards that one change. Names go
    // in with attr() only. Rendered disabled while a save runs.
    function discardButton(role, field) {
        return el('button', 'ea-discard-one', '\u00d7').prop('disabled', state.busy).attr({
            type: 'button',
            'data-role': role,
            'data-field': field.name,
            'aria-label': 'Discard the unsaved change to ' + field.label + ' for ' + role,
            title: 'Discard this change'
        });
    }

    function renderSettings(tab, $wrap) {
        var canEdit = state.data.can_edit;
        var roles = visibleRoles();
        if (!roles.length) {
            $wrap.append(el('p', 'ea-empty', 'No roles match "' + state.roleFilter + '".'));
            return;
        }

        var $table = el('table', 'ea-table ea-settings');
        var $head = el('tr');
        $head.append(el('th', 'ea-corner', 'Role').attr('scope', 'col'));
        $.each(tab.fields, function (i, field) {
            var $th = el('th', 'ea-setting').attr('scope', 'col');
            $th.append(el('div', null, field.label));
            $th.append(el('div', 'ea-attr', field.name));
            $head.append($th);
        });
        $table.append(el('thead').append($head));

        var $body = el('tbody');
        $.each(roles, function (j, role) {
            var $tr = el('tr').append(roleHeader(role, false));
            $.each(tab.fields, function (i, field) {
                var loaded = tab.values[role.name][field.name];
                var cellKey = key(role.name, field.name);
                var pending = state.settingsPending[cellKey];
                var value = pending ? pending.value : loaded.value;
                var $td = el('td', 'ea-cell ea-setting-cell');
                var $input = el('input').attr({ type: 'text', spellcheck: 'false' })
                    .val(displayValue(field, value));
                if (field.kind === 'list') {
                    $input.attr('placeholder', 'comma-separated');
                }
                $input.attr({
                    'data-role': role.name,
                    'data-field': field.name,
                    'data-kind': field.kind,
                    'data-label': field.label,
                    'aria-label': role.name + ' / ' + field.label
                }).addClass('ea-setting-input').prop('disabled', !canEdit);
                var $row = el('div', 'ea-setting-row').append($input);
                if (pending) { $row.append(discardButton(role.name, field)); }
                $td.append($row);
                // The value inherited from imported roles, so the person can
                // see what the role gets even where its own value is empty.
                if (loaded.imported !== null && loaded.imported !== undefined &&
                        String(displayValue(field, loaded.imported)) !== '') {
                    $td.attr('title', 'From imported roles: ' + displayValue(field, loaded.imported));
                    $td.append(el('div', 'ea-imported', 'imported: ' + displayValue(field, loaded.imported)));
                }
                if (pending) { $td.addClass('ea-changed'); }
                $tr.append($td);
            });
            $body.append($tr);
        });
        $wrap.append($table.append($body));
    }

    function renderBody(tab) {
        // The stamp lets a UI test wait for the redraw: the role filter applies
        // after a pause, so the grid is not observable right after typing.
        var $wrap = $root.find('.ea-table-wrap').empty().attr({
            'data-role-filter': state.roleFilter,
            'data-column-filter': columnFilterText(tab),
            'data-hide': tab.type === 'matrix' ? hideStamp(tab) : ''
        });
        state.grid = null;
        if (!state.data.roles.length) {
            updateExportButton(tab);
            $wrap.append(el('p', 'ea-empty', 'No roles are visible to your account.'));
            return;
        }
        if (tab.type === 'matrix') {
            renderMatrix(tab, $wrap);
        } else {
            renderSettings(tab, $wrap);
        }
        // After the grid: the export follows the grid just drawn.
        updateExportButton(tab);
    }

    // ---------------------------------------------------------------- CSV export
    //
    // Built here from the saved model (state.data), never from the pending
    // maps: the file is a record of what Splunk holds. Rows follow the tab's
    // filter. Nothing goes to the server.

    // The grid as last drawn: the file follows what the person sees, hide boxes
    // included. Cell ticks do not redraw, so this is never newer than the screen.
    function drawnGrid(tab) {
        return state.grid && state.grid.tab === tab.id ? state.grid.grid : shownGrid(tab);
    }

    function exportColumns(tab) {
        // Columns typed in by the person are not Splunk's state and have no
        // saved data, so they are not exported.
        return $.grep(drawnGrid(tab).columns, function (column) { return column.kind !== 'added'; });
    }

    // The role filter is one for the whole page, so it narrows the rows of
    // every tab; the column filter narrows a checkbox tab's columns.
    function exportRoles(tab) {
        return tab.type === 'matrix' ? drawnGrid(tab).roles : visibleRoles();
    }

    function columnFilterText(tab) {
        return tab.type === 'matrix' ? (state.filterByTab[tab.id] || '') : '';
    }

    function isFiltered(tab) {
        return !!(state.roleFilter || columnFilterText(tab) ||
            (tab.type === 'matrix' && anyHidden(drawnGrid(tab))));
    }

    function exportIsEmpty(tab) {
        if (!state.data.roles.length) { return true; }
        return tab.type === 'matrix' ? !exportColumns(tab).length || !exportRoles(tab).length
            : !exportRoles(tab).length;
    }

    // Called from renderBody, which the filter's input handler calls, so the
    // label follows the text as it is typed.
    function updateExportButton(tab) {
        $root.find('.ea-export').text(isFiltered(tab) ? 'Export filtered CSV' : 'Export CSV')
            .prop('disabled', state.busy || exportIsEmpty(tab));
    }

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

    function matrixRows(tab) {
        var field = state.fieldByTab[tab.id];
        var columns = exportColumns(tab);
        var rows = [['role'].concat($.map(columns, function (column) { return column.name; }))];
        $.each(exportRoles(tab), function (i, role) {
            var cell = (tab.cells[role.name] || {})[field] || { explicit: [], effective: {} };
            var row = [role.name];
            $.each(columns, function (j, column) {
                if ($.inArray(column.name, cell.explicit) !== -1) {
                    row.push('X');
                } else if (state.exportInheritance && cell.effective[column.name]) {
                    row.push('I');
                } else {
                    row.push('');
                }
            });
            rows.push(row);
        });
        return rows;
    }

    function settingsRows(tab) {
        var head = ['role'];
        $.each(tab.fields, function (i, field) {
            head.push(field.name);
            if (state.exportInheritance) { head.push(field.name + ' (imported)'); }
        });
        var rows = [head];
        $.each(exportRoles(tab), function (i, role) {
            var row = [role.name];
            $.each(tab.fields, function (j, field) {
                var loaded = tab.values[role.name][field.name];
                row.push(displayValue(field, loaded.value));
                if (state.exportInheritance) {
                    row.push(loaded.imported === null || loaded.imported === undefined ?
                        '' : displayValue(field, loaded.imported));
                }
            });
            rows.push(row);
        });
        return rows;
    }

    function pad(number) {
        return (number < 10 ? '0' : '') + number;
    }

    function exportFileName(tab) {
        var now = new Date();
        var parts = ['easyadmin-roles', tab.id];
        if (tab.type === 'matrix' && tab.fields.length > 1) { parts.push(state.fieldByTab[tab.id]); }
        parts.push(now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate()));
        return parts.join('-') + '.csv';
    }

    // Unsaved changes that fall inside the file, which therefore does not show them.
    function leftOutCount(tab) {
        var count = 0;
        var name;
        if (tab.type === 'matrix') {
            var field = state.fieldByTab[tab.id];
            var shown = newMap();
            var rows = newMap();
            $.each(exportColumns(tab), function (i, column) { shown[column.name] = true; });
            $.each(exportRoles(tab), function (i, role) { rows[role.name] = true; });
            for (name in state.matrixPending) {
                var parts = name.split(SEP);
                if (rows[parts[0]] && parts[1] === field && shown[parts[2]]) { count += 1; }
            }
        } else {
            var fields = newMap();
            var roles = newMap();
            $.each(tab.fields, function (i, f) { fields[f.name] = true; });
            $.each(exportRoles(tab), function (i, role) { roles[role.name] = true; });
            for (name in state.settingsPending) {
                var bits = name.split(SEP);
                if (roles[bits[0]] && fields[bits[1]]) { count += 1; }
            }
        }
        return count;
    }

    function exportCsv(tab) {
        if (exportIsEmpty(tab)) { return; }
        var rows = tab.type === 'matrix' ? matrixRows(tab) : settingsRows(tab);
        var fileName = exportFileName(tab);
        var blob = new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);

        var lines = ['Exported ' + fileName + ': ' + (rows.length - 1) + ' role(s), ' +
            (rows[0].length - 1) + ' column(s).'];
        if (state.roleFilter) {
            lines.push('Only the roles matching "' + state.roleFilter + '" were exported.');
        }
        if (columnFilterText(tab)) {
            lines.push('Only the columns matching "' + columnFilterText(tab) + '" were exported.');
        }
        if (tab.type === 'matrix') {
            var grid = drawnGrid(tab);
            if (grid.hidden.internal) {
                lines.push(grid.hidden.internal + ' internal index column(s) were left out.');
            }
            if (grid.hidden.rows) {
                lines.push(grid.hidden.rows + ' role(s) with no ticks were left out.');
            }
            if (grid.hidden.columns) {
                lines.push(grid.hidden.columns + ' column(s) with no ticks were left out.');
            }
        }
        var left = leftOutCount(tab);
        if (left) {
            lines.push(left + ' unsaved change(s) were left out: the file holds what Splunk has saved.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
    }

    function legend(tab) {
        if (tab.type === 'matrix') {
            return 'A tick means the item is listed on the role itself. A shaded cell is already ' +
                'effective through an imported role or a wildcard (hover for the reason). ' +
                'An outlined cell is an unsaved change. A highlighted column was added here and is ' +
                'not saved yet: tick it for a role and save, or discard it with the \u00d7 before its name. ' +
                'Click an outlined cell again to undo that change. The box in a column ' +
                'or row header ticks or unticks every cell shown in it. The boxes above the grid ' +
                'hide rows or columns with no ticks, and internal indexes; a row or column with ' +
                'an unsaved change stays.';
        }
        var hasList = $.grep(tab.fields, function (field) { return field.kind === 'list'; }).length;
        return 'Each field is the value set on the role itself; "imported" shows what its ' +
            'imported roles provide. ' + (hasList ? 'Lists are comma-separated. ' : '') +
            (tab.note ? tab.note + ' ' : '') + 'An outlined cell is an unsaved change. ' +
            'The \u00d7 beside it discards that change.';
    }

    // The filters wait for a pause in typing, as the filters on the apps
    // page do. A field holds the draft and state.roleFilter / state.filterByTab
    // is what the grid shows: a click during the pause acts on the rows and
    // columns the person can see.
    var FILTER_DELAY_MS = 250;
    var filterTimer = null;

    // Let a full render show the field's text, and leave no timer to redraw
    // the grid a second time.
    function flushFilters() {
        if (filterTimer !== null) {
            clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.roleFilter = state.roleFilterDraft;
        $.each(state.filterDraftByTab, function (id, text) { state.filterByTab[id] = text; });
    }

    function filterSoon() {
        if (filterTimer !== null) { clearTimeout(filterTimer); }
        filterTimer = setTimeout(function () {
            filterTimer = null;
            if (!state.data) { return; }
            var tab = currentTab();
            var shownColumns = state.filterByTab[tab.id] || '';
            var draftColumns = state.filterDraftByTab[tab.id] || '';
            var changed = state.roleFilter !== state.roleFilterDraft || shownColumns !== draftColumns;
            // Copy every draft, not only the one on show: flushFilters does the same.
            flushFilters();
            if (changed) { renderBody(tab); }
        }, FILTER_DELAY_MS);
    }

    function render() {
        flushFilters();
        applyTheme();
        $root.empty();
        if (!state.data) {
            $root.append(renderMessage());
            if (!state.busy && !state.message) {
                $root.append(el('p', null, 'Loading roles...'));
            }
            if (!state.busy && state.message) {
                // The first load failed: there is no toolbar yet, so offer a retry here.
                $root.append(el('button', 'btn ea-retry', 'Try again').attr('type', 'button').on('click', function () {
                    state.message = null;
                    load();
                }));
            }
            return;
        }
        var tab = currentTab();
        $root.append(renderTabs());
        $root.append(renderToolbar(tab));
        if (tab.type === 'matrix') { $root.append(renderViewOptions(tab)); }
        $root.append(renderMessage());
        $root.append(el('p', 'ea-legend', legend(tab)));
        $root.append(el('div', 'ea-table-wrap'));
        renderBody(tab);
        updateSaveButtons();
    }

    function refreshTabCounts() {
        $root.find('.ea-tabs').replaceWith(renderTabs());
        updateSaveButtons();
    }

    // One delegated handler for every checkbox in a matrix, rather than one per cell.
    // Stages what one cell now shows. No tab-count refresh in here: a bulk tick
    // stages hundreds of cells and the tabs are rebuilt once afterwards.
    function stageCell(input) {
        var cellKey = key(input.getAttribute('data-role'), input.getAttribute('data-field'),
            input.getAttribute('data-item'));
        var explicit = state.explicit[cellKey] === true;
        if (input.checked === explicit) {
            delete state.matrixPending[cellKey];   // flipped back: no longer a change
        } else {
            state.matrixPending[cellKey] = input.checked;
        }
        $(input).closest('td').toggleClass('ea-changed', cellKey in state.matrixPending);
    }

    $root.on('change', '.ea-cell input[data-item]', function () {
        stageCell(this);
        lineChanged(this);
        refreshTabCounts();
    });

    // The header boxes: tick every cell they cover, or untick them all when
    // they are all ticked already. Each cell goes through stageCell, so one
    // flipped back to its saved state stops being a change.
    $root.on('change', '.ea-select-column, .ea-select-row', function () {
        var table = $(this).closest('table')[0];
        var inputs = $(this).hasClass('ea-select-row')
            ? rowCells($(this).closest('tr')[0])
            : columnCells(table, parseInt(this.getAttribute('data-col-index'), 10));
        var cells = $.grep(inputs, cellEligible);
        var target = !(cells.length && $.grep(cells, function (input) { return !input.checked; }).length === 0);
        $.each(cells, function (i, input) {
            if (input.checked !== target) {
                input.checked = target;
                stageCell(input);
            }
        });
        refreshSelectBoxes(table);
        refreshTabCounts();
    });

    // And one for every settings field. "change" fires once editing is done,
    // not on each keystroke.
    $root.on('change', '.ea-setting-input', function () {
        var role = this.getAttribute('data-role');
        var fieldName = this.getAttribute('data-field');
        var kind = this.getAttribute('data-kind');
        var cellKey = key(role, fieldName);
        var loaded = settingValue(role, fieldName);
        var value;
        var same;
        if (kind === 'list') {
            value = parseList(this.value);
            same = sameList(value, loaded);
        } else {
            value = $.trim(this.value);
            same = value === loaded;
        }
        if (same) {
            delete state.settingsPending[cellKey];
        } else {
            state.settingsPending[cellKey] = { value: value, previous: loaded };
        }
        var $cell = $(this).closest('td');
        $cell.toggleClass('ea-changed', !same);
        // Add the x only if there is none: a recreated button would swallow the
        // click that caused this blur (change fires on mousedown, click on mouseup).
        var $row = $cell.find('.ea-setting-row');
        var $button = $row.find('.ea-discard-one');
        if (same) {
            $button.remove();
        } else if (!$button.length) {
            $row.append(discardButton(role, { name: fieldName, label: this.getAttribute('data-label') }));
        }
        refreshTabCounts();
    });

    // The x beside a staged setting. Updated in place, not with render(), so the
    // grid keeps its scroll position; focus goes back to the input.
    $root.on('click', '.ea-setting-cell .ea-discard-one', function () {
        if (state.busy) { return; }
        var role = this.getAttribute('data-role');
        var fieldName = this.getAttribute('data-field');
        var $cell = $(this).closest('td');
        var $input = $cell.find('.ea-setting-input');
        var loaded = settingValue(role, fieldName);
        delete state.settingsPending[key(role, fieldName)];
        $input.val($input.attr('data-kind') === 'list' ? loaded.join(', ') : loaded);
        $cell.removeClass('ea-changed');
        $(this).remove();
        refreshTabCounts();
        $input.trigger('focus');
    });

    // The x on an added column: drops the column and every unsaved tick in it, under every
    // attribute of the tab (the Indexes tab has Allowed and Default), or those ticks would
    // still be saved with the column no longer drawn. Redraws only the grid, keeping its scroll.
    $root.on('click', '.ea-discard-column', function () {
        if (state.busy) { return; }
        var tab = currentTab();
        var name = this.getAttribute('data-item');
        state.extraColumns[tab.id] = $.grep(state.extraColumns[tab.id] || [], function (n) {
            return n !== name;
        });
        var fields = {};
        $.each(tab.fields, function (i, field) { fields[field.name] = true; });
        var dropped = 0;
        $.each(Object.keys(state.matrixPending), function (i, cellKey) {
            var parts = cellKey.split(SEP);   // role, attribute, item
            if (parts[2] === name && fields[parts[1]]) {
                delete state.matrixPending[cellKey];
                dropped += 1;
            }
        });
        state.message = { kind: 'info', lines: ['Discarded the added column "' + name + '"' +
            (dropped ? ' and its ' + dropped + ' unsaved tick(s)' : '') + '.'] };
        var wrap = $root.find('.ea-table-wrap')[0];
        var top = wrap.scrollTop;
        var left = wrap.scrollLeft;
        $root.find('.ea-messages').replaceWith(renderMessage());
        renderBody(tab);
        wrap.scrollTop = top;
        wrap.scrollLeft = left;
        refreshTabCounts();
        $root.find('input.ea-add').trigger('focus');
    });

    // Leaving with unsaved changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (pendingCount()) {
            return 'There are unsaved role changes.';
        }
        return undefined;
    });

    start();
});
