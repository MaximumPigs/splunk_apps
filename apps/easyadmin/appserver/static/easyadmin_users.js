/*
 * Easy Admin - user management page.
 *
 * Renders the user model returned by the app's REST endpoint as two tabs:
 *
 *   Roles     a grid of checkboxes, users down the side and roles across
 *   Settings  one row per user: full name, email, time zone, default app, and
 *             two actions (unlock a locked-out account, require a new password
 *             at the next sign-in)
 *
 * It tracks every cell the user has changed, on both tabs, and submits all of
 * them in one request. Either tab can also be exported to CSV, built in the
 * page from the saved state.
 *
 * Rendering only: what a change means, validation and the writes themselves
 * live server-side in bin/easyadmin_users_core.py, where they are unit tested.
 * The page never handles a password: nothing here can set one.
 *
 * Every name and value shown here comes from the server and is inserted with
 * text(), val() or attr(), never as HTML, so a user name or real name with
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
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/users');
    // The signed-in user's saved preferences (theme), through Splunk Web's proxy.
    var PREFS_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/servicesNS/'
        + encodeURIComponent(splunkUtil.getConfigValue('USERNAME'))
        + '/user-prefs/data/user-prefs/general');
    // Joins user, field and item into one key. NUL cannot occur in any of them.
    var SEP = '\u0000';
    var FILTER_DELAY_MS = 250;
    var TABS = [{ id: 'roles', label: 'Roles' }, { id: 'settings', label: 'Settings' }];

    var $root = $('#easyadmin-users');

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
    // preference (from user-prefs) is light or dark and Splunk drew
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
        data: null,            // last model from the server
        byName: newMap(),      // user name -> its row in data.users
        tabId: 'roles',
        filter: '',            // user filter text the grid shows
        filterDraft: '',       // what the Filter users field holds
        roleFilter: '',        // role filter text the grid shows (Roles tab only)
        roleFilterDraft: '',   // what the Filter roles field holds
        hideEmptyRows: false,     // Hide rows with no ticks (not remembered between visits)
        hideEmptyColumns: false,  // Hide columns with no ticks
        grid: null,            // what the Roles grid on show was drawn with (see shownGrid)
        rolePending: newMap(),    // user+roles+role -> true (grant) / false (revoke)
        settingPending: newMap(), // user+field -> {value, previous}
        actionPending: newMap(),  // user+action -> true
        explicit: newMap(),    // user+roles+role -> true for roles the user holds
        exportInheritance: true,  // CSV: mark inherited roles, add the roles' default app
        busy: false,
        message: null          // {kind: 'error' | 'success' | 'info', lines: [..]}
    };
    var filterTimer = null;

    // state.filter / state.roleFilter are what the grid shows; the drafts are
    // what the fields hold. Only the timer (or a full render, which rebuilds
    // the fields from the drafts) copies draft to shown, so a click during the
    // pause acts on the grid the person can see and the fields never disagree
    // with it after a redraw (pattern large-list-filter-debounce).
    function flushFilters() {
        if (filterTimer) {
            window.clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.filter = state.filterDraft;
        state.roleFilter = state.roleFilterDraft;
    }

    function filterSoon() {
        if (filterTimer) { window.clearTimeout(filterTimer); }
        filterTimer = window.setTimeout(function () {
            filterTimer = null;
            if (!state.data || (state.filter === state.filterDraft &&
                    state.roleFilter === state.roleFilterDraft)) { return; }
            state.filter = state.filterDraft;
            state.roleFilter = state.roleFilterDraft;
            renderBody();
        }, FILTER_DELAY_MS);
    }

    // A prototype-less object, so a user called "constructor" is just a key.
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
        return size(state.rolePending) + size(state.settingPending) + size(state.actionPending);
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

    // ---------------------------------------------------------------- data

    function indexUsers(data) {
        state.byName = newMap();
        state.explicit = newMap();
        $.each(data.users, function (i, user) {
            state.byName[user.name] = user;
            $.each(user.roles, function (j, role) {
                state.explicit[key(user.name, 'roles', role)] = true;
            });
        });
    }

    function loadedSetting(user, field) {
        var row = state.byName[user];
        return row ? row[field] : null;
    }

    // Drops staged changes the reloaded state already satisfies (someone else
    // made them, or the save applied them), and those for users who are gone.
    function pruneSatisfied() {
        var dropped = [];
        var name;
        var parts;
        var row;
        for (name in state.rolePending) {
            parts = name.split(SEP);
            if (!state.byName[parts[0]] ||
                    state.rolePending[name] === (state.explicit[name] === true)) {
                delete state.rolePending[name];
            }
        }
        for (name in state.settingPending) {
            parts = name.split(SEP);
            row = state.byName[parts[0]];
            if (!row || row[parts[1]] === state.settingPending[name].value) {
                delete state.settingPending[name];
            } else if (row[parts[1]] !== state.settingPending[name].previous) {
                // Changed elsewhere since it was staged: a save would be refused
                // again, so drop it and say so instead of leaving it stuck.
                dropped.push(parts[0] + ' / ' + parts[1]);
                delete state.settingPending[name];
            }
        }
        for (name in state.actionPending) {
            parts = name.split(SEP);
            row = state.byName[parts[0]];
            if (!row || (parts[1] === 'unlock' && !row.locked_out)) {
                delete state.actionPending[name];
            }
        }
        if (dropped.length) {
            var line = 'These settings changed in Splunk since you staged them, so your edit was ' +
                'dropped. Check the new value and edit again: ' + dropped.join(', ') + '.';
            if (state.message) {
                state.message.lines.push(line);
            } else {
                state.message = { kind: 'info', lines: [line] };
            }
        }
    }

    // Reads the theme preference from the user's own user-prefs through Splunk
    // Web's proxy (the model endpoint does not report it), and reloads in that
    // theme *before* the model is fetched, so the data is loaded once, not once
    // per theme. A preference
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
            indexUsers(data);
            pruneSatisfied();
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
        for (name in state.rolePending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], field: 'roles', item: parts[2],
                grant: state.rolePending[name] });
        }
        for (name in state.settingPending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], field: parts[1],
                value: state.settingPending[name].value,
                previous: state.settingPending[name].previous });
        }
        for (name in state.actionPending) {
            parts = name.split(SEP);
            changes.push({ user: parts[0], action: parts[1] });
        }
        return changes;
    }

    // True when a staged change alters the roles of the signed-in user's own row.
    function changesOwnRoles(changes) {
        var own = state.data.user_name;
        var found = false;
        $.each(changes, function (i, change) {
            if (own && change.user === own && change.field === 'roles') { found = true; }
        });
        return found;
    }

    function snapshotPending() {
        var list = [];
        $.each([state.rolePending, state.settingPending, state.actionPending], function (i, map) {
            var name;
            for (name in map) {
                list.push({ map: map, name: name, value: JSON.stringify(map[name]) });
            }
        });
        return list;
    }

    function save() {
        var changes = collectChanges();
        if (!changes.length) { return; }

        var users = newMap();
        $.each(changes, function (i, change) { users[change.user] = true; });

        // Role edits take effect at once, so make the size of the submit
        // explicit first. Changing your own roles can remove your own access
        // to this page and to Splunk administration, so say so; it is allowed.
        var prompt = 'Apply ' + changes.length + ' change(s) to ' + size(users) + ' user(s)?';
        if (changesOwnRoles(changes)) {
            prompt += '\n\nThis changes the roles of your own account (' + state.data.user_name +
                '). Removing roles can lock you out of this page and of Splunk administration.';
        }
        if (!window.confirm(prompt)) {
            return;
        }

        // What this request carries. Edits made while it is in flight are not
        // in it, so only these are cleared when it succeeds.
        var submitted = snapshotPending();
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
                    failed[result.user] = true;
                    lines.push(result.user + ': ' + result.message);
                }
            });
            // Keep the edits of users that failed, so they can be retried or
            // corrected; everything else has been applied.
            $.each(submitted, function (i, entry) {
                if (!failed[entry.name.split(SEP)[0]] && JSON.stringify(entry.map[entry.name]) === entry.value) {
                    delete entry.map[entry.name];
                }
            });
            if (body.failed) {
                lines.unshift('Updated ' + body.updated + ' user(s); ' + body.failed +
                    ' could not be updated and still show as unsaved:');
                state.message = { kind: 'error', lines: lines };
            } else {
                var done = 'Updated ' + body.updated + ' user(s).';
                if (body.unchanged) {
                    done += ' ' + body.unchanged + ' already matched what you asked for.';
                }
                state.message = { kind: 'success', lines: [done] };
            }
            load();
        }).fail(function (xhr) {
            state.busy = false;
            state.message = { kind: 'error', lines: ['Nothing was saved. ' + errorText(xhr)] };
            render();
        });
    }

    // -------------------------------------------------------------- render

    function updateSaveButtons() {
        var count = pendingCount();
        $root.find('.ea-save').prop('disabled', state.busy || !count)
            .text(count ? 'Save ' + count + ' change(s)' : 'Save changes');
        $root.find('.ea-discard').prop('disabled', state.busy || !count);
    }

    function tabCount(tabId) {
        if (tabId === 'roles') { return size(state.rolePending); }
        return size(state.settingPending) + size(state.actionPending);
    }

    function renderTabs() {
        var $tabs = el('div', 'ea-tabs').attr('role', 'tablist');
        $.each(TABS, function (i, tab) {
            var count = tabCount(tab.id);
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

    function renderToolbar() {
        var $bar = el('div', 'ea-toolbar');
        var canEdit = state.data.can_edit;

        var $filter = el('input', 'ea-filter')
            .attr({
                type: 'text', placeholder: 'Filter users', 'aria-label': 'Filter users',
                title: 'Shows only the users whose name or full name contains the text'
            })
            .val(state.filterDraft);
        // A site can have hundreds of users: wait for a pause in typing, and
        // redraw only the grid, not the toolbar the person is typing in.
        $filter.on('input', function () {
            state.filterDraft = $(this).val();
            filterSoon();
        });
        $bar.append($filter);
        // Not class ea-filter: the tests (and the page) find "Filter users" by it.
        if (state.tabId === 'roles') {
            $bar.append(el('input', 'ea-role-filter')
                .attr({
                    type: 'text', placeholder: 'Filter roles', 'aria-label': 'Filter roles',
                    title: 'Shows only the role columns whose name contains the text'
                })
                .val(state.roleFilterDraft)
                .on('input', function () {
                    state.roleFilterDraft = $(this).val();
                    filterSoon();
                }));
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
            .attr({ type: 'button', title: 'Saved values of the users and roles shown, as a CSV file' })
            .on('click', exportCsv));
        $actions.append(el('button', 'btn', 'Reload').prop('disabled', state.busy).on('click', function () {
            state.message = null;
            load();
        }));
        if (canEdit) {
            $actions.append(el('button', 'btn ea-discard', 'Discard changes').on('click', function () {
                state.rolePending = newMap();
                state.settingPending = newMap();
                state.actionPending = newMap();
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
                'Read-only: your account does not hold the edit_user capability.'));
        }
        return $box;
    }

    function visibleUsers() {
        var needle = state.filter.toLowerCase();
        if (!needle) { return state.data.users; }
        return $.grep(state.data.users, function (user) {
            return user.name.toLowerCase().indexOf(needle) !== -1 ||
                user.realname.toLowerCase().indexOf(needle) !== -1;
        });
    }

    // The first column: the user's name, and on a line under it the marks: "you"
    // on the signed-in account and, for an account that cannot be edited here, a
    // tag with how it signs in. The reason is the tag's hover text (and read by
    // screen readers). The marks sit under the name so a long name never pushes
    // them past the column's edge.
    function userHeader(user, withBox) {
        var $name = el('th', 'ea-role ea-user').attr('scope', 'row');
        var $head = el('div', 'ea-user-head');
        var $label = el('div', 'ea-user-label');
        var $tags = el('div', 'ea-user-tags');
        if (withBox) {
            $head.append(el('input', 'ea-select-row').attr({
                type: 'checkbox',
                'aria-label': 'Tick or untick every role shown for ' + user.name,
                title: 'Tick or untick every role shown for ' + user.name
            }));
        }
        $label.append(el('span', 'ea-user-name', user.name));
        if (user.name === state.data.user_name) {
            $tags.append(el('span', 'ea-badge ea-you', 'you'));
        }
        if (!user.editable) {
            $tags.append(el('span', 'ea-badge ea-readonly', 'read-only').attr('title', user.reason));
            $tags.append(el('span', 'ea-badge ea-signin', user.type).attr('title', user.reason));
        }
        if ($tags.children().length) {
            $label.append($tags);
        }
        if (!user.editable) {
            $label.append(el('span', 'ea-sr-only', user.reason));
        }
        $head.append($label);
        $name.append($head);
        if (user.realname) {
            $name.attr('title', user.name + ' (' + user.realname + ')');
        }
        return $name;
    }

    function roleChecked(userName, role) {
        var cellKey = key(userName, 'roles', role);
        return cellKey in state.rolePending ? state.rolePending[cellKey] : state.explicit[cellKey] === true;
    }

    // A user must keep one role (splunkd refuses none), so the last ticked
    // box is disabled. Recomputed for one row whenever one of its boxes moves.
    function guardRow($tr, user) {
        var canEdit = state.data.can_edit && user.editable;
        // Cells only: the row's own tick-all box is not a role.
        // Plus the roles held in columns Filter roles hides: they still count.
        var ticked = $tr.find('td.ea-cell input:checked').length + outsideOf(user.name);
        $tr.find('td.ea-cell input').each(function () {
            var last = this.checked && ticked === 1;
            $(this).prop('disabled', !canEdit || last);
            if (canEdit && last) {
                $(this).attr('title', 'A user must keep at least one role.');
            } else {
                $(this).removeAttr('title');
            }
        });
    }

    // ------------------------------------------------ hide boxes (Roles tab)
    //
    // The users the user filter leaves and the roles the role filter leaves,
    // then: "Hide rows with no ticks" keeps a user with a tick or an unsaved
    // change among those roles, "Hide columns with no ticks" keeps a role held
    // (or staged) for one of those users. The columns read the users before the
    // rows were hidden, so a ticked cell keeps both its row and its column. A tick is a box shown
    // ticked, saved or staged; a shaded, inherited cell is not one.

    function cellTicked(userName, roleName) {
        var cellKey = key(userName, 'roles', roleName);
        return cellKey in state.rolePending || state.explicit[cellKey] === true;
    }

    function visibleRoles() {
        var needle = state.roleFilter.toLowerCase();
        if (!needle) { return state.data.roles; }
        return $.grep(state.data.roles, function (role) {
            return role.name.toLowerCase().indexOf(needle) !== -1;
        });
    }

    // For each user, how many roles they hold (saved or staged) in columns that
    // are not drawn because Filter roles removed them. The last-role guard adds
    // these to the ticks it can see. A column the boxes hide has no tick for any
    // user shown, so without a role filter this is empty. One pass over the
    // saved and staged roles, not one per cell.
    function heldOutside(roles) {
        var outside = newMap();
        if (!state.roleFilter) { return outside; }
        var drawn = newMap();
        var name;
        $.each(roles, function (i, role) { drawn[role.name] = true; });
        for (name in state.explicit) {
            var parts = name.split(SEP);
            if (!drawn[parts[2]] && state.rolePending[name] !== false) {
                outside[parts[0]] = (outside[parts[0]] || 0) + 1;
            }
        }
        for (name in state.rolePending) {
            var pendingParts = name.split(SEP);
            if (state.rolePending[name] === true && !drawn[pendingParts[2]] &&
                    state.explicit[name] !== true) {
                outside[pendingParts[0]] = (outside[pendingParts[0]] || 0) + 1;
            }
        }
        return outside;
    }

    function shownGrid(named) {
        var all = visibleRoles();
        var users = named;
        var roles = all;
        if (state.hideEmptyRows) {
            users = $.grep(named, function (user) {
                var i;
                for (i = 0; i < all.length; i += 1) {
                    if (cellTicked(user.name, all[i].name)) { return true; }
                }
                return false;
            });
        }
        if (state.hideEmptyColumns) {
            roles = $.grep(all, function (role) {
                var i;
                for (i = 0; i < named.length; i += 1) {
                    if (cellTicked(named[i].name, role.name)) { return true; }
                }
                return false;
            });
        }
        return { users: users, roles: roles, namedRoles: all.length, outside: heldOutside(roles),
            hidden: { rows: named.length - users.length, columns: all.length - roles.length } };
    }

    // Roles a user holds in columns that are not drawn.
    function outsideOf(userName) {
        return (state.grid && state.grid.outside[userName]) || 0;
    }

    function hiddenNote(grid) {
        var parts = [];
        if (grid.hidden.rows) { parts.push(grid.hidden.rows + ' user(s) with no ticks'); }
        if (grid.hidden.columns) { parts.push(grid.hidden.columns + ' role column(s) with no ticks'); }
        return parts.length ? 'Hidden: ' + parts.join(', ') + '.' : '';
    }

    function hideStamp() {
        var on = [];
        if (state.hideEmptyRows) { on.push('rows'); }
        if (state.hideEmptyColumns) { on.push('columns'); }
        return on.join(',');
    }

    function renderViewOptions() {
        var $row = el('div', 'ea-view-options');
        var options = [
            { cls: 'ea-hide-empty-rows', prop: 'hideEmptyRows', label: 'Hide rows with no ticks',
                title: 'Hides users with no tick in the roles shown. A user with an unsaved change stays.' },
            { cls: 'ea-hide-empty-columns', prop: 'hideEmptyColumns', label: 'Hide columns with no ticks',
                title: 'Hides roles that none of the users shown holds. A role with an unsaved change stays.' }
        ];
        $.each(options, function (i, option) {
            var $input = el('input', option.cls).attr('type', 'checkbox')
                .prop('checked', state[option.prop]).on('change', function () {
                    state[option.prop] = this.checked;
                    renderBody();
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

    function renderRoles($wrap, users, roles) {
        var $table = el('table', 'ea-table');
        var $head = el('tr');
        $head.append(el('th', 'ea-corner', 'User').attr('scope', 'col'));
        $.each(roles, function (i, role) {
            var $th = el('th', 'ea-column').attr('scope', 'col');
            $th.append(el('span', 'ea-column-label').append(el('span', 'ea-column-name', role.name)));
            var title = role.name;
            if (role.imported_roles.length) { title += ' inherits from: ' + role.imported_roles.join(', '); }
            $th.append(el('input', 'ea-select-column').attr({
                type: 'checkbox',
                'data-col-index': String(i),
                'aria-label': 'Tick or untick ' + role.name + ' for every user shown',
                title: 'Tick or untick ' + role.name + ' for every user shown'
            }));
            $head.append($th.attr('title', title));
        });
        $table.append(el('thead').append($head));

        // Built detached and attached once: a large grid is tens of thousands
        // of cells, and appending them live reflows on every row.
        var $body = el('tbody');
        $.each(users, function (j, user) {
            var $tr = el('tr').append(userHeader(user, true));
            $.each(roles, function (i, role) {
                var cellKey = key(user.name, 'roles', role.name);
                var reason = user.inherited[role.name];
                var $td = el('td', 'ea-cell');
                var $box = el('input').attr({
                    type: 'checkbox',
                    'data-user': user.name,
                    'data-item': role.name,
                    'aria-label': user.name + ' / ' + role.name
                }).prop('checked', roleChecked(user.name, role.name));
                if (reason) { $td.addClass('ea-effective').attr('title', reason); }
                if (cellKey in state.rolePending) { $td.addClass('ea-changed'); }
                $tr.append($td.append($box));
            });
            guardRow($tr, user);
            $body.append($tr);
        });
        $table.append($body);
        refreshSelectBoxes($table[0]);
        $wrap.append($table);
        fitColumnHeads($table[0]);
    }

    // ------------------------------------------------- tick boxes in headers
    //
    // The box in a role's column header ticks that role for every user shown;
    // the box in a user's row header ticks every role shown for that user. They
    // work on the drawn table (exactly the rows the filter leaves) and read the
    // boxes' own state. Anything new that reads state.rolePending while drawing
    // must also be brought up to date in lineChanged / refreshSelectBoxes
    // (pattern large-list-filter-debounce: grep every reader first).

    // Cells of a user this account may not edit are never ticked in bulk.
    function cellEligible(input) {
        var user = state.byName[input.getAttribute('data-user')];
        return !!(state.data.can_edit && user && user.editable);
    }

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

    function settingValue(user, field) {
        var cellKey = key(user.name, field);
        return cellKey in state.settingPending ? state.settingPending[cellKey].value : user[field];
    }

    function appSelect(user, canEdit) {
        var current = settingValue(user, 'defaultApp');
        var inherited = '(role default: ' + (user.defaultAppEffective || 'none') + ')';
        var $select = el('select', 'ea-setting-input').attr({
            'data-user': user.name, 'data-field': 'defaultApp', 'data-label': 'Default app',
            'aria-label': user.name + ' / Default app'
        });
        $select.append(el('option', null, inherited).attr('value', ''));
        var seen = newMap();
        var names = state.data.apps.slice();
        // An app the list does not hold (hidden from this account) still has to show.
        if (current && $.inArray(current, names) === -1) { names.push(current); }
        $.each(names, function (i, name) {
            if (seen[name]) { return; }
            seen[name] = true;
            $select.append(el('option', null, name).attr('value', name));
        });
        return $select.val(current).prop('disabled', !canEdit);
    }

    function textInput(user, field, label, canEdit, placeholder) {
        var $input = el('input', 'ea-setting-input').attr({
            type: 'text', spellcheck: 'false',
            'data-user': user.name, 'data-field': field, 'data-label': label,
            'aria-label': user.name + ' / ' + label
        }).val(settingValue(user, field)).prop('disabled', !canEdit);
        if (placeholder) { $input.attr('placeholder', placeholder); }
        return $input;
    }

    // The x beside a staged setting: discards that one change. Names go in with attr() only.
    // Rendered disabled while a save runs.
    function discardButton(user, field) {
        return el('button', 'ea-discard-one', '\u00d7').prop('disabled', state.busy).attr({
            type: 'button',
            'data-user': user,
            'data-field': field.name,
            'aria-label': 'Discard the unsaved change to ' + field.label + ' for ' + user,
            title: 'Discard this change'
        });
    }

    function actionBox(user, action, label, canEdit) {
        var $label = el('label', 'ea-action-label');
        $label.append(el('input', 'ea-action').attr({
            type: 'checkbox', 'data-user': user.name, 'data-action': action
        }).prop('checked', key(user.name, action) in state.actionPending).prop('disabled', !canEdit));
        return $label.append(el('span', null, label));
    }

    function renderSettings($wrap, users) {
        var $table = el('table', 'ea-table ea-settings');
        var $head = el('tr');
        $head.append(el('th', 'ea-corner', 'User'));
        $.each(state.data.fields, function (i, field) {
            var $th = el('th', 'ea-setting');
            $th.append(el('div', null, field.label));
            $th.append(el('div', 'ea-attr', field.name));
            $head.append($th);
        });
        $head.append(el('th', 'ea-setting', 'Locked out'));
        $head.append(el('th', 'ea-setting', 'Next sign-in'));
        $table.append(el('thead').append($head));

        var $body = el('tbody');
        $.each(users, function (j, user) {
            var canEdit = state.data.can_edit && user.editable;
            var $tr = el('tr').append(userHeader(user, false));
            $.each(state.data.fields, function (i, field) {
                var $td = el('td', 'ea-cell ea-setting-cell');
                var $row = el('div', 'ea-setting-row');
                if (field.name === 'defaultApp') {
                    $row.append(appSelect(user, canEdit));
                } else {
                    $row.append(textInput(user, field.name, field.label, canEdit,
                        field.name === 'tz' ? 'e.g. Europe/London' : null));
                }
                if (key(user.name, field.name) in state.settingPending) {
                    $td.addClass('ea-changed');
                    $row.append(discardButton(user.name, field));
                }
                $td.append($row);
                $tr.append($td);
            });
            var $locked = el('td', 'ea-cell ea-setting-cell');
            // Splunk can only be told to unlock: locking an account does nothing.
            if (user.locked_out) {
                $locked.append(el('div', 'ea-locked', 'Locked out'));
                $locked.append(actionBox(user, 'unlock', 'Unlock', canEdit));
                if (key(user.name, 'unlock') in state.actionPending) { $locked.addClass('ea-changed'); }
            } else {
                $locked.append(el('span', 'ea-none', 'No'));
            }
            $tr.append($locked);
            var $force = el('td', 'ea-cell ea-setting-cell');
            $force.append(actionBox(user, 'force_password_change', 'Require a new password', canEdit));
            if (key(user.name, 'force_password_change') in state.actionPending) {
                $force.addClass('ea-changed');
            }
            $tr.append($force);
            $body.append($tr);
        });
        $wrap.append($table.append($body));
    }

    // Redraws the grid only. Stamps the filter it was drawn with so a test
    // (or anything watching) can tell the debounced redraw has happened.
    function renderBody() {
        var $wrap = $root.find('.ea-table-wrap').empty();
        $wrap.attr({ 'data-filter': state.filter, 'data-role-filter': state.roleFilter });
        state.grid = null;
        if (!state.data.users.length) {
            updateExportButton();
            $wrap.append(el('p', 'ea-empty', 'No users are visible to your account.'));
            return;
        }
        var users = visibleUsers();
        if (!users.length) {
            $wrap.append(el('p', 'ea-empty', 'No users match "' + state.filter + '".'));
            updateExportButton();
            return;
        }
        if (state.tabId === 'roles') {
            var grid = shownGrid(users);
            state.grid = grid;
            $wrap.attr('data-hide', hideStamp());
            $root.find('.ea-hidden-note').text(hiddenNote(grid));
            if (!grid.namedRoles && state.roleFilter) {
                $wrap.append(el('p', 'ea-empty', 'No roles match "' + state.roleFilter + '".'));
            } else if (!grid.roles.length) {
                // No role column left means no user has a tick either: name both boxes.
                $wrap.append(el('p', 'ea-empty', 'No role column shown has a tick. Untick ' +
                    (state.hideEmptyRows ? '"Hide columns with no ticks" or "Hide rows with no ticks"'
                        : '"Hide columns with no ticks"') + ' to see them.'));
            } else if (!grid.users.length) {
                $wrap.append(el('p', 'ea-empty',
                    'No user shown has a tick. Untick "Hide rows with no ticks" to see them.'));
            } else {
                renderRoles($wrap, grid.users, grid.roles);
            }
        } else {
            $wrap.attr('data-hide', '');
            renderSettings($wrap, users);
        }
        // After the grid: the export follows the grid just drawn.
        updateExportButton();
    }

    // ---------------------------------------------------------------- CSV export
    //
    // Built here from the saved model (state.data), never from the pending
    // maps: the file is a record of what Splunk holds. Rows follow the user
    // filter. Nothing goes to the server.

    // The Roles grid as last drawn: the file follows what the person sees, hide
    // boxes included. Cell ticks do not redraw, so this is never newer than the screen.
    function drawnGrid() {
        return state.grid || shownGrid(visibleUsers());
    }

    function exportUsers() {
        return state.tabId === 'roles' ? drawnGrid().users : visibleUsers();
    }

    function exportIsEmpty() {
        if (!state.data.users.length || !visibleUsers().length) { return true; }
        return state.tabId === 'roles' && (!drawnGrid().users.length || !drawnGrid().roles.length);
    }

    function isFiltered() {
        if (state.filter) { return true; }
        if (state.tabId === 'roles' && state.roleFilter) { return true; }
        var hidden = state.tabId === 'roles' ? drawnGrid().hidden : null;
        return !!(hidden && (hidden.rows || hidden.columns));
    }

    // Called from renderBody, which the filter's input handler calls, so the
    // label follows the text as it is typed.
    function updateExportButton() {
        $root.find('.ea-export').text(isFiltered() ? 'Export filtered CSV' : 'Export CSV')
            .prop('disabled', state.busy || exportIsEmpty());
    }

    // Spreadsheet programs run a cell that starts with one of these as a
    // formula, so a user's own text (a full name, an email) could act on
    // whoever opens the file. A leading apostrophe makes it text. A plain
    // whole number stays as it is.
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

    function roleRows(users, roles) {
        var rows = [['user'].concat($.map(roles, function (role) { return role.name; }))];
        $.each(users, function (i, user) {
            var row = [user.name];
            $.each(roles, function (j, role) {
                if ($.inArray(role.name, user.roles) !== -1) {
                    row.push('X');
                } else if (state.exportInheritance && user.inherited[role.name]) {
                    row.push('I');
                } else {
                    row.push('');
                }
            });
            rows.push(row);
        });
        return rows;
    }

    // The settings table, less its two actions: neither is state Splunk
    // reports (a new password cannot be read back), and "locked out" is.
    function settingRows(users) {
        var head = ['user'];
        $.each(state.data.fields, function (i, field) {
            head.push(field.name);
            if (state.exportInheritance && field.name === 'defaultApp') {
                head.push('defaultApp (from roles)');
            }
        });
        head.push('locked_out');
        var rows = [head];
        $.each(users, function (i, user) {
            var row = [user.name];
            $.each(state.data.fields, function (j, field) {
                row.push(user[field.name]);
                if (state.exportInheritance && field.name === 'defaultApp') {
                    row.push(user.defaultAppEffective);
                }
            });
            row.push(user.locked_out ? 'Yes' : 'No');
            rows.push(row);
        });
        return rows;
    }

    function pad(number) {
        return (number < 10 ? '0' : '') + number;
    }

    function exportFileName() {
        var now = new Date();
        return ['easyadmin-users', state.tabId,
            now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate())].join('-') + '.csv';
    }

    // Unsaved changes that fall inside the file, which therefore does not show them.
    function leftOutCount(users, roles) {
        var shown = newMap();
        var shownRoles = newMap();
        var count = 0;
        var name;
        $.each(users, function (i, user) { shown[user.name] = true; });
        $.each(roles || [], function (i, role) { shownRoles[role.name] = true; });
        var maps = state.tabId === 'roles' ? [state.rolePending] : [state.settingPending, state.actionPending];
        $.each(maps, function (i, map) {
            for (name in map) {
                var parts = name.split(SEP);
                // On the Roles tab a role column the boxes hid is not in the file either.
                if (shown[parts[0]] && (!roles || shownRoles[parts[2]])) { count += 1; }
            }
        });
        return count;
    }

    function exportCsv() {
        if (exportIsEmpty()) { return; }
        var onRoles = state.tabId === 'roles';
        var grid = onRoles ? drawnGrid() : null;
        var users = exportUsers();
        var rows = onRoles ? roleRows(users, grid.roles) : settingRows(users);
        var fileName = exportFileName();
        var blob = new Blob([csvText(rows)], { type: 'text/csv;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);

        var lines = ['Exported ' + fileName + ': ' + (rows.length - 1) + ' user(s), ' +
            (rows[0].length - 1) + ' column(s).'];
        if (state.filter) {
            lines.push('Only the users matching "' + state.filter + '" were exported.');
        }
        if (grid && state.roleFilter) {
            lines.push('Only the role columns matching "' + state.roleFilter + '" were exported.');
        }
        if (grid && grid.hidden.rows) {
            lines.push(grid.hidden.rows + ' user(s) with no ticks were left out.');
        }
        if (grid && grid.hidden.columns) {
            lines.push(grid.hidden.columns + ' role column(s) with no ticks were left out.');
        }
        var left = leftOutCount(users, grid ? grid.roles : null);
        if (left) {
            lines.push(left + ' unsaved change(s) were left out: the file holds what Splunk has saved.');
        }
        state.message = { kind: 'info', lines: lines };
        render();
    }

    function legend() {
        if (state.tabId === 'roles') {
            return 'A tick means the user holds the role directly. A shaded cell is already ' +
                'effective through another of the user\'s roles (hover for the reason). ' +
                'An outlined cell is an unsaved change; click it again to undo it. The box in a column or row header ticks ' +
                'or unticks every cell shown in it, but a user always keeps at least one role. ' +
                'Filter roles shows only the role columns whose name contains the text; an unsaved ' +
                'change on a role it hides is kept and still counted in Save. ' +
                'The boxes above the grid hide users or roles with no ticks; a user or role with ' +
                'an unsaved change stays. ' +
                'A user Splunk does not report as a native Splunk user is read-only and tagged with how it signs in (such as SAML); hover the tag for why.';
        }
        return 'Each field is the value set on the user itself. An empty default app means the ' +
            'user takes the default of their roles. An outlined cell is an unsaved change. ' +
            'The \u00d7 beside it discards that change; untick Unlock or Require a new password to undo that. ' +
            'Splunk does not report whether a new password has been required, so that box ' +
            'stays empty after a save.';
    }

    function render() {
        flushFilters();
        applyTheme();
        $root.empty();
        if (!state.data) {
            $root.append(renderMessage());
            if (!state.busy && !state.message) {
                $root.append(el('p', null, 'Loading users...'));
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
        $root.append(renderTabs());
        $root.append(renderToolbar());
        if (state.tabId === 'roles') { $root.append(renderViewOptions()); }
        $root.append(renderMessage());
        $root.append(el('p', 'ea-legend', legend()));
        $root.append(el('div', 'ea-table-wrap'));
        renderBody();
        updateSaveButtons();
    }

    function refreshTabCounts() {
        $root.find('.ea-tabs').replaceWith(renderTabs());
        updateSaveButtons();
    }

    // One delegated handler for every checkbox in the grid, rather than one per cell.
    // Stages what one cell now shows. No tab-count refresh in here: a bulk tick
    // stages hundreds of cells and the tabs are rebuilt once afterwards.
    function stageCell(input) {
        var cellKey = key(input.getAttribute('data-user'), 'roles', input.getAttribute('data-item'));
        var explicit = state.explicit[cellKey] === true;
        if (input.checked === explicit) {
            delete state.rolePending[cellKey];   // flipped back: no longer a change
        } else {
            state.rolePending[cellKey] = input.checked;
        }
        $(input).closest('td').toggleClass('ea-changed', cellKey in state.rolePending);
    }

    $root.on('change', '.ea-cell input[data-item]', function () {
        stageCell(this);
        guardRow($(this).closest('tr'), state.byName[this.getAttribute('data-user')]);
        lineChanged(this);
        refreshTabCounts();
    });

    function unticked(input) { return !input.checked; }

    // Unticking a whole row keeps one role, as a user must hold one: the first
    // role (in column order) the user held when the page loaded, else the first
    // still ticked. Returns the input kept.
    function roleToKeep(inputs) {
        var kept = null;
        $.each(inputs, function (i, input) {
            if (input.checked && state.explicit[key(input.getAttribute('data-user'), 'roles',
                    input.getAttribute('data-item'))] === true) {
                kept = input;
                return false;
            }
            return true;
        });
        return kept || $.grep(inputs, function (input) { return input.checked; })[0] || null;
    }

    // The header boxes: tick every cell they cover, or untick them when they are
    // all ticked already. Each cell goes through stageCell, so one flipped back
    // to its saved state stops being a change; each affected row is guarded again.
    $root.on('change', '.ea-select-column, .ea-select-row', function () {
        var table = $(this).closest('table')[0];
        var isRow = $(this).hasClass('ea-select-row');
        var inputs = isRow ? rowCells($(this).closest('tr')[0])
            : columnCells(table, parseInt(this.getAttribute('data-col-index'), 10));
        var cells = $.grep(inputs, cellEligible);
        var tick = !!$.grep(cells, unticked).length;
        var lines = [];
        var skipped = 0;
        var lastRole = '';
        var keepName = '';

        var outsideRole = isRow && !tick && cells.length &&
            outsideOf(cells[0].getAttribute('data-user')) > 0;
        if (isRow && !tick && cells.length && !outsideRole) {
            var keep = roleToKeep(cells);
            keepName = keep ? keep.getAttribute('data-item') : '';
            cells = $.grep(cells, function (input) { return input !== keep; });
            if (keep) {
                lines.push(keep.getAttribute('data-user') + ' keeps ' + keepName +
                    ': a user must keep at least one role.');
            }
        }
        $.each(cells, function (i, input) {
            if (input.checked === tick) { return; }
            if (!tick && !isRow && outsideOf(input.getAttribute('data-user')) === 0 &&
                    $(input).closest('tr').find('td.ea-cell input:checked').length === 1) {
                skipped += 1;   // the user's last role: it stays
                lastRole = input.getAttribute('data-item');
                return;
            }
            input.checked = tick;
            stageCell(input);
        });
        if (skipped) {
            lines.push(skipped + ' user(s) kept ' + lastRole + ': a user must keep at least one role.');
        }
        var $rows = isRow ? $(this).closest('tr') : $(table).find('tbody tr');
        $rows.each(function () {
            var name = $(this).find('td.ea-cell input').first().attr('data-user');
            guardRow($(this), state.byName[name]);
        });
        refreshSelectBoxes(table);
        refreshTabCounts();
        // Only the message box is replaced: a full render would redraw a grid
        // of thousands of rows. A bulk tick that kept nothing also clears the
        // last "kept" note, which no longer describes the grid.
        if (lines.length || (state.message && state.message.kind === 'info')) {
            state.message = lines.length ? { kind: 'info', lines: lines } : null;
            $root.find('.ea-messages').replaceWith(renderMessage());
        }
    });

    // And one for every settings field. "change" fires once editing is done,
    // not on each keystroke.
    $root.on('change', '.ea-setting-input', function () {
        var userName = this.getAttribute('data-user');
        var field = this.getAttribute('data-field');
        var cellKey = key(userName, field);
        var loaded = loadedSetting(userName, field);
        var value = $.trim($(this).val());
        if (value === loaded) {
            delete state.settingPending[cellKey];
        } else {
            state.settingPending[cellKey] = { value: value, previous: loaded };
        }
        var $cell = $(this).closest('td');
        $cell.toggleClass('ea-changed', cellKey in state.settingPending);
        // Add the x only if there is none: a recreated button would swallow the click that
        // caused this blur (change fires on mousedown, click on mouseup).
        var $row = $cell.find('.ea-setting-row');
        var $button = $row.find('.ea-discard-one');
        if (cellKey in state.settingPending) {
            if (!$button.length) {
                $row.append(discardButton(userName, { name: field, label: this.getAttribute('data-label') }));
            }
        } else {
            $button.remove();
        }
        refreshTabCounts();
    });

    // The x beside a staged setting. Updated in place, not with render(), so the grid keeps its
    // scroll position; focus goes back to the field. A null loaded value (no default app set)
    // becomes '' so the select falls back to its "(role default: ...)" option.
    $root.on('click', '.ea-setting-cell .ea-discard-one', function () {
        if (state.busy) { return; }
        var userName = this.getAttribute('data-user');
        var field = this.getAttribute('data-field');
        var $cell = $(this).closest('td');
        var $input = $cell.find('.ea-setting-input');
        var loaded = loadedSetting(userName, field);
        delete state.settingPending[key(userName, field)];
        $input.val(loaded === null || loaded === undefined ? '' : loaded);
        $cell.removeClass('ea-changed');
        $(this).remove();
        refreshTabCounts();
        $input.trigger('focus');
    });

    $root.on('change', 'input.ea-action', function () {
        var cellKey = key(this.getAttribute('data-user'), this.getAttribute('data-action'));
        if (this.checked) {
            state.actionPending[cellKey] = true;
        } else {
            delete state.actionPending[cellKey];
        }
        $(this).closest('td').toggleClass('ea-changed', this.checked);
        refreshTabCounts();
    });

    // Leaving with unsaved changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (pendingCount()) {
            return 'There are unsaved user changes.';
        }
        return undefined;
    });

    start();
});
