/*
 * Easy Admin - app management page.
 *
 * Shows every app as a box holding its knowledge objects, each with an icon
 * for its type. Objects can be dragged to another app's box, or selected and
 * moved, re-permissioned or deleted in bulk; clicking an object opens a panel
 * with every setting it has. Nothing is written until Apply: every change is
 * staged, marked on the object, and applied in one request.
 *
 * What splunkd allows for each object (move, delete, change permissions)
 * comes from the server, which reads it from the object itself. Validation
 * and the writes live in bin/easyadmin_apps_core.py, where they are unit
 * tested.
 *
 * Every name and value shown here comes from the server and is inserted with
 * text(), val() or attr(), never as HTML, so an object or app name with markup
 * in it cannot inject script into an administrator's session. Icon path data
 * is constant, defined below.
 *
 * Plain ES5 on purpose: no build step, and it runs as shipped.
 */
require([
    'jquery',
    'splunk.util',
    'easyadmin_common',
    'splunkjs/mvc/simplexml/ready!'
], function ($, splunkUtil, common) {
    'use strict';

    // Splunk Web's proxy to splunkd; default/web.conf exposes this endpoint.
    var ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/apps');
    var CONF_ENDPOINT = splunkUtil.make_url('/splunkd/__raw/services/easyadmin/conf');
    // A long list of <details> is slow to draw; past this the view asks for a filter.
    var MAX_STANZAS = 300;
    // The table draws at most this many rows. Every redraw (a filter pause, a sort) rebuilds
    // them, and a few thousand rows of buttons and badges made that visibly slow.
    var MAX_TABLE_ROWS = 1000;
    var SVG_NS = 'http://www.w3.org/2000/svg';

    var $root = $('#easyadmin-apps');

    // ---------------------------------------------------------------- shared helpers
    //
    // The helpers the management pages share (theme, sizes, the request cap, the start-up
    // sequence) live in easyadmin_common.js. The dashboard's script= attribute loads that file
    // first, which defines the module this page asks for above. They are aliased here, before
    // anything below runs at load, because a var alias (unlike a function declaration) is not
    // hoisted.
    var newMap = common.newMap;
    var size = common.size;
    var el = common.el;
    var quoted = common.quoted;
    var redrawAfterPress = common.afterPress($root);
    var quotedList = common.quotedList;
    var requestLimit = common.requestLimit;
    var megabytes = common.megabytes;
    var sizeText = common.sizeText;

    // ---------------------------------------------------------------- icons
    //
    // One pictogram per knowledge object type, drawn with the text colour so
    // it follows the theme. Each carries the type's name as its accessible
    // text, and the legend above the boxes names every one (A6).

    var ICONS = {
        savedsearch: [['circle', { cx: 6.5, cy: 6.5, r: 4 }], ['path', { d: 'M9.5 9.5L14 14' }]],
        view: [['rect', { x: 2, y: 2, width: 5, height: 5 }], ['rect', { x: 9, y: 2, width: 5, height: 5 }],
            ['rect', { x: 2, y: 9, width: 5, height: 5 }], ['rect', { x: 9, y: 9, width: 5, height: 5 }]],
        nav: [['path', { d: 'M2 4H14M2 8H14M2 12H14' }]],
        panel: [['rect', { x: 2, y: 2, width: 12, height: 12 }], ['path', { d: 'M2 6H14' }]],
        macro: [['path', { d: 'M6 2C4 2 4 3 4 5V6.5C4 7.5 3 8 2 8C3 8 4 8.5 4 9.5V11C4 13 4 14 6 14' +
            'M10 2C12 2 12 3 12 5V6.5C12 7.5 13 8 14 8C13 8 12 8.5 12 9.5V11C12 13 12 14 10 14' }]],
        eventtype: [['path', { d: 'M9 1L3 9H8L7 15L13 7H8Z' }]],
        tag: [['path', { d: 'M2 2H8L14 8L8 14L2 8Z' }], ['circle', { cx: 5, cy: 5, r: 1 }]],
        extraction: [['path', { d: 'M5 2H2V14H5M11 2H14V14H11' }], ['circle', { cx: 8, cy: 8, r: 1.5 }]],
        fieldalias: [['path', { d: 'M2 5H13M10 2L13 5L10 8M14 11H3M6 8L3 11L6 14' }]],
        calcfield: [['rect', { x: 3, y: 1.5, width: 10, height: 13 }],
            ['path', { d: 'M5.5 4.5H10.5M5.5 9H7.5M6.5 8V10M8.5 9H10.5M8.5 11.5H10.5' }]],
        autolookup: [['path', { d: 'M13 8A5 5 0 1 1 11.5 4.5M13 2V5H10' }]],
        sourcetyperename: [['path', { d: 'M2 14L3 10.5L11 2.5L13.5 5L5.5 13ZM9.5 4L12 6.5' }]],
        transform: [['path', { d: 'M2 3H14L9.5 8.5V13L6.5 14.5V8.5Z' }]],
        lookupdef: [['rect', { x: 2, y: 3, width: 12, height: 10 }], ['path', { d: 'M2 7H14M6 7V13' }]],
        lookupfile: [['path', { d: 'M4 1.5H9.5L12.5 4.5V14.5H4ZM9.5 1.5V4.5H12.5M6 8H10.5M6 11H10.5' }]],
        workflow: [['path', { d: 'M9 2H14V7M14 2L7 9M12 10V14H2V4H6' }]],
        timerange: [['circle', { cx: 8, cy: 8, r: 6 }], ['path', { d: 'M8 4.5V8L10.5 9.5' }]],
        datamodel: [['path', { d: 'M8 1.5L14 4.5V11.5L8 14.5L2 11.5V4.5ZM2 4.5L8 7.5L14 4.5M8 7.5V14.5' }]],
        collection: [['ellipse', { cx: 8, cy: 4, rx: 5, ry: 2 }],
            ['path', { d: 'M3 4V12C3 13.1 5.2 14 8 14C10.8 14 13 13.1 13 12V4M3 8C3 9.1 5.2 10 8 10C10.8 10 13 9.1 13 8' }]],
        alertaction: [['path', { d: 'M4 11V7A4 4 0 0 1 12 7V11L13.5 12.5H2.5ZM6.5 14H9.5' }]],
        lock: [['rect', { x: 3.5, y: 7, width: 9, height: 7 }], ['path', { d: 'M5.5 7V5A2.5 2.5 0 0 1 10.5 5V7' }]]
    };

    // An inline SVG icon. ``label`` names it for assistive technology; without
    // one it is decorative and hidden from it.
    // Built once per name and label and cloned after: a box lists hundreds of
    // rows that share a handful of icons, and building each from scratch was a
    // fifth of a large page's render.
    var iconCache = newMap();

    function icon(name, label) {
        var cacheKey = name + '\u0000' + (label || '');
        if (!iconCache[cacheKey]) { iconCache[cacheKey] = buildIcon(name, label); }
        return iconCache[cacheKey].cloneNode(true);
    }

    function buildIcon(name, label) {
        var svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 16 16');
        svg.setAttribute('width', '16');
        svg.setAttribute('height', '16');
        svg.setAttribute('class', 'ea-icon ea-icon-' + name);
        svg.setAttribute('focusable', 'false');
        if (label) {
            svg.setAttribute('role', 'img');
            svg.setAttribute('aria-label', label);
            var title = document.createElementNS(SVG_NS, 'title');
            title.textContent = label;
            svg.appendChild(title);
        } else {
            svg.setAttribute('aria-hidden', 'true');
        }
        $.each(ICONS[name] || [], function (i, shape) {
            var node = document.createElementNS(SVG_NS, shape[0]);
            $.each(shape[1], function (attr, value) { node.setAttribute(attr, String(value)); });
            svg.appendChild(node);
        });
        return svg;
    }

    // ---------------------------------------------------------------- state

    // "system" is what splunkd reports for objects in etc/system.
    var SHARING_LABELS = { user: 'Private', app: 'This app', global: 'All apps', system: 'System' };
    var SHARING_CHOICES = [
        ['user', 'Keep private (owner only)'],
        ['app', 'This app only'],
        ['global', 'All apps (global)']
    ];

    var state = {
        data: null,
        byKey: newMap(),       // object key -> object
        typeLabels: newMap(),  // type id -> label
        apps: newMap(),        // app name -> app
        pending: newMap(),     // object key -> {moveTo, copyTo, acl, del, disabled (true, false or null), settings: {name: {value, previous}}}
        // Staged clones: new object key -> {key, type, ns, app, name, source, sourceName}. Apart from
        // pending: one object can have several (name_clone1, name_clone2), and pending holds one entry per object.
        clones: newMap(),
        newApps: newMap(),     // app name -> {name, label, visible, description, author, version, cloneOf}
        // Staged changes to an existing app's own permissions: app name -> {sharing, read, write}.
        // Apart from pending, which is keyed by object. The owner is not staged: the server keeps the app's own.
        appAcls: newMap(),
        helpOpen: false,       // How this page works is open (kept for the visit, never stored)
        // The object panel's sections that are open, for every object's panel. Permissions and Settings start
        // collapsed (the owner's choice); kept for the visit like helpOpen, never stored.
        panelSections: { place: true, perms: false, settings: false },
        restartNotice: false,  // splunkd asked for a restart after an Apply
        selected: newMap(),    // object key -> true
        details: newMap(),     // object key -> settings from the server, or 'loading' / {error}
        showAllSettings: newMap(),  // object key -> true to list inherited settings too
        settingFilter: newMap(),    // object key -> text filtering the panel's settings
        showDefault: newMap(),      // object key + NUL + setting -> true to show the value it hides
        capRefusal: null,           // the request-cap refusal, shown in the panel (it covers the message area)
        settingEdit: null,          // {key, name, value, original}: the setting being edited in the panel
        settingAdd: newMap(),       // object key -> {name, value}: the "add a setting" draft
        filter: '',            // object name filter the grid shows
        appFilter: '',         // app name or label filter the grid shows
        filterDraft: '',       // what the field holds: becomes filter once typing pauses
        // The Owner, Sharing and State menus: a choice made at once, with no draft. ownerFilter is 'any',
        // 'missing' (owner no longer exists) or 'user:<name>'; sharingFilter is 'any' or a sharing id;
        // stateFilter is 'any', 'disabled' or 'enabled'.
        ownerFilter: 'any',
        sharingFilter: 'any',
        stateFilter: 'any',
        knownUsers: newMap(),  // lower-cased user name -> true (the users Splunk listed)
        owners: [],            // the distinct owners of the listed objects, sorted
        hasSystemSharing: false,
        appFilterDraft: '',
        types: null,           // type id -> true for the types on show (set on first load)
        typesOpen: false,      // the type menu is open
        // The tab on show: 'apps' or 'conf'. #precedence in the URL opens the
        // second, so the view can be linked to.
        tab: window.location.hash === '#precedence' ? 'conf' : 'apps',
        conf: {
            list: null,        // conf file names, once loaded
            name: 'props',     // the conf file on show
            data: null,        // its precedence model
            loading: false,
            error: null,
            filter: '',        // stanza name filter
            app: '',           // only stanzas this app sets something in
            all: false,        // include stanzas without conflicts
            open: Object.create(null),     // stanza -> true when expanded
            single: Object.create(null),   // stanza -> true to show settings set once
            // Set by "Show in Configuration precedence": the stanza to list first, expand and
            // focus. Any change of file, filter, app or Reload ends it.
            focus: null,           // {conf, stanza}
            focusPending: false,   // move keyboard focus to that stanza once it is drawn
            missing: null          // {conf, stanza}: the object's file is not in the file list
        },
        showBuiltin: false,
        // The Apps tab as boxes or as one sortable table. Not remembered between page loads, like
        // showBuiltin (owner's decision): Boxes is where every visit starts.
        view: 'boxes',
        tableSort: { column: 'name', dir: 'asc' },
        // Not remembered between page loads, like showBuiltin (owner's decision).
        hideEmpty: true,       // hide apps that list no object, with or without a filter applied
        // "Show selected only": list just the ticked objects, whatever the filters say. Not remembered between
        // page loads, and turned off by render() whenever nothing is selected (see there).
        selectedOnly: false,
        panel: null,          // {mode: 'object', key}, {mode: 'bulk'}, {mode: 'appperms', app} or {mode: 'newapp', cloneOf, draft}
        busy: false,
        message: null,         // {kind: 'error' | 'success' | 'info', lines: [..]}
        dragKeys: null
    };

    function keys(map) {
        var list = [];
        var name;
        for (name in map) { list.push(name); }
        return list;
    }

    function plural(count, one, many) {
        return count + ' ' + (count === 1 ? one : (many || one + 's'));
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
            return 'Request failed with HTTP ' + xhr.status + '. Reload to try again; if it keeps ' +
                'failing, see easyadmin.log on the search head.';
        }
        return 'Could not reach Splunk.';
    }

    function sameList(a, b) {
        if (a.length !== b.length) { return false; }
        var seen = newMap();
        $.each(a, function (i, item) { seen[item] = true; });
        for (var i = 0; i < b.length; i += 1) {
            if (!seen[b[i]]) { return false; }
        }
        return true;
    }

    // ------------------------------------------------------------- pending

    function currentAcl(obj) {
        return { sharing: obj.sharing, owner: obj.owner, read: obj.read.slice(), write: obj.write.slice() };
    }

    function sameAcl(a, b) {
        if (a.sharing !== b.sharing || a.owner !== b.owner) { return false; }
        if (a.sharing === 'user') { return true; }   // a private object has no role permissions
        return sameList(a.read, b.read) && sameList(a.write, b.write);
    }

    // The object's ACL as it will be once pending changes apply.
    function aclOf(obj) {
        var pending = state.pending[obj.key];
        return pending && pending.acl ? pending.acl : currentAcl(obj);
    }

    function appOf(obj) {
        var pending = state.pending[obj.key];
        return pending && pending.moveTo ? pending.moveTo : obj.app;
    }

    // Store one object's staged edits, dropping any that match what it is now.
    function setPending(obj, edits) {
        var pending = state.pending[obj.key] ||
            { moveTo: null, copyTo: null, acl: null, del: false, disabled: null, settings: null };
        if ('moveTo' in edits) {
            pending.moveTo = edits.moveTo === obj.app ? null : edits.moveTo;
            if (pending.moveTo) { pending.copyTo = null; }   // moved or copied, not both
        }
        if ('copyTo' in edits) {
            pending.copyTo = edits.copyTo === obj.app ? null : edits.copyTo;
            // A copy and a disable together would leave it unclear which of the two is disabled.
            if (pending.copyTo) { pending.moveTo = null; pending.disabled = null; }
        }
        if ('disabled' in edits) {
            // Staging the state the object is already in is no change: it drops a staged opposite.
            pending.disabled = typeof edits.disabled === 'boolean' && edits.disabled !== obj.disabled ?
                edits.disabled : null;
            if (pending.disabled !== null) { pending.copyTo = null; }
        }
        if ('acl' in edits) { pending.acl = edits.acl && !sameAcl(edits.acl, currentAcl(obj)) ? edits.acl : null; }
        if ('del' in edits) { pending.del = !!edits.del; }
        if ('settings' in edits) { pending.settings = edits.settings && size(edits.settings) ? edits.settings : null; }
        if (pending.del) {
            pending.moveTo = null; pending.copyTo = null; pending.acl = null; pending.settings = null;
            pending.disabled = null;
        }
        if (pending.moveTo || pending.copyTo || pending.acl || pending.del || pending.settings ||
                typeof pending.disabled === 'boolean') {
            state.pending[obj.key] = pending;
        } else {
            delete state.pending[obj.key];
        }
    }

    // An app's own permissions: what splunkd reports now, and what is staged.
    function currentAppAcl(app) {
        return { sharing: app.sharing, read: app.read.slice(), write: app.write.slice() };
    }

    function sameAppAcl(a, b) {
        return a.sharing === b.sharing && sameList(a.read, b.read) && sameList(a.write, b.write);
    }

    // The app's permissions as they will be once the staged change applies.
    function appAclOf(app) {
        return state.appAcls[app.name] || currentAppAcl(app);
    }

    // Stage an app's permissions, dropping the entry when it matches what the app has now.
    function setAppAcl(app, acl) {
        if (sameAppAcl(acl, currentAppAcl(app))) {
            delete state.appAcls[app.name];
        } else {
            state.appAcls[app.name] = { sharing: acl.sharing, read: acl.read.slice(), write: acl.write.slice() };
        }
    }

    // An app as people see it: its label, with the directory name when different.
    // In quotes, so a name reads as a name inside a message.
    function appText(name) {
        var app = state.apps[name];
        return app && app.label !== name ? quoted(app.label) + ' (' + name + ')' : quoted(name);
    }

    // "1 object ships in its app's..." / "2 objects ship in their apps'...".
    function lockedText(count, what) {
        return plural(count, 'object') + (count === 1 ? ' ships in its app\'s' : ' ship in their apps\'') +
            ' default folder and cannot be ' + what + '; ' + (count === 1 ? 'it was' : 'they were') + ' left as ' +
            (count === 1 ? 'it is' : 'they are') + '.';
    }

    // False when ``app`` already holds an object of this type and name, so
    // a move or copy there would be refused at Apply.
    function clashFree(obj, app) {
        if (app === obj.app) { return true; }
        var key = [obj.type, obj.ns, app, obj.name].join('\u0000');
        return !state.byKey[key] && !state.clones[key];
    }

    // -------------------------------------------------- disable and enable

    function hasToggle(pending) {
        return !!pending && typeof pending.disabled === 'boolean';
    }

    // Why an object cannot be disabled or enabled, in words (model: toggle_reason).
    function toggleReason(obj) {
        if (obj.toggle_reason === 'type') {
            return 'Splunk cannot disable or enable objects of this type through its REST API.' +
                (obj.type === 'datamodel' ? ' It lists the action for data models but refuses it.' : '');
        }
        if (obj.toggle_reason === 'not_offered') {
            // Navigation menus are refused by type first, so only dashboards are named here.
            return 'Splunk does not offer to disable or enable this object. Some objects that ship in an app\'s ' +
                'default folder, such as dashboards, are like this.';
        }
        return 'Your account cannot change this object.';
    }

    // Stage a disable (``disabled`` true) or an enable of the given objects, and say what was left alone and
    // why: nothing is refused as a whole. Objects already in that state are not staged (staging what an
    // object is now is no change), so a mixed selection works.
    function stageToggle(objectKeys, disabled) {
        var word = disabled ? 'disabled' : 'enabled';
        var staged = 0;
        var already = 0;
        var dropped = 0;
        var replaced = 0;
        var deleting = 0;
        var cannot = { type: 0, not_offered: 0, no_write: 0 };
        $.each(objectKeys, function (i, objKey) {
            var obj = state.byKey[objKey];
            if (!obj) { return; }
            var before = state.pending[obj.key];
            if (before && before.del) { deleting += 1; return; }
            if (!obj.toggleable) { cannot[obj.toggle_reason] = (cannot[obj.toggle_reason] || 0) + 1; return; }
            if (obj.disabled === disabled) {
                // Already so. A staged opposite is dropped: the object ends up as it is now.
                if (hasToggle(before)) { dropped += 1; setPending(obj, { disabled: null }); } else { already += 1; }
                return;
            }
            if (before && before.copyTo) { replaced += 1; }
            setPending(obj, { disabled: disabled });
            staged += 1;
        });
        var lines = [];
        if (staged) {
            lines.push('Staged ' + plural(staged, 'object') + ' to be ' + word + '. Apply to ' +
                (disabled ? 'disable' : 'enable') + (staged === 1 ? ' it.' : ' them.'));
        }
        if (replaced) {
            lines.push('This replaced ' + plural(replaced, 'staged copy', 'staged copies') +
                ': a copy cannot be disabled or enabled in the same Apply.');
        }
        if (dropped) {
            lines.push('Dropped the staged ' + (disabled ? 'enable' : 'disable') + ' of ' + plural(dropped, 'object') +
                ': ' + (dropped === 1 ? 'it is' : 'they are') + ' ' + word + ' already.');
        }
        if (already) { lines.push(already + (already === 1 ? ' was' : ' were') + ' already ' + word + '.'); }
        var their = function (n) { return n === 1 ? 'it' : 'them'; };
        var verb = disabled ? 'disabled' : 'enabled';
        if (cannot.type) {
            lines.push(plural(cannot.type, 'object') + ' cannot be ' + verb + ' here: ' + (cannot.type === 1 ? 'its' : 'their') + ' type cannot be ' +
                'disabled or enabled through Splunk\'s REST API (field extractions, data models and some others).');
        }
        if (cannot.not_offered) {
            lines.push(plural(cannot.not_offered, 'object') + ' cannot be ' + verb + ' here: Splunk does not offer ' +
                'to ' + (disabled ? 'disable' : 'enable') + ' ' + their(cannot.not_offered) + ' (some objects that ship in an app\'s ' +
                'default folder, such as dashboards, are like this).');
        }
        if (cannot.no_write) {
            lines.push(plural(cannot.no_write, 'object') + ' cannot be ' + verb + ' here: your account cannot ' +
                'change ' + their(cannot.no_write) + '.');
        }
        if (deleting) {
            lines.push(plural(deleting, 'object') + ' staged for deletion ' + (deleting === 1 ? 'was' : 'were') +
                ' left alone.');
        }
        return lines;
    }

    // ------------------------------------------------------------- clones
    //
    // "Clone in this app": a second object of the same type in the same app, named
    // <name>_clone1 (then 2, 3...), staged at once with nothing asked. Apply
    // makes it with the original's settings, owner, sharing and roles.

    // The lowest <name>_cloneK not taken. Taken means an object of this type in
    // this app in any namespace (a private one in another user's namespace
    // counts, as the page may not see it elsewhere), a staged clone there, or a
    // staged copy or move of an object of this type into the app. A macro's
    // trailing (N) is its argument count and must stay last: splunkd refuses
    // m_clone1 for m(1) as it does not match the count, and accepts m_clone1(1).
    function cloneName(obj) {
        var base = obj.name;
        var suffix = '';
        var counted = obj.type === 'macro' ? /^(.+?)(\(\d+\))$/.exec(obj.name) : null;
        if (counted) {
            base = counted[1];
            suffix = counted[2];
        }
        var taken = newMap();
        $.each(state.data.objects, function (i, other) {
            if (other.type === obj.type && other.app === obj.app) { taken[other.name] = true; }
        });
        $.each(keys(state.clones), function (i, key) {
            var clone = state.clones[key];
            if (clone.type === obj.type && clone.app === obj.app) { taken[clone.name] = true; }
        });
        $.each(keys(state.pending), function (i, key) {
            var pending = state.pending[key];
            var other = state.byKey[key];
            if (other && other.type === obj.type && (pending.copyTo === obj.app || pending.moveTo === obj.app)) {
                taken[other.name] = true;
            }
        });
        var count = 1;
        while (taken[base + '_clone' + count + suffix]) { count += 1; }
        return base + '_clone' + count + suffix;
    }

    function cloneBlocked(obj) {
        var pending = state.pending[obj.key];
        return !obj.cloneable || !!(pending && pending.del);
    }

    // Why an object cannot be copied, in words for the panel (model: copy_reason).
    function copyReason(obj) {
        if (obj.copy_reason === 'alertaction') {
            return 'An alert action cannot be copied: its script cannot be copied with it, and Splunk merges ' +
                'alert actions by name across apps. Move it instead.';
        }
        if (obj.copy_reason === 'global_tag') {
            return 'A tag shared with all apps cannot be copied: Splunk would not write the copy. Share it ' +
                'with its app only first, or move it.';
        }
        return 'Objects of this type cannot be copied.';
    }

    // Stage a clone of ``obj``; false (and a message) when it is refused.
    function stageClone(obj) {
        if (cloneBlocked(obj)) {
            state.message = { kind: 'info', lines: [quoted(obj.name) + ' cannot be cloned here.'] };
            return false;
        }
        if (size(state.pending) + size(state.clones) >= MAX_CHANGES) {
            state.message = { kind: 'error', lines: ['At most ' + MAX_CHANGES + ' objects can be changed at once. ' +
                'Apply or discard some first.'] };
            return false;
        }
        var name = cloneName(obj);
        var key = [obj.type, obj.ns, obj.app, name].join('\u0000');
        state.clones[key] = { key: key, type: obj.type, ns: obj.ns, app: obj.app, name: name,
            source: obj.key, sourceName: obj.name };
        state.message = { kind: 'info', lines: ['Staged a clone of ' + quoted(obj.name) + ' as ' + quoted(name) +
            ' in ' + appText(obj.app) + '. Apply to create it.'] };
        return true;
    }

    // The panel's version: says why and re-renders when there is a clash.
    function targetFree(obj, app) {
        if (clashFree(obj, app)) { return true; }
        state.message = { kind: 'info', lines: [appText(app) + ' already has an object of the same type and ' +
            'name, so ' + quoted(obj.name) + ' was not staged.'] };
        render();
        return false;
    }

    // Stage a move or a copy of each object to ``app`` and say what happened.
    // ``mode`` is 'move', 'copy' or 'auto': auto moves what can be moved and
    // copies what ships in a default folder (which cannot be moved).
    function stageTransfer(objectKeys, app, mode) {
        var moved = 0;
        var copied = 0;
        var refused = 0;
        var same = 0;
        var clash = [];
        var replaced = 0;
        var replacedToggles = 0;
        $.each(objectKeys, function (i, objKey) {
            var obj = state.byKey[objKey];
            if (!obj) { return; }
            if (obj.app === app) { same += 1; return; }
            var copy = mode === 'copy' || (mode === 'auto' && !obj.movable);
            if (copy ? !obj.copyable : !obj.movable) { refused += 1; return; }
            // The target already holds an object of this type and name: a
            // copy or move would be refused at Apply, so say so now.
            if (!clashFree(obj, app)) { clash.push(obj.name); return; }
            var before = state.pending[obj.key];
            if (before && (copy ? before.moveTo : before.copyTo)) { replaced += 1; }
            if (copy && before && typeof before.disabled === 'boolean') { replacedToggles += 1; }
            setPending(obj, copy ? { copyTo: app, del: false } : { moveTo: app, del: false });
            if (copy) { copied += 1; } else { moved += 1; }
        });
        var lines = [];
        if (moved) { lines.push('Staged a move of ' + plural(moved, 'object') + ' to ' + appText(app) + '.'); }
        if (copied) {
            lines.push('Staged a copy of ' + plural(copied, 'object') + ' into ' + appText(app) + '.' +
                (mode === 'auto' ? ' Objects that cannot be moved (in a default folder, or not movable by your ' +
                    'account) were copied instead.' : ''));
        }
        if (replaced) {
            lines.push('This replaced ' + plural(replaced, 'staged ' + (mode === 'copy' ? 'move' : 'copy'),
                'staged ' + (mode === 'copy' ? 'moves' : 'copies')) + ': an object is either moved or copied.');
        }
        if (replacedToggles) {
            lines.push('This replaced ' + plural(replacedToggles, 'staged disable or enable', 'staged disables or enables') +
                ': a copy cannot be disabled or enabled in the same Apply.');
        }
        if (moved || copied) { lines.push('Apply to make the changes.'); }
        if (clash.length) {
            lines.push(appText(app) + ' already has ' + (clash.length === 1 ? 'an object' : 'objects') + ' of the same ' +
                'type and name, so ' + (clash.length === 1 ? 'it was' : 'they were') + ' not staged: ' +
                quotedList(clash.slice(0, 5)) + (clash.length > 5 ? ' and ' + (clash.length - 5) + ' more' : '') + '.');
        }
        if (same && !moved && !copied && !refused) {
            lines.push('Nothing to do: ' + (same === 1 ? 'the object is' : 'the objects are') +
                ' already in ' + appText(app) + '.');
        }
        if (refused) {
            var them = refused === 1 ? 'it was left as it is.' : 'they were left as they are.';
            lines.push(mode === 'move' ? lockedText(refused, 'moved') : mode === 'copy' ?
                plural(refused, 'object') + (refused === 1 ? ' is' : ' are') + ' of a kind that cannot be copied ' +
                '(alert actions, and tags shared with all apps), so ' + them :
                plural(refused, 'object') + ' cannot be moved (a default folder, or your account\'s permissions), ' +
                'and ' + (refused === 1 ? 'its' : 'their') + ' type cannot be copied, so ' + them);
        }
        state.message = { kind: 'info', lines: lines };
    }

    // ------------------------------------------------------------ new apps
    //
    // Creating and cloning are staged like every other change: a new app is a
    // pending box that objects can be copied or moved into, and Apply creates
    // it first. The rules below mirror bin/easyadmin_apps_core.parse_new_apps,
    // which checks them again on the server.

    var APP_NAME_RE = /^[A-Za-z0-9_][A-Za-z0-9_.\-]*$/;
    var VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z.\-+]*$/;
    var APP_NAME_MAX = 100;
    var LABEL_MIN = 5;
    var LABEL_MAX = 80;
    var APP_TEXT_MAX = 1024;
    var VERSION_MAX = 64;
    var DEFAULT_VERSION = '1.0.0';
    var MAX_CHANGES = 2000;
    // Objects in one export; mirrors easyadmin_objects_export_core.MAX_EXPORT_OBJECTS, which refuses a
    // larger export with HTTP 400 (a unit test keeps the two equal).
    var MAX_EXPORT_OBJECTS = MAX_CHANGES;
    // The whole request body in UTF-8 bytes; mirrors easyadmin_apps_core.MAX_REQUEST_BYTES (through
    // easyadmin_common), which refuses a larger Apply with HTTP 413 (a unit test keeps the two equal).
    var MAX_REQUEST_BYTES = common.MAX_REQUEST_BYTES;
    var MAX_NEW_APPS = 20;
    var RESTART_NOTICE = 'Splunk asks for a restart to finish some of these changes. Restart it from ' +
        'Settings > Server controls when it suits your users; this page does not restart Splunk.';

    // The apps from the server plus the pending ones, as app-like entries.
    function appList() {
        var list = state.data.apps.slice();
        $.each(keys(state.newApps), function (i, name) {
            var spec = state.newApps[name];
            var source = spec.cloneOf && state.apps[spec.cloneOf];
            list.push({ name: name, label: spec.label, builtin: false, visible: spec.visible, disabled: false,
                version: spec.version, target: true, pending: true,
                cloneOf: spec.cloneOf ? (source ? source.label : spec.cloneOf) : null });
        });
        return list.sort(function (a, b) {
            var x = a.label.toLowerCase();
            var y = b.label.toLowerCase();
            return x < y ? -1 : x > y ? 1 : (a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1);
        });
    }

    function syncApps() {
        // Build the list first: a pending clone looks its source up in the old map.
        var list = appList();
        state.apps = newMap();
        $.each(list, function (i, app) { state.apps[app.name] = app; });
    }

    function appNameTaken(name) {
        var lower = name.toLowerCase();
        var found = lower === 'system';
        $.each(appList(), function (i, app) {
            if (app.name.toLowerCase() === lower) { found = true; }
        });
        return found;
    }

    // The reason each field is not acceptable, as {field: text}; {} when valid.
    function newAppProblems(draft) {
        var problems = {};
        var name = $.trim(draft.name);
        var label = $.trim(draft.label);
        if (!name) {
            problems.name = 'Enter an app ID.';
        } else if (name.length > APP_NAME_MAX) {
            problems.name = 'The app ID can be at most ' + APP_NAME_MAX + ' characters.';
        } else if (!APP_NAME_RE.test(name)) {
            problems.name = 'Use letters, digits, "_", "-" and ".", starting with a letter, digit or "_".';
        } else if (appNameTaken(name)) {
            problems.name = 'An app with this ID already exists (IDs are compared ignoring case).';
        }
        if (!label) {
            problems.label = 'Enter a label.';
        } else if (label.length < LABEL_MIN || label.length > LABEL_MAX) {
            problems.label = 'The label must be ' + LABEL_MIN + ' to ' + LABEL_MAX + ' characters.';
        } else if (label.toLowerCase().indexOf('splunk for') === 0) {
            problems.label = 'The label cannot start with "Splunk for".';
        }
        var version = $.trim(draft.version) || DEFAULT_VERSION;
        if (version.length > VERSION_MAX || !VERSION_RE.test(version)) {
            problems.version = 'Use letters, digits, ".", "-" and "+", starting with a letter or digit.';
        }
        if ($.trim(draft.description).length > APP_TEXT_MAX) {
            problems.description = 'The description can be at most ' + APP_TEXT_MAX + ' characters.';
        }
        if ($.trim(draft.author).length > APP_TEXT_MAX) {
            problems.author = 'The author can be at most ' + APP_TEXT_MAX + ' characters.';
        }
        return problems;
    }

    // A free app ID based on ``base`` (name_copy, name_copy_2, ...).
    function freeAppName(base) {
        var name = base.slice(0, APP_NAME_MAX - 6);
        var tries = 1;
        var candidate = name;
        while (appNameTaken(candidate)) {
            tries += 1;
            candidate = name + '_' + tries;
        }
        return candidate;
    }

    function newAppDraft(sourceName) {
        var source = sourceName ? state.apps[sourceName] : null;
        if (!source) {
            return { name: '', label: '', visible: true, description: '', author: state.data.user || '',
                version: DEFAULT_VERSION };
        }
        return { name: freeAppName(source.name + '_copy'),
            label: source.label.slice(0, LABEL_MAX - ' (copy)'.length) + ' (copy)',
            visible: true, description: source.description || '',
            author: source.author || state.data.user || '', version: DEFAULT_VERSION };
    }

    // Objects of ``source`` that a clone copies: all of them, whatever the
    // filters show, except those with a staged move, copy or delete.
    function cloneCandidates(source) {
        var copy = [];
        var left = newMap();
        var skipped = 0;
        var navDefault = false;
        $.each(state.data.objects, function (i, obj) {
            if (obj.app !== source) { return; }
            if (!obj.copyable) {
                var label = state.typeLabels[obj.type] || obj.type;
                left[label] = (left[label] || 0) + 1;
                return;
            }
            // A new app is made from a template that already has this menu, and a
            // copy never overwrites: leave the source's out and say so.
            if (obj.type === 'nav' && obj.name === 'default') { navDefault = true; return; }
            var before = state.pending[obj.key];
            if (before && (before.moveTo || before.copyTo || before.del)) { skipped += 1; return; }
            copy.push(obj);
        });
        return { copy: copy, left: left, skipped: skipped, navDefault: navDefault };
    }

    function stageNewApp(draft, cloneOf) {
        var spec = { name: $.trim(draft.name), label: $.trim(draft.label), visible: !!draft.visible,
            description: $.trim(draft.description), author: $.trim(draft.author),
            version: $.trim(draft.version) || DEFAULT_VERSION, cloneOf: cloneOf || null };
        var lines = [];
        var plan = cloneOf ? cloneCandidates(cloneOf) : null;
        var staged = size(state.pending) + (plan ? plan.copy.length : 0);
        if (size(state.newApps) >= MAX_NEW_APPS) {
            state.message = { kind: 'error', lines: ['At most ' + MAX_NEW_APPS + ' new apps can be staged at once. ' +
                'Apply or discard some first.'] };
            return false;
        }
        if (staged > MAX_CHANGES) {
            state.message = { kind: 'error', lines: ['This clone would stage ' + plural(staged, 'object') +
                ', and at most ' + MAX_CHANGES + ' can be applied at once. Nothing was staged.'] };
            return false;
        }
        state.newApps[spec.name] = spec;
        syncApps();
        lines.push('Staged a new app ' + appText(spec.name) + '. Apply to create it.');
        if (plan) {
            $.each(plan.copy, function (i, obj) { setPending(obj, { copyTo: spec.name, del: false }); });
            lines.push('Staged a copy of ' + plural(plan.copy.length, 'object') + ' from ' + appText(cloneOf) + '.');
            var leftTypes = keys(plan.left);
            if (leftTypes.length) {
                lines.push('Left out, because splunkd cannot copy them: ' + $.map(leftTypes.sort(), function (label) {
                    return plural(plan.left[label], label.toLowerCase());
                }).join(', ') + '.');
            }
            if (plan.navDefault) {
                lines.push('The new app keeps the template\'s own navigation menu "default"; the source\'s was not copied.');
            }
            if (plan.skipped) {
                lines.push(plural(plan.skipped, 'object') + (plan.skipped === 1 ? ' was' : ' were') +
                    ' not copied because ' + (plan.skipped === 1 ? 'it has' : 'they have') +
                    ' a staged move, copy or deletion already.');
            }
        }
        state.message = { kind: 'info', lines: lines };
        return true;
    }

    // Drop a pending app and every staged move or copy into it.
    function discardNewApp(name) {
        var into = $.grep(keys(state.pending), function (objKey) {
            var pending = state.pending[objKey];
            return pending.moveTo === name || pending.copyTo === name;
        });
        if (!state.newApps[name] || state.busy) { return; }
        if (into.length && !window.confirm('Discard the new app ' + appText(name) + ' and the staged changes ' +
                'that put ' + plural(into.length, 'object') + ' into it? Nothing has been applied yet.')) {
            return;
        }
        $.each(into, function (i, objKey) {
            var obj = state.byKey[objKey];
            var pending = state.pending[objKey];
            if (!obj) { return; }
            setPending(obj, pending.moveTo === name ? { moveTo: obj.app } : { copyTo: obj.app });
        });
        var text = appText(name);
        delete state.newApps[name];
        syncApps();
        state.message = { kind: 'info', lines: ['Discarded the new app ' + text + (into.length ? ' and ' +
            plural(into.length, 'staged change') + ' into it' : '') + '.'] };
        render();
        var $found = $root.find('[data-fid="apply"]');
        if ($found.length) { $found[0].focus(); }
    }

    // What is staged, for the Apply and Discard buttons and the tab: objects and apps.
    function stagedText() {
        var parts = [];
        if (size(state.newApps)) { parts.push(plural(size(state.newApps), 'app')); }
        if (size(state.pending)) { parts.push(plural(size(state.pending), 'object')); }
        if (size(state.clones)) { parts.push(plural(size(state.clones), 'clone')); }
        if (size(state.appAcls)) { parts.push('the permissions of ' + plural(size(state.appAcls), 'app')); }
        return parts.join(' and ');
    }

    function collectAppAcls() {
        return $.map(keys(state.appAcls), function (name) {
            var acl = state.appAcls[name];
            return { app: name, sharing: acl.sharing, read: acl.read, write: acl.write };
        });
    }

    function collectNewApps() {
        return $.map(keys(state.newApps), function (name) {
            var spec = state.newApps[name];
            return { name: spec.name, label: spec.label, visible: spec.visible, description: spec.description,
                author: spec.author, version: spec.version };
        });
    }

    function collectChanges() {
        var changes = [];
        $.each(keys(state.pending), function (i, objKey) {
            var obj = state.byKey[objKey];
            var pending = state.pending[objKey];
            if (!obj) { return; }
            var change = { type: obj.type, ns: obj.ns, app: obj.app, name: obj.name };
            if (pending.del) {
                change['delete'] = true;
            } else {
                if (pending.moveTo) { change.move_to = pending.moveTo; }
                if (pending.copyTo) { change.copy_to = pending.copyTo; }
                if (hasToggle(pending)) { change.disabled = pending.disabled; }
                if (pending.acl) {
                    change.acl = { sharing: pending.acl.sharing, owner: pending.acl.owner,
                        read: pending.acl.read, write: pending.acl.write };
                }
                if (pending.settings) {
                    // ``previous`` lets the server refuse an edit whose setting
                    // changed since this page read it.
                    change.settings = $.map(keys(pending.settings), function (name) {
                        var staged = pending.settings[name];
                        return { name: name, value: staged.value, previous: staged.previous };
                    });
                }
            }
            changes.push(change);
        });
        // A clone is its own entry, named for the original; the server makes it first.
        $.each(keys(state.clones), function (i, cloneKey) {
            var clone = state.clones[cloneKey];
            if (!state.byKey[clone.source]) { return; }
            changes.push({ type: clone.type, ns: clone.ns, app: clone.app, name: clone.sourceName,
                clone_as: clone.name });
        });
        return changes;
    }

    // The body Apply sends. Measured and sent from this one function, so the
    // size the page checks at staging is the size the server counts.
    function requestBody() {
        return JSON.stringify({ apps: collectNewApps(), changes: collectChanges(), app_acls: collectAppAcls() });
    }

    function requestBytes() {
        return common.requestBytes(requestBody());
    }

    // The cap in words: in MB under the real cap, in bytes under one lowered by the test hook
    // (which may be under 0.1 MB).
    function limitText(limit) {
        return limit === MAX_REQUEST_BYTES ? megabytes(limit) : limit + ' bytes';
    }

    // Run a staging ``action``; if it takes the whole request over the cap,
    // put the staged state back as it was, say why, and return false. The
    // caller re-renders either way. Discards never come here: they shrink
    // the request, and a reload must not drop staged work.
    function withinCap(action) {
        var pending = newMap();
        $.each(keys(state.pending), function (i, objKey) {
            pending[objKey] = $.extend({}, state.pending[objKey]);
        });
        var newApps = newMap();
        $.each(keys(state.newApps), function (i, name) { newApps[name] = state.newApps[name]; });
        var clones = newMap();
        $.each(keys(state.clones), function (i, key) { clones[key] = state.clones[key]; });
        var appAcls = newMap();
        $.each(keys(state.appAcls), function (i, name) { appAcls[name] = state.appAcls[name]; });
        state.capRefusal = null;
        action();
        var limit = requestLimit();
        var bytes = requestBytes();
        if (bytes <= limit) { return true; }
        state.pending = pending;
        state.newApps = newApps;
        state.clones = clones;
        state.appAcls = appAcls;
        syncApps();
        var text = 'Not staged: this would make the staged changes ' + sizeText(bytes, limit) +
            ', and one Apply can send at most ' + limitText(limit) + '. Apply what is staged first, then ' +
            'stage the rest.';
        state.message = { kind: 'error', lines: [text] };
        // The side panel covers the page's message area, so it shows the
        // refusal too, where the person is working.
        state.capRefusal = text;
        return false;
    }

    // ---------------------------------------------------------------- data

    function index(data) {
        state.byKey = newMap();
        state.typeLabels = newMap();
        state.apps = newMap();
        $.each(data.types, function (i, type) { state.typeLabels[type.id] = type.label; });
        $.each(data.apps, function (i, app) { state.apps[app.name] = app; });
        $.each(data.objects, function (i, obj) { state.byKey[obj.key] = obj; });
        // Built once per load, not per redraw: the filters read them for every object.
        state.knownUsers = newMap();
        $.each(data.users, function (i, user) { state.knownUsers[user.toLowerCase()] = true; });
        var seen = newMap();
        state.owners = [];
        state.hasSystemSharing = false;
        $.each(data.objects, function (i, obj) {
            var lower = obj.owner.toLowerCase();
            if (!seen[lower]) {
                seen[lower] = true;
                state.owners.push(obj.owner);
            }
            if (obj.sharing === 'system') { state.hasSystemSharing = true; }
        });
        state.owners.sort(function (a, b) {
            var x = a.toLowerCase();
            var y = b.toLowerCase();
            return x < y ? -1 : x > y ? 1 : 0;
        });
        // The option is not offered to a caller whose users list is partial; a choice made before a
        // reload under other rights must not stay on.
        if (state.ownerFilter === 'missing' && !data.users_complete) { state.ownerFilter = 'any'; }
        syncApps();
    }

    // Reads the saved theme preference, reloads in that theme if Splunk drew the other one,
    // and only then loads the data.
    function start() {
        common.start($root, function () {
            state.busy = true;
            render();
        }, load);
    }

    function load() {
        state.busy = true;
        state.busyText = state.data ? 'Reloading apps and knowledge objects...' : null;
        render();
        $.ajax({
            url: ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json' },
            cache: false
        }).done(function (data) {
            state.data = data;
            index(data);
            if (!state.types) { state.types = commonTypes(); }
            if (state.tab === 'conf' && !state.conf.data && !state.conf.loading) {
                setTimeout(loadConf, 0);
            }
            state.details = newMap();
            // An app staged here that now exists (created elsewhere, since)
            // is dropped with what was staged into it: copying into someone
            // else's app is not what was asked for.
            var staleApps = [];
            $.each(keys(state.newApps), function (i, name) {
                var lower = name.toLowerCase();
                if ($.grep(data.apps, function (app) { return app.name.toLowerCase() === lower; }).length) {
                    staleApps.push(name);
                    delete state.newApps[name];
                    $.each(keys(state.pending), function (j, objKey) {
                        var pending = state.pending[objKey];
                        if (pending.moveTo === name || pending.copyTo === name) { delete state.pending[objKey]; }
                    });
                }
            });
            if (staleApps.length) {
                syncApps();
                state.message = { kind: 'info', lines: ['The staged new ' + (staleApps.length === 1 ? 'app' : 'apps') +
                    ' ' + quotedList(staleApps) + ' now exist' + (staleApps.length === 1 ? 's' : '') +
                    ', so ' + (staleApps.length === 1 ? 'it was' : 'they were') + ' dropped with the changes ' +
                    'staged into ' + (staleApps.length === 1 ? 'it' : 'them') + '.'] };
            }
            // Staged changes for objects that no longer exist where they were
            // (moved, renamed or deleted elsewhere) cannot be applied.
            var dropped = 0;
            $.each(keys(state.pending), function (i, objKey) {
                var obj = state.byKey[objKey];
                if (!obj) {
                    delete state.pending[objKey];
                    dropped += 1;
                } else {
                    var pending = state.pending[objKey];
                    setPending(obj, { moveTo: pending.moveTo || obj.app, copyTo: pending.copyTo || obj.app,
                        acl: pending.acl, del: pending.del, disabled: hasToggle(pending) ? pending.disabled : null });
                }
            });
            // A staged clone whose original has gone, or whose name now exists
            // (an earlier Apply made it, or someone else did), would be refused.
            var droppedClones = 0;
            $.each(keys(state.clones), function (i, cloneKey) {
                if (!state.byKey[state.clones[cloneKey].source] || state.byKey[cloneKey]) {
                    delete state.clones[cloneKey];
                    droppedClones += 1;
                }
            });
            // Staged app permissions for an app that is gone, or that the
            // account can no longer change, cannot be applied; the rest are
            // set again so one that now matches the app is dropped.
            var droppedAcls = 0;
            $.each(keys(state.appAcls), function (i, name) {
                var staged = state.appAcls[name];
                var app = state.apps[name];
                delete state.appAcls[name];
                if (!app || !app.can_change_perms) {
                    droppedAcls += 1;
                } else {
                    setAppAcl(app, staged);
                }
            });
            $.each(keys(state.selected), function (i, objKey) {
                if (!state.byKey[objKey]) { delete state.selected[objKey]; }
            });
            if (state.panel && state.panel.mode === 'object' && !state.byKey[state.panel.key]) {
                state.panel = null;
            }
            if (state.panel && state.panel.mode === 'appperms' &&
                    !(state.apps[state.panel.app] && state.apps[state.panel.app].can_change_perms)) {
                state.panel = null;
            }
            if (dropped || droppedClones || droppedAcls) {
                var lines = state.message ? state.message.lines.slice() : [];
                if (dropped) {
                    lines.push(plural(dropped, 'staged change was', 'staged changes were') +
                        ' dropped because the object no longer exists where it was.');
                }
                if (droppedClones) {
                    lines.push(plural(droppedClones, 'staged clone was', 'staged clones were') +
                        ' dropped because the original is gone or an object of that name now exists.');
                }
                if (droppedAcls) {
                    lines.push(plural(droppedAcls, 'staged app permission change was', 'staged app permission changes were') +
                        ' dropped because the app is gone or your account can no longer change its permissions.');
                }
                state.message = { kind: state.message ? state.message.kind : 'info', lines: lines };
            }
        }).fail(function (xhr) {
            state.message = common.readFailed(state.message, 'apps', 'page',
                (state.message ? '' : 'Could not load the apps. ') + errorText(xhr));
        }).always(function () {
            state.busy = false;
            render();
        });
    }

    function loadDetails(obj) {
        if (state.details[obj.key]) { return; }
        state.details[obj.key] = 'loading';
        $.ajax({
            url: ENDPOINT,
            type: 'GET',
            dataType: 'json',
            data: { output_mode: 'json', type: obj.type, ns: obj.ns, app: obj.app, name: obj.name },
            cache: false
        }).done(function (details) {
            state.details[obj.key] = details;
        }).fail(function (xhr) {
            state.details[obj.key] = { error: errorText(xhr) };
            // The error must not sit in a collapsed section. Opened here, once, when it happens: never
            // forced at draw time, which would make the heading button seem dead.
            if (state.panel && state.panel.key === obj.key) { state.panelSections.settings = true; }
        }).always(function () {
            if (state.panel && state.panel.key === obj.key) { renderPanel(); }
        });
    }

    function apply() {
        var changes = collectChanges();
        var newApps = collectNewApps();
        var appAcls = collectAppAcls();
        if (!changes.length && !newApps.length && !appAcls.length) { return; }
        var moves = 0;
        var copies = 0;
        var acls = 0;
        var edits = 0;
        var deletes = 0;
        var clones = 0;
        var disables = 0;
        var enables = 0;
        $.each(changes, function (i, change) {
            if (change.disabled === true) { disables += 1; }
            if (change.disabled === false) { enables += 1; }
            if (change.clone_as) { clones += 1; }
            if (change['delete']) { deletes += 1; }
            if (change.settings) { edits += 1; }
            if (change.move_to) { moves += 1; }
            if (change.copy_to) { copies += 1; }
            if (change.acl) { acls += 1; }
        });
        var parts = [];
        if (newApps.length) { parts.push('create ' + plural(newApps.length, 'app')); }
        if (clones) { parts.push('clone ' + plural(clones, 'object')); }
        if (moves) { parts.push('move ' + plural(moves, 'object')); }
        if (copies) { parts.push('copy ' + plural(copies, 'object') + ' into another app'); }
        if (edits) { parts.push('change settings of ' + plural(edits, 'object')); }
        if (acls) { parts.push('change the permissions of ' + plural(acls, 'object')); }
        if (disables) { parts.push('disable ' + plural(disables, 'object')); }
        if (enables) { parts.push('enable ' + plural(enables, 'object')); }
        if (deletes) { parts.push('delete ' + plural(deletes, 'object')); }
        if (appAcls.length) {
            parts.push('change the permissions of ' + plural(appAcls.length, 'app') + ': ' +
                $.map(appAcls, function (acl) { return appText(acl.app); }).join(', '));
        }
        var prompt = 'Apply changes to ' + stagedText() + ': ' + parts.join(', ') + '?';
        if (deletes) {
            prompt += '\n\nDeleting cannot be undone.';
        }
        // Removing every read role hides the app from everyone, so each one is named.
        $.each(appAcls, function (i, acl) {
            if (!acl.read.length) { prompt += '\n\nNo role will have read access to ' + appText(acl.app) + '.'; }
        });
        if (!window.confirm(prompt)) {
            return;
        }

        state.busy = true;
        state.busyText = 'Applying ' + plural(changes.length + newApps.length + appAcls.length, 'change') + '...';
        state.message = null;
        render();
        $.ajax({
            url: ENDPOINT + '?output_mode=json',
            type: 'POST',
            contentType: 'application/json',
            data: requestBody(),
            dataType: 'json',
            // Splunk Web rejects a state-changing request without its CSRF token.
            headers: {
                'X-Splunk-Form-Key': splunkUtil.getFormKey(),
                'X-Requested-With': 'XMLHttpRequest'
            }
        }).done(function (body) {
            var failures = [];
            var appLines = [];
            var copiesInstead = 0;
            var aclOnOriginal = [];
            var aclLines = [];
            // An app that was created is a real app now; one that was not
            // stays staged, with its copies, so Apply can try again.
            $.each(body.apps || [], function (i, result) {
                if (result.status === 'error') {
                    failures.push(result.message);
                } else {
                    appLines.push(result.message);
                    delete state.newApps[result.name];
                }
            });
            syncApps();
            // An app's permission change that was written is no longer staged;
            // one splunkd refused stays, to retry or to undo.
            $.each(body.app_acls || [], function (i, result) {
                if (result.status === 'error') {
                    failures.push(result.message);
                } else {
                    aclLines.push(result.message);
                    delete state.appAcls[result.app];
                }
            });
            if (body.restart_required) { state.restartNotice = true; }
            $.each(body.results || [], function (i, result) {
                var obj = state.byKey[result.key];
                var pending = state.pending[result.key];
                if (result.status !== 'error') {
                    // A clone's key is the new object's, so one of these is a staged clone.
                    delete state.pending[result.key];
                    delete state.clones[result.key];
                    delete state.selected[result.key];
                    return;
                }
                // The move was refused (the object ships in a default
                // folder) and it can be copied: stage a copy to the same app.
                // The page does this itself, so the server's advice to copy
                // it is left out of the message.
                if (result.copy_instead && pending && pending.moveTo) {
                    pending.copyTo = pending.moveTo;
                    pending.moveTo = null;
                    copiesInstead += 1;
                    if (pending.acl) { aclOnOriginal.push(obj ? obj.name : result.key); }
                    failures.push(result.message.replace(/ Copy it instead\.$/, ''));
                } else {
                    failures.push(result.message);
                }
                // The settings were written but a later step failed: keep only
                // what is left to retry, or Apply would write them again.
                if (result.settings_applied && pending) {
                    pending.settings = null;
                    if (!pending.moveTo && !pending.copyTo && !pending.acl && !pending.del && !hasToggle(pending)) {
                        delete state.pending[result.key];
                    }
                }
                // The permissions were written even though a later step failed: do not write them again.
                if (result.acl_applied && pending) {
                    pending.acl = null;
                    if (!pending.moveTo && !pending.copyTo && !pending.del && !hasToggle(pending) &&
                            !pending.settings) {
                        delete state.pending[result.key];
                    }
                }
                // Copied, but a later step failed: the copy exists, so stop
                // staging it and keep only what is left to retry.
                if (result.copied_to && pending) {
                    pending.copyTo = null;
                    if (!pending.acl) { delete state.pending[result.key]; }
                }
                // Moved or re-shared but not finished: keep what is left (the permission edit, the
                // disable or enable), now addressed where the object is, so it can be retried.
                var nowKey = result.now_key ||
                    (result.moved_to && obj ? [obj.type, obj.ns, result.moved_to, obj.name].join('\u0000') : null);
                if (nowKey && nowKey !== result.key && pending) {
                    delete state.pending[result.key];
                    if (pending.acl || hasToggle(pending)) {
                        state.pending[nowKey] = { moveTo: null, copyTo: null, acl: pending.acl, del: false,
                            disabled: hasToggle(pending) ? pending.disabled : null, settings: null };
                    }
                }
            });
            // Applied, but Splunk could not be asked to check it: the message is a note, and every
            // note is shown, whatever else there is to say.
            var notes = $.map($.grep(body.results || [], function (r) {
                return r.status !== 'error' && r.unchecked;
            }), function (r) { return r.message; });
            if (body.failed) {
                state.message = { kind: 'error', lines: ['Applied ' + plural(body.applied, 'change') + '; ' +
                    plural(body.failed, 'item') + ' could not be changed and still show as staged:']
                    .concat(failures).concat($.map($.grep(body.results || [], function (r) {
                        return r.status === 'skipped';
                    }), function (r) { return r.message; })).concat(copiesInstead ? [plural(copiesInstead, 'move was', 'moves were') +
                        ' staged as a copy instead, because ' + (copiesInstead === 1 ? 'that object' : 'those objects') +
                        ' cannot be moved. Apply again to copy ' + (copiesInstead === 1 ? 'it.' : 'them.')] : [])
                    .concat(aclOnOriginal.length ? ['The staged permission change of ' +
                        quotedList(aclOnOriginal) + ' now applies to the original, which stays where ' +
                        'it is; set the copy\'s permissions after applying.'] : []).concat(notes) };
            } else {
                // Say what was done, object by object (the server words each one).
                // The notes are listed apart, so they are not told twice or cut off with the rest.
                var done = $.map($.grep(body.results || [], function (r) { return r.status !== 'error' && !r.unchecked; }),
                    function (r) { return r.message; });
                // An object already in the state asked for was skipped, not changed: it is told, not counted.
                var changed = $.grep(body.results || [], function (r) { return r.status === 'applied'; }).length;
                var heading = appLines.length ?
                    plural(appLines.length, 'app') + ' created' + (changed ? ', and changes applied to ' +
                        plural(changed, 'object') : '') + (aclLines.length ? ', and the permissions of ' +
                        plural(aclLines.length, 'app') + ' changed' : '') + ':' :
                    changed || (!aclLines.length && !done.length) ? 'Applied changes to ' + plural(changed, 'object') +
                        (aclLines.length ? ' and to the permissions of ' + plural(aclLines.length, 'app') : '') + ':' :
                        !aclLines.length ? 'Nothing needed to change:' :
                        'Changed the permissions of ' + plural(aclLines.length, 'app') + ':';
                state.message = { kind: notes.length ? 'info' : 'success',
                    lines: [heading].concat(appLines).concat(aclLines).concat(notes)
                    .concat(done.slice(0, 10))
                    .concat(done.length > 10 ? ['...and ' + (done.length - 10) + ' more.'] : []) };
            }
            load();
        }).fail(function (xhr) {
            state.busy = false;
            state.message = { kind: 'error', lines: ['Nothing was applied. ' + errorText(xhr)] };
            render();
        });
    }

    // ----------------------------------------------------------- filtering

    // The types users create day to day; the administrator's ones (navigation,
    // panels, time ranges...) are left for them to add from the type menu.
    function commonTypes() {
        var map = newMap();
        $.each(state.data.types, function (i, type) { if (type.common) { map[type.id] = true; } });
        return map;
    }

    function shownTypeCount() {
        return $.grep(state.data.types, function (type) { return state.types[type.id]; }).length;
    }

    // Accounts that own objects without being listed as users: never "no longer exists". Splunk does not
    // list them, and re-owning what runs as them could break it.
    var NEVER_MISSING_OWNERS = { 'nobody': true, 'splunk-system-user': true };

    // Only when the users list is complete (the server says so: users_complete). Without edit_user
    // splunkd lists only the caller, so every other owner would read as gone.
    function ownerMissing(owner) {
        var lower = owner.toLowerCase();
        return !!state.data.users_complete && lower !== '' && !NEVER_MISSING_OWNERS[lower] && !state.knownUsers[lower];
    }

    function ownerMatches(owner) {
        var choice = state.ownerFilter;
        if (choice === 'any') { return true; }
        if (choice === 'missing') { return ownerMissing(owner); }
        return owner.toLowerCase() === choice.slice(5).toLowerCase();
    }

    function objectFilterOn() {
        return state.filter !== '' || state.ownerFilter !== 'any' || state.sharingFilter !== 'any' ||
            state.stateFilter !== 'any';
    }

    // Owner, Sharing or State is on (the name filter is not): the sentences then list the filters.
    function menuFilterOn() {
        return state.ownerFilter !== 'any' || state.sharingFilter !== 'any' || state.stateFilter !== 'any';
    }

    var STATE_LABELS = { disabled: 'Disabled', enabled: 'Enabled' };

    // The filters in words, for the count line and the empty message: '"perf", owner alice, sharing Private'.
    function filterWords(withName) {
        var words = [];
        if (withName && state.filter) { words.push(quoted(state.filter)); }
        if (state.ownerFilter === 'missing') { words.push('owner no longer exists'); }
        else if (state.ownerFilter !== 'any') { words.push('owner ' + state.ownerFilter.slice(5)); }
        if (state.sharingFilter !== 'any') { words.push('sharing ' + (SHARING_LABELS[state.sharingFilter] || state.sharingFilter)); }
        if (state.stateFilter !== 'any') { words.push('state ' + (STATE_LABELS[state.stateFilter] || state.stateFilter)); }
        return words.join(', ');
    }

    // Whether an object PASSES THE FILTERS (name, Types, Owner, Sharing, State): the test the counts and the
    // "No objects match" message use. Whether its row is drawn is listed() below, which also keeps a ticked
    // object on show. Owner, sharing and state are the object's saved ones: an object whose
    // owner is staged to change, or whose Enable is staged, would vanish mid-task if the staged value were matched.
    function matches(obj) {
        if (!state.types[obj.type]) { return false; }
        if (!ownerMatches(obj.owner || '') || (state.sharingFilter !== 'any' && obj.sharing !== state.sharingFilter)) {
            return false;
        }
        if (state.stateFilter !== 'any' && !!obj.disabled !== (state.stateFilter === 'disabled')) { return false; }
        var needle = state.filter.toLowerCase();
        return !needle || obj.name.toLowerCase().indexOf(needle) !== -1;
    }

    // A staged clone is made with its source's ACL (_make_copy) and settings, so it matches by the source's.
    function cloneMatches(clone) {
        var source = state.byKey[clone.source] || {};
        return matches({ type: clone.type, name: clone.name, owner: source.owner, sharing: source.sharing,
            disabled: source.disabled });
    }

    // The one test of whether an object's row is drawn, so boxes, table, hidden-change counts and
    // select-all cannot disagree. A ticked object always is, whatever the filters say (#358), and with
    // "Show selected only" on only a ticked object is. The ticked rows that fail the filters are the ones
    // the count line calls "listed only because they are selected".
    function listed(obj) {
        return state.selectedOnly ? !!state.selected[obj.key] : matches(obj) || !!state.selected[obj.key];
    }

    // A staged clone cannot be ticked, so only the filters list it, and not with "Show selected only" on.
    function cloneListed(clone) {
        return !state.selectedOnly && cloneMatches(clone);
    }

    function appMatches(app) {
        var needle = state.appFilter.toLowerCase();
        return !needle || app.name.toLowerCase().indexOf(needle) !== -1 ||
            app.label.toLowerCase().indexOf(needle) !== -1;
    }

    // A box's rows with the staged ones first (a copy, a move, a deletion, a clone,
    // a changed object), each part in its existing order. A box scrolls after
    // 320px, and a staged row buried by the type and name order is easy to miss
    // before Apply (item 143). Two lists joined, not a sort: it must stay stable.
    function stagedFirst(rows) {
        var staged = [];
        var rest = [];
        $.each(rows, function (i, item) {
            var isStaged = item.clone || item.ghostOf || state.pending[item.key];
            (isStaged ? staged : rest).push(item);
        });
        return staged.concat(rest);
    }

    // App name -> objects to show in its box, staged rows first, placed where
    // pending moves put them, and a struck-through row where a move takes them
    // from (it is still there until Apply, and a deletion keeps its row too).
    function objectsByApp() {
        var map = newMap();
        $.each(state.data.objects, function (i, obj) {
            if (!listed(obj)) { return; }
            var app = appOf(obj);
            (map[app] = map[app] || []).push(obj);
            var pending = state.pending[obj.key];
            if (pending && pending.moveTo) {
                (map[obj.app] = map[obj.app] || []).push({ ghostOf: obj, out: true });
            }
            if (pending && pending.copyTo) {
                (map[pending.copyTo] = map[pending.copyTo] || []).push({ ghostOf: obj });
            }
        });
        $.each(keys(state.clones), function (i, key) {
            var clone = state.clones[key];
            if (cloneListed(clone)) {
                (map[clone.app] = map[clone.app] || []).push({ clone: clone });
            }
        });
        $.each(keys(map), function (i, app) { map[app] = stagedFirst(map[app]); });
        return map;
    }

    // App name -> {copy, move, out, del, clone}: the staged changes the filters (or "Show selected only")
    // keep out of its list. A copy and a move are counted where the object is going, a
    // move away and a deletion where it is (a move is in both boxes). A clone
    // copies every type whatever the Types menu and name filter show, so the box
    // counts these instead of listing them (a clone can stage up to 2000, and
    // listing all would make the filter look broken).
    function hiddenStagedByApp() {
        var map = newMap();
        function count(app, kind) {
            var entry = map[app] = map[app] || { copy: 0, move: 0, out: 0, del: 0, clone: 0, toggle: 0 };
            entry[kind] += 1;
        }
        $.each(state.data.objects, function (i, obj) {
            var pending = state.pending[obj.key];
            if (!pending || listed(obj)) { return; }
            if (pending.copyTo) { count(pending.copyTo, 'copy'); }
            if (pending.moveTo) { count(pending.moveTo, 'move'); count(obj.app, 'out'); }
            if (pending.del) { count(obj.app, 'del'); }
            if (hasToggle(pending)) { count(pending.moveTo || obj.app, 'toggle'); }
        });
        $.each(keys(state.clones), function (i, key) {
            var clone = state.clones[key];
            if (!cloneListed(clone)) { count(clone.app, 'clone'); }
        });
        return map;
    }

    // "2 staged copies, 1 staged move, 1 staged move away and 1 staged deletion are hidden by the filters."
    // With "Show selected only" on the filters hid nothing and are disabled, so the words do not blame them:
    // "1 staged copy is not listed: only the selected objects are shown."
    function hiddenStagedText(entry, selectedOnly) {
        var parts = [];
        if (entry.copy) { parts.push(plural(entry.copy, 'staged copy', 'staged copies')); }
        if (entry.move) { parts.push(plural(entry.move, 'staged move')); }
        if (entry.out) { parts.push(plural(entry.out, 'staged move away', 'staged moves away')); }
        if (entry.del) { parts.push(plural(entry.del, 'staged deletion')); }
        if (entry.clone) { parts.push(plural(entry.clone, 'staged clone')); }
        if (entry.toggle) { parts.push(plural(entry.toggle, 'staged disable or enable', 'staged disables or enables')); }
        var total = entry.copy + entry.move + entry.out + entry.del + entry.clone + entry.toggle;
        var head = parts.length > 1 ? parts.slice(0, -1).join(', ') + ' and ' + parts[parts.length - 1] : parts[0];
        return head + (total === 1 ? ' is' : ' are') +
            (selectedOnly ? ' not listed: only the selected objects are shown.' : ' hidden by the filters.');
    }

    // The object filter and type menu narrow objects, not apps: every app
    // stays on show as a place to drop objects (finding an object, then
    // dragging it elsewhere, is the main use). Apps are hidden by the app
    // filter and the built-in toggle, and a box with staged changes always
    // shows, including one whose only staged changes the filters hide.
    // The one exception is "Hide apps with no matching objects", which the
    // person may untick: it hides boxes that list no object, with or without
    // a filter applied. Those apps stay reachable as drop targets through the
    // "Hidden apps" area shown while dragging (and, as always, through the
    // panel's App and Copy to lists), so the exception does not strand an
    // object (lesson ux-filter-hides-drop-target).
    // Likewise the built-in apps, hidden until "Show Splunk's built-in apps" is
    // ticked: they get their own area while dragging.
    // The two areas list every app that is not on show, whichever filter hid it,
    // the app filter included: a filter must not strand a drop target. That is
    // `drop`, kept apart from `empty` and `builtin` because those count what the
    // switch and the tick box hid (the summary and the "No apps match" messages
    // say so), which an app the name filter hides is not.
    // A ticked object is never hidden by any of these (#358): an app the app filter or the built-in box would
    // hide, but that holds a ticked object, is on show too, and its box lists just the ticked objects
    // (``only`` names such apps; the caller cuts their rows). Listing the whole of it would let one tick in a
    // large built-in app flood the page.
    // "Show selected only" is the other way round: every app without a real ticked row goes to the drop
    // areas, staged changes or not, and nothing is counted as hidden by the switch or the filters (the
    // sentences about those would blame controls that are disabled).
    // Returns {shown: apps to draw, empty: apps the switch hid, builtin: built-in
    // apps the tick box hid, drop: {empty, builtin}: the apps each area lists, only: {app name: true}}.
    function appsOnShow(byApp, hidden) {
        var empty = [];
        var builtin = [];
        var only = newMap();
        var drop = { empty: [], builtin: [] };
        function holdsTicked(app) {
            return $.grep(byApp[app.name] || [], function (item) {
                return !item.ghostOf && !item.clone && state.selected[item.key];
            }).length > 0;
        }
        var shown = $.grep(appList(), function (app) {
            if (state.selectedOnly) {
                if (holdsTicked(app)) { return true; }
                (app.builtin && !state.showBuiltin ? drop.builtin : drop.empty).push(app);
                return false;
            }
            if (app.pending) { return true; }   // staged: always on show, whatever the filters say
            if (state.appAcls[app.name]) { return true; }   // likewise its staged permissions
            if (hidden && hidden[app.name]) { return true; }
            if (byApp[app.name] && $.grep(byApp[app.name], function (item) {
                return item.clone || state.pending[(item.ghostOf || item).key];
            }).length) {
                return true;
            }
            if (!appMatches(app)) {
                // Hidden by the app filter: in no count, but still a drop target.
                if (holdsTicked(app)) { only[app.name] = true; return true; }
                (app.builtin && !state.showBuiltin ? drop.builtin : drop.empty).push(app);
                return false;
            }
            if (app.builtin && !state.showBuiltin) {
                if (holdsTicked(app)) { only[app.name] = true; return true; }
                builtin.push(app);
                drop.builtin.push(app);
                return false;
            }
            // No row at all, ghosts included: the box would list nothing.
            if (state.hideEmpty && !(byApp[app.name] || []).length) {
                empty.push(app);
                drop.empty.push(app);
                return false;
            }
            return true;
        });
        return { shown: shown, empty: empty, builtin: builtin, drop: drop, only: only };
    }

    function targetApps() {
        return $.grep(appList(), function (app) { return app.target; });
    }

    // ------------------------------------------------------------- render

    // A full render replaces the DOM; keep the focused control and each box's
    // scroll position so ticking a box is not lost. A filter change redraws
    // only the grid (renderFilterResults), so typing never goes through this.
    function snapshot() {
        var active = document.activeElement;
        var scroll = newMap();
        $root.find('.ea-objects').each(function () {
            scroll[this.getAttribute('data-app')] = this.scrollTop;
        });
        var tableTop = 0;
        $root.find('.ea-table-scroll').each(function () { tableTop = this.scrollTop; });
        return {
            tableTop: tableTop,
            fid: active && $root[0].contains(active) ? active.getAttribute('data-fid') : null,
            caret: active && typeof active.selectionStart === 'number' ? active.selectionStart : null,
            scroll: scroll
        };
    }

    function restore(snap) {
        $root.find('.ea-objects').each(function () {
            var top = snap.scroll[this.getAttribute('data-app')];
            if (top) { this.scrollTop = top; }
        });
        if (snap.tableTop) { $root.find('.ea-table-scroll').each(function () { this.scrollTop = snap.tableTop; }); }
        if (!snap.fid) { return; }
        var found = $root.find('[data-fid]').filter(function () {
            return this.getAttribute('data-fid') === snap.fid;
        })[0];
        if (found) {
            found.focus();
            if (snap.caret !== null && typeof found.setSelectionRange === 'function') {
                try { found.setSelectionRange(snap.caret, snap.caret); } catch (ignore) { /* not a text field */ }
            }
        }
    }

    // The two name filters wait for a pause in typing: filtering on every
    // keystroke redrew every box and row, which took seconds on a large model.
    // The fields hold the drafts; state.filter and state.appFilter are what the
    // grid shows, so a click in the pause acts on the list the person can see.
    var FILTER_DELAY_MS = 250;
    // From this many rows on, the boxes off screen are not laid out (see the
    // ``ea-grid-large`` rule in the stylesheet). Below it layout is cheap, and
    // a skipped box has no drawn text, which page capture and tests that read
    // drawn text see as empty.
    var LARGE_GRID_ROWS = 3000;
    var filterTimer = null;

    // Let a full render show the fields' text, and leave no timer to redraw
    // the grid a second time.
    function flushFilters() {
        if (filterTimer !== null) {
            clearTimeout(filterTimer);
            filterTimer = null;
        }
        state.filter = state.filterDraft;
        state.appFilter = state.appFilterDraft;
    }

    function filterSoon() {
        if (filterTimer !== null) { clearTimeout(filterTimer); }
        filterTimer = setTimeout(function () {
            filterTimer = null;
            if (state.filter === state.filterDraft && state.appFilter === state.appFilterDraft) { return; }
            state.filter = state.filterDraft;
            state.appFilter = state.appFilterDraft;
            renderFilterResults();
        }, FILTER_DELAY_MS);
    }

    // Screen readers announce a live region's changes only when the region
    // was already in the page, so these two are created once, outside the
    // part each render rebuilds, and only their text changes (A5). The
    // visible messages below them carry no role, to avoid a double reading.
    // Three things write to the status region: announce() (the page's message),
    // the Copy button, and announceCount() (after a filter, the Types menu, the two app tick boxes, a sort or a range of ticks).
    var $liveStatus = el('div', 'ea-sr-only').attr({ role: 'status', 'aria-live': 'polite' });
    var $liveAlert = el('div', 'ea-sr-only').attr({ role: 'alert', 'aria-live': 'assertive' });
    var $body = el('div', 'ea-body');

    var HIDE_EMPTY_LABEL = 'Hide apps with no matching objects';
    var SELECTED_ONLY_LABEL = 'Show selected only';
    // The title of every filter while "Show selected only" is on and they are disabled.
    var FILTER_OFF_TITLE = 'Turn off ' + quoted(SELECTED_ONLY_LABEL) + ' to use this filter.';

    // The drop areas for hidden apps. Created once and kept in the page from the
    // first render, hidden by CSS: they are shown from a timer after a drag
    // starts and never added inside dragstart, because a browser may end the
    // drag when the page changes there. They are outside $body, so a render
    // does not remove them. There are two, each with its own list that opens
    // on hover (one at a time, as they share the space above the row): apps
    // the "Filter apps by name" field or the "Hide apps with no matching
    // objects" switch hid, and Splunk's built-in apps while "Show Splunk's
    // built-in apps" is unticked (those too when the name filter hides them). A list is
    // a wide panel of columns. When it is still taller than the window allows,
    // strips at its top and bottom scroll it while the dragged objects are held
    // over them: the wheel and a browser's autoscroll are unreliable mid-drag
    // and nothing on screen says there is more. The strips are created here,
    // once, and only shown or hidden afterwards.
    var $hiddenDrop = el('div', 'ea-hidden-drop').attr('aria-hidden', 'true');   // pointer aid; the panel lists every app for the keyboard
    var hiddenAreas = {
        empty: makeHiddenArea('empty', 'Hidden apps', 'Hold here, then drop on a hidden app.'),
        builtin: makeHiddenArea('builtin', 'Built-in apps', 'Hold here, then drop on a built-in app.')
    };
    var hiddenTargets = { empty: [], builtin: [] };   // apps in each area that take a drop, from the last grid drawn
    var gridCount = '';        // "Showing N apps and M objects (...)." of the last grid drawn, for announceCount()
    // What the last selection bar drawn said about selected objects out of sight (past the table's cap), else ''. The bar is not a
    // live region (it would be read on every tick), so what announceCount() speaks repeats it.
    var unseenNote = '';
    // render() turned "Show selected only" off because nothing is selected any more; it says so once it is drawn.
    var selectedOnlyEnded = false;
    var countTimer = null;
    var lastStatus = '';       // what announce() last wrote, to compare with instead of the DOM (see announce())
    var lastAlert = '';

    var HIDDEN_SCROLL_STEP = 14;       // px per tick while held over a strip
    var HIDDEN_SCROLL_EVERY = 16;      // ms between ticks. A timer, not dragover: how often that fires while the pointer is still differs by browser
    var hiddenScrollTimer = null;      // the one running timer; two can never run at once
    var hiddenScrollStrip = null;      // the strip being held

    function makeHiddenArea(kind, title, hint) {
        var area = {
            $box: el('div', 'ea-hidden-area').attr('data-kind', kind),
            $title: el('p', 'ea-hidden-title'),
            $list: el('ul', 'ea-hidden-list'),
            $up: el('div', 'ea-hidden-scroll').attr('data-dir', 'up'),
            $down: el('div', 'ea-hidden-scroll').attr('data-dir', 'down')
        };
        var $pop = el('div', 'ea-hidden-pop').append(area.$up, area.$list, area.$down);
        area.$box.append(area.$title, el('p', 'ea-muted ea-hidden-hint', hint), $pop);
        area.$list.on('scroll', function () { updateHiddenScroll(area); });
        area.title = title;
        $hiddenDrop.append(area.$box);
        return area;
    }

    // Show each strip only while there is more list in its direction. The count
    // is of the apps not fully in view that way.
    function updateHiddenScroll(area) {
        var list = area.$list[0];
        var overflow = list.scrollHeight > list.clientHeight + 1;
        var above = overflow && list.scrollTop > 0;
        var below = overflow && list.scrollTop + list.clientHeight < list.scrollHeight - 1;
        var hiddenAbove = 0, hiddenBelow = 0;
        if (above || below) {
            var top = list.scrollTop, bottom = top + list.clientHeight;
            area.$list.children().each(function () {
                if (this.offsetTop < top - 1) { hiddenAbove++; }
                if (this.offsetTop + this.offsetHeight > bottom + 1) { hiddenBelow++; }
            });
        }
        area.$up.toggleClass('ea-scroll-more', above)
            .text('\u25B2 ' + (hiddenAbove ? plural(hiddenAbove, 'more app') : 'More apps'));
        area.$down.toggleClass('ea-scroll-more', below)
            .text('\u25BC ' + (hiddenBelow ? plural(hiddenBelow, 'more app') : 'More apps'));
        if (hiddenScrollStrip && !(hiddenScrollStrip.hasClass('ea-scroll-more'))) { stopHiddenScroll(); }
    }

    function stopHiddenScroll() {
        if (hiddenScrollTimer !== null) { clearInterval(hiddenScrollTimer); hiddenScrollTimer = null; }
        if (hiddenScrollStrip) { hiddenScrollStrip.removeClass('ea-scrolling'); hiddenScrollStrip = null; }
    }

    function startHiddenScroll($strip, area) {
        stopHiddenScroll();
        hiddenScrollStrip = $strip.addClass('ea-scrolling');
        var sign = $strip.attr('data-dir') === 'up' ? -1 : 1;
        hiddenScrollTimer = setInterval(function () {
            area.$list[0].scrollTop += sign * HIDDEN_SCROLL_STEP;
            updateHiddenScroll(area);   // also stops the timer at the end
        }, HIDDEN_SCROLL_EVERY);
    }

    function showHiddenDrop() {
        if (!state.dragKeys) { return; }
        var any = false;
        $.each(hiddenAreas, function (kind, area) {
            var targets = hiddenTargets[kind];
            area.$box.removeClass('ea-hidden-open');
            area.$list.empty();
            area.$list[0].scrollTop = 0;
            if (!targets.length) { area.$box.removeClass('ea-show'); return; }
            any = true;
            area.$title.text(area.title + ' (' + targets.length + ')');
            $.each(targets, function (i, app) {
                var text = app.label === app.name ? app.name : app.label + ' (' + app.name + ')';
                area.$list.append(el('li', 'ea-hidden-target', text).attr('data-app', app.name));
            });
            area.$box.addClass('ea-show');
        });
        if (any) { $hiddenDrop.addClass('ea-show'); }
    }

    function hideHiddenDrop() {
        stopHiddenScroll();
        $hiddenDrop.removeClass('ea-show').find('.ea-hidden-area').removeClass('ea-show ea-hidden-open');
        $hiddenDrop.find('.ea-drop').removeClass('ea-drop');
    }

    // Speak a change the page shows without moving focus: the new count after a
    // filter, the new order after a sort, the rows a range ticked. The region is
    // cleared first and set from a timer, as for Copy, so the count is read
    // even when it equals the last one (each change is announced).
    function announceCount(text) {
        if (countTimer !== null) { clearTimeout(countTimer); }
        $liveStatus.text('');
        countTimer = setTimeout(function () {
            countTimer = null;
            $liveStatus.text(text);
        }, 50);
    }

    // A control that changes what the boxes or the table list but redraws the whole page (the Types menu's
    // tick boxes and shortcuts, "Show Splunk's built-in apps", "Hide apps with no matching objects"): draw, then
    // say the new count as the filters do. render() writes only a message that changed, so an old page message
    // is not read again, while announceCount() clears what the region held (a count that is now wrong).
    function renderAndAnnounceCount() {
        render();
        announceCount(gridCount + unseenNote);
    }

    // announce() compares with what it wrote itself, not with the region's
    // text: a filter puts the count there, and comparing with the DOM would make
    // the next render() write the unchanged message (for example "Staged 1
    // object for deletion.") again, so a screen reader re-reads an old message.
    function announce() {
        var text = state.message ? state.message.lines.join(' ') : '';
        if (state.restartNotice) { text = (text ? text + ' ' : '') + RESTART_NOTICE; }
        if (state.busy) { text = state.busyText || 'Loading apps and knowledge objects...'; }
        if (state.tab === 'conf' && state.data) {
            var conf = state.conf;
            var alertText = conf.error && !conf.loading ? 'Could not read the configuration. ' + conf.error : '';
            var absent = absentText(conf);
            var statusText = conf.loading ? 'Reading ' + conf.name + '.conf from every app...' :
                (conf.missing && !conf.data ? missingText(conf.missing) : conf.data && !alertText ?
                    (absent ? absent + ' ' : '') + plural(conf.data.conflicting_stanzas, 'stanza') + ' with conflicts in ' +
                    conf.data.conf + '.conf.' : '');
            setLive(alertText, statusText);
            return;
        }
        // Progress is never an alert, even while an error from Apply is kept.
        var error = !state.busy && state.message && state.message.kind === 'error';
        setLive(error ? text : '', error ? '' : text);
    }

    function setLive(alertText, statusText) {
        if (alertText !== lastAlert) { lastAlert = alertText; $liveAlert.text(alertText); }
        if (statusText !== lastStatus) {
            lastStatus = statusText;
            // A count still waiting to be spoken would overwrite this newer text.
            if (countTimer !== null) { clearTimeout(countTimer); countTimer = null; }
            $liveStatus.text(statusText);
        }
    }

    // Kept until dismissed, unlike the message above it, which the next
    // action replaces: a restart still has to happen after the person moves on.
    function renderRestartNotice() {
        var $notice = el('div', 'ea-message ea-info ea-restart-notice');
        $notice.append(el('span', null, RESTART_NOTICE));
        $notice.append(el('button', 'btn btn-link ea-restart-dismiss', 'Hide').attr({
            type: 'button', 'data-fid': 'restart-dismiss',
            'aria-label': 'Hide the restart notice'
        }).on('click', function () {
            state.restartNotice = false;
            render();
        }));
        return $notice;
    }

    function renderMessages() {
        var $box = el('div', 'ea-messages');
        if (state.busy) {
            $box.append(el('div', 'ea-message ea-info ea-busy', state.busyText || 'Loading apps and knowledge objects...'));
        }
        if (state.message) {
            var $message = el('div', 'ea-message ea-' + state.message.kind);
            $.each(state.message.lines, function (i, line) { $message.append(el('div', null, line)); });
            $box.append($message);
        }
        if (!state.data && !state.busy) {
            // The first load failed: without data there is no toolbar, so
            // offer the way to try again here.
            $box.append(el('button', 'btn', 'Reload').attr({ type: 'button', 'data-fid': 'reload-failed' })
                .on('click', function () {
                    state.message = null;
                    load();
                }));
        }
        if (state.data && state.data.warnings.length) {
            var $warn = el('div', 'ea-message ea-info');
            $.each(state.data.warnings, function (i, line) { $warn.append(el('div', null, line)); });
            $box.append($warn);
        }
        return $box;
    }

    function appOptions($select, current, placeholder) {
        if (placeholder) { $select.append(el('option', null, placeholder).attr('value', '')); }
        $.each(targetApps(), function (i, app) {
            var text = app.label === app.name ? app.name : app.label + ' (' + app.name + ')';
            $select.append(el('option', null, text).attr('value', app.name));
        });
        $select.val(current || '');
        return $select;
    }

    // Boxes or Table: two ways to see the same filtered objects. Buttons with aria-pressed, not
    // tabs: nothing here is a separate page, and both views keep every filter.
    function renderViewSwitch() {
        var $group = el('span', 'ea-view').attr({ role: 'group', 'aria-label': 'View' });
        $group.append(el('span', 'ea-muted', 'View:'));
        $.each([['boxes', 'Boxes'], ['table', 'Table']], function (i, choice) {
            var current = state.view === choice[0];
            $group.append(el('button', 'btn ea-view-button' + (current ? ' ea-view-current' : ''), choice[1]).attr({
                type: 'button', 'data-fid': 'view:' + choice[0], 'aria-pressed': current ? 'true' : 'false'
            }).on('click', function () {
                if (state.view === choice[0]) { return; }
                state.view = choice[0];
                render();
            }));
        });
        return $group;
    }

    function renderToolbar() {
        var $bar = el('div', 'ea-toolbar');
        // Every filter, disabled with its value kept, while "Show selected only" is on.
        function offWhileSelectedOnly($control) {
            if (state.selectedOnly) { $control.prop('disabled', true).attr('title', FILTER_OFF_TITLE); }
            return $control;
        }
        $bar.append(offWhileSelectedOnly(el('input', 'ea-filter').attr({
            type: 'text', placeholder: 'Filter objects by name', 'aria-label': 'Filter objects by name',
            'data-fid': 'filter'
        }).val(state.filterDraft).on('input', function () {
            state.filterDraft = $(this).val();
            filterSoon();
        })));

        $bar.append(renderTypeMenu());
        $bar.append(renderOwnerMenu(), renderSharingMenu(), renderStateMenu());

        $bar.append(offWhileSelectedOnly(el('input', 'ea-app-filter').attr({
            type: 'text', placeholder: 'Filter apps by name', 'aria-label': 'Filter apps by name',
            title: 'Hidden apps can still take a drop: drag objects over the "Hidden apps" area.',
            'data-fid': 'app-filter'
        }).val(state.appFilterDraft).on('input', function () {
            state.appFilterDraft = $(this).val();
            filterSoon();
        })));

        var $builtin = el('label', 'ea-check');
        $builtin.append(el('input').attr({ type: 'checkbox', 'data-fid': 'builtin' })
            .prop('checked', state.showBuiltin).on('change', function () {
                state.showBuiltin = this.checked;
                renderAndAnnounceCount();
            }));
        $builtin.append(document.createTextNode(" Show Splunk's built-in apps"));
        $bar.append($builtin);

        var $hideEmpty = el('label', 'ea-check');
        $hideEmpty.append(el('input').attr({ type: 'checkbox', 'data-fid': 'hide-empty' })
            .prop('checked', state.hideEmpty).on('change', function () {
                state.hideEmpty = this.checked;
                renderAndAnnounceCount();
            }));
        $builtin.attr('title', 'Built-in apps can still take a drop: drag objects over the "Built-in apps" area.');
        $hideEmpty.attr('title', 'Hides apps whose box would list no object. Hidden apps can still take a drop: drag objects over the "Hidden apps" area.');
        if (state.selectedOnly) {
            $.each([$builtin, $hideEmpty], function (i, $label) {
                $label.addClass('ea-disabled').attr('title', FILTER_OFF_TITLE).find('input').prop('disabled', true);
            });
        }
        $hideEmpty.append(document.createTextNode(' ' + HIDE_EMPTY_LABEL));
        $bar.append($hideEmpty);
        $bar.append(renderViewSwitch());

        var count = size(state.pending) + size(state.clones) + size(state.newApps) + size(state.appAcls);
        var staged = stagedText();
        var $actions = el('span', 'ea-actions');
        if (state.data.can_create_apps) {
            $actions.append(el('button', 'btn', 'New app...').attr({ type: 'button', 'data-fid': 'new-app' })
                .prop('disabled', state.busy).on('click', function () {
                    if (!leavePanel()) { return; }
                    openPanel(newAppPanel(null));
                }));
        }
        $actions.append(el('button', 'btn', 'Reload').attr({ type: 'button', 'data-fid': 'reload' })
            .prop('disabled', state.busy).on('click', function () {
                if (!leavePanel()) { return; }
                state.message = null;
                load();
            }));
        $actions.append(el('button', 'btn ea-discard', count ? 'Discard changes to ' + staged : 'Discard changes')
            .attr({ type: 'button', 'data-fid': 'discard' })
            .prop('disabled', state.busy || !count).on('click', function () {
                // Staged work can be large and is not recoverable: ask first, once,
                // naming any typing in the open panel that goes with it.
                var draft = panelDraft();
                if (!window.confirm('Discard the staged changes to ' + staged + (draft ? ' and ' + draft.what : '') +
                    '? Nothing has been applied yet.')) {
                    return;
                }
                leavePanel(true);
                state.pending = newMap();
                state.clones = newMap();
                state.newApps = newMap();
                state.appAcls = newMap();
                syncApps();
                state.message = { kind: 'info', lines: ['Discarded the staged changes to ' + staged + '.'] };
                render();
            }));
        $actions.append(el('button', 'btn btn-primary ea-apply', count ? 'Apply changes to ' + staged : 'Apply changes')
            .attr({ type: 'button', 'data-fid': 'apply' })
            .prop('disabled', state.busy || !count).on('click', function () {
                if (leavePanel()) { apply(); }
            }));
        $bar.append($actions);
        return $bar;
    }

    // Owner, Sharing and State: single-choice menus (the usual task is one person or one level). A change
    // redraws only the grid, so the menu keeps its focus and stays where it is. Every text reaches the
    // DOM as text: owner names come from splunkd and may hold markup.
    function filterMenu(cls, fid, label, title, entries, current, onChange) {
        var $select = el('select', cls).attr({ 'aria-label': label, title: title, 'data-fid': fid });
        $.each(entries, function (i, entry) { $select.append(el('option', null, entry[1]).attr('value', entry[0])); });
        $select.val(current).on('change', function () {
            onChange($(this).val());
            renderFilterResults();
        });
        if (state.selectedOnly) { $select.prop('disabled', true).attr('title', FILTER_OFF_TITLE); }
        return $select;
    }

    function renderOwnerMenu() {
        var complete = !!state.data.users_complete;
        var entries = [['any', 'Any owner']];
        if (complete) { entries.push(['missing', 'Owner no longer exists']); }
        var listed = newMap();
        $.each(state.owners, function (i, owner) {
            listed[owner.toLowerCase()] = owner;
            entries.push(['user:' + owner, owner + (ownerMissing(owner) ? ' (no longer exists)' : '')]);
        });
        if (state.ownerFilter.indexOf('user:') === 0) {
            var spelling = listed[state.ownerFilter.slice(5).toLowerCase()];
            if (spelling) {
                // Owners match ignoring case, and a reload may list the chosen one in another case: take
                // that spelling, or no option matches the choice and the menu shows none.
                state.ownerFilter = 'user:' + spelling;
            } else {
                // The owner chosen may own nothing now (everything was re-owned): keep it, so the choice shows
                // and the page says nothing matches, rather than quietly widening to every owner.
                entries.push([state.ownerFilter, state.ownerFilter.slice(5)]);
            }
        }
        var title = complete ?
            'Owner no longer exists: owned by someone who is not among the users Splunk lists. ' +
                'Objects owned by nobody or splunk-system-user are never counted.' :
            'Finding objects whose owner no longer exists needs the edit_user and admin_all_objects capabilities.';
        // The menu is capped in width, so a long owner name is cut short: the title starts with all of it.
        // The label comes from the entries, not the DOM, and goes in as attribute text. A change does not
        // redraw the menu, so the change handler sets the title again.
        var ownerTitle = function (value) {
            var label = null;
            $.each(entries, function (i, entry) { if (entry[0] === value) { label = entry[1]; } });
            return value.indexOf('user:') === 0 && label !== null ? 'Owner: ' + label + '. ' + title : title;
        };
        var $menu = filterMenu('ea-owner-filter', 'owner-filter', 'Filter objects by owner',
            ownerTitle(state.ownerFilter), entries, state.ownerFilter, function (value) {
                state.ownerFilter = value;
                $menu.attr('title', ownerTitle(value));
            });
        return $menu;
    }

    function renderSharingMenu() {
        var entries = [['any', 'Any sharing'], ['user', SHARING_LABELS.user], ['app', SHARING_LABELS.app],
            ['global', SHARING_LABELS.global]];
        if (state.hasSystemSharing || state.sharingFilter === 'system') { entries.push(['system', SHARING_LABELS.system]); }
        return filterMenu('ea-sharing-filter', 'sharing-filter', 'Filter objects by sharing',
            'Private, shared with the app, shared with all apps, or system', entries,
            state.sharingFilter, function (value) { state.sharingFilter = value; });
    }

    function renderStateMenu() {
        return filterMenu('ea-state-filter', 'state-filter', 'Filter objects by state',
            'Disabled objects are parked: Splunk keeps them but does not use them. The filter tests the saved ' +
                'state, so a disable or enable you have only staged does not move an object.',
            [['any', 'Any state'], ['disabled', STATE_LABELS.disabled], ['enabled', STATE_LABELS.enabled]],
            state.stateFilter, function (value) { state.stateFilter = value; });
    }

    // A drop-down of checkboxes, one per object type, with shortcuts for the
    // common types, all and none. A native <select multiple> was not used: it
    // is a tall list box rather than a drop-down, and needs Ctrl+click.
    function renderTypeMenu() {
        var $wrap = el('div', 'ea-types');
        var total = state.data.types.length;
        var shown = shownTypeCount();
        $wrap.append(el('button', 'btn ea-types-button', 'Types: ' + (shown === total ? 'all' :
            shown + ' of ' + total)).attr({
            type: 'button', 'aria-expanded': state.typesOpen ? 'true' : 'false',
            'aria-controls': 'ea-types-menu', 'data-fid': 'types-button'
        }).prop('disabled', state.selectedOnly).attr(state.selectedOnly ? { title: FILTER_OFF_TITLE } : {}).append(el('span', 'ea-caret').attr('aria-hidden', 'true')).on('click', function () {
            state.typesOpen = !state.typesOpen;
            render();
        }));
        if (!state.typesOpen) { return $wrap; }

        var $menu = el('div', 'ea-types-menu').attr({ id: 'ea-types-menu', role: 'group',
            'aria-label': 'Object types to show' });
        var $quick = el('div', 'ea-types-quick');
        $.each([['Common types', commonTypes], ['All', function () {
            var map = newMap();
            $.each(state.data.types, function (i, type) { map[type.id] = true; });
            return map;
        }], ['None', newMap]], function (i, choice) {
            $quick.append(el('button', 'btn btn-link', choice[0]).attr({ type: 'button', 'data-fid': 'types-' + i })
                .on('click', function () {
                    state.types = choice[1]();
                    renderAndAnnounceCount();
                }));
        });
        $menu.append($quick);
        $.each(state.data.types, function (i, type) {
            var $label = el('label', 'ea-check ea-types-item');
            $label.append(el('input').attr({ type: 'checkbox', 'data-fid': 'type:' + type.id })
                .prop('checked', !!state.types[type.id]).on('change', function () {
                    if (this.checked) { state.types[type.id] = true; } else { delete state.types[type.id]; }
                    renderAndAnnounceCount();
                }));
            $label.append(icon(type.id), document.createTextNode(' ' + type.label));
            $menu.append($label);
        });
        return $wrap.append($menu);
    }

    // Keys of the objects whose rows the table, as last drawn, left out past MAX_TABLE_ROWS. Which rows
    // those are depends on the filters and the sort, so renderGrid empties it and renderTable fills it.
    var pastCap = newMap();

    // How many selected objects the table, as last drawn, left out past MAX_TABLE_ROWS. Every other selected
    // object is drawn (a ticked object is listed whatever the filters say), so this is the only way one is out
    // of sight. The bar's buttons act on every selected object, seen or not, so the bar says how many are not.
    // Walking the selection is O(selected).
    function unseenSelected() {
        var cutCount = 0;
        $.each(keys(state.selected), function (i, objKey) {
            if (pastCap[objKey]) { cutCount += 1; }
        });
        return cutCount;
    }

    function renderSelectionBar() {
        unseenNote = '';
        var count = size(state.selected);
        var $bar = el('div', 'ea-selection').attr('aria-label', 'Selected objects');
        if (!count && state.view === 'table') {
            // No drag in the table: To app... on the bar is the way to move or copy.
            $bar.append(el('span', 'ea-muted',
                'Tick objects to move, copy, re-permission, disable or delete several at once, or click an ' +
                'object\'s name to see and change it. Shift-click a second box to tick every row between.'));
            return $bar;
        }
        if (!count) {
            $bar.append(el('span', 'ea-muted',
                'Tick objects to move, copy, re-permission, disable or delete several at once, or drag an object to ' +
                'another app (hold Ctrl, or Cmd on a Mac, to copy instead of moving).'));
            return $bar;
        }
        var cut = unseenSelected();
        var summary = plural(count, 'object') + ' selected' + (cut ? ' (' + cut + ' not shown in the table)' : '');
        if (cut) { unseenNote = ' ' + summary + '.'; }
        $bar.append(el('strong', null, summary));
        // A native tick box in a label: the visible text names it, so no aria-label (it would have to repeat it).
        var $only = el('label', 'ea-check ea-selected-only').attr('title', 'Lists only the ticked objects, whatever the filters say.');
        $only.append(el('input').attr({ type: 'checkbox', 'data-fid': 'selected-only' })
            .prop('checked', state.selectedOnly).on('change', function () {
                state.selectedOnly = this.checked;
                state.typesOpen = false;
                render();
                announceCount(gridCount + unseenNote);
            }));
        $only.append(document.createTextNode(' ' + SELECTED_ONLY_LABEL));
        $bar.append($only);
        var $target = appOptions(el('select', 'ea-move-target').attr({ 'aria-label': 'Move or copy selected objects to app',
            'data-fid': 'move-target' }), '', 'To app...');
        $bar.append($target);
        $.each([['Move', 'move'], ['Copy', 'copy']], function (i, action) {
            $bar.append(el('button', 'btn', action[0]).attr({ type: 'button', 'data-fid': action[1] + '-selected' })
                .on('click', function () {
                    var app = $target.val();
                    if (!app) {
                        state.message = { kind: 'info', lines: ['Choose the app to ' + action[1] +
                            ' the selected objects to.'] };
                        render();
                        return;
                    }
                    // Move works as a drop does: objects that cannot be
                    // moved (a default folder) are copied instead, and said so.
                    withinCap(function () {
                        stageTransfer(keys(state.selected), app, action[1] === 'move' ? 'auto' : 'copy');
                    });
                    render();
                }));
        });
        $bar.append(el('button', 'btn', 'Edit permissions').attr({ type: 'button', 'data-fid': 'bulk-acl' })
            .on('click', function () { openPanel({ mode: 'bulk' }); }));
        $.each([['Disable', true], ['Enable', false]], function (i, action) {
            $bar.append(el('button', 'btn', action[0]).attr({ type: 'button',
                'data-fid': action[0].toLowerCase() + '-selected' })
                .on('click', function () {
                    var lines = [];
                    var within = withinCap(function () { lines = stageToggle(keys(state.selected), action[1]); });
                    if (within) { state.message = { kind: 'info', lines: lines }; }
                    render();
                }));
        });
        // Reads files, which needs admin_all_objects (the same gate as the app export).
        if (state.data.can_export) {
            $bar.append(el('button', 'btn', 'Export...').attr({ type: 'button', 'data-fid': 'export-selected' })
                .on('click', function () {
                    if (!leavePanel()) { return; }
                    openPanel({ mode: 'objexport', layers: 'local', files: 'bundle', permissions: false,
                        working: false, status: null, warning: null, errors: null });
                }));
        }
        $bar.append(el('button', 'btn', 'Delete').attr({ type: 'button', 'data-fid': 'delete-selected' }).on('click', function () {
            var staged = 0;
            var locked = 0;
            var within = withinCap(function () {
                $.each(keys(state.selected), function (i, objKey) {
                    var obj = state.byKey[objKey];
                    if (obj && obj.removable) {
                        setPending(obj, { del: true });
                        staged += 1;
                    } else {
                        locked += 1;
                    }
                });
            });
            if (within) {
                var lines = staged ? ['Staged ' + plural(staged, 'object') + ' for deletion. Apply to delete them.'] : [];
                if (locked) { lines.push(lockedText(locked, 'deleted')); }
                state.message = { kind: 'info', lines: lines };
            }
            render();
        }));
        $bar.append(el('button', 'btn btn-link', 'Clear selection').attr({ type: 'button', 'data-fid': 'clear-selection' })
            .on('click', function () {
                state.selected = newMap();
                render();
                // The button goes with the selection: focus moves to the first filter, not to the page body.
                var active = document.activeElement;
                if (!active || !$root[0].contains(active)) { focusFid('filter'); }
            }));
        return $bar;
    }

    // Splunk refuses to delete an object that ships in a default folder, and no
    // REST call removes only its local layer, so the page says which file to edit.
    function localChangesNote(obj) {
        return 'This object ships in the app\'s default folder, so Splunk will not delete it. It has local changes, ' +
            'which only an edit of ' + obj.local_file + ' can remove.';
    }

    function lockedTitle(obj) {
        if (obj.local_file) {
            return 'Ships in the app\'s default folder: cannot be moved or deleted. It has local changes, ' +
                'which only an edit of ' + obj.local_file + ' can remove.';
        }
        return 'Ships in the app\'s default folder: cannot be moved or deleted.';
    }

    function renderLegend() {
        var $legend = el('div', 'ea-legend');
        var $types = el('ul', 'ea-legend-types').attr('aria-label', 'Object types');
        $.each(state.data.types, function (i, type) {
            var $item = el('li');
            $item.append(icon(type.id), document.createTextNode(' ' + type.label));
            $types.append($item);
        });
        $legend.append($types);
        var $sharing = el('p', 'ea-muted ea-sharing-key').append(document.createTextNode('Sharing: '));
        $.each(['user', 'app', 'global', 'system'], function (i, sharing) {
            $sharing.append(el('span', 'ea-badge ea-share ea-share-' + sharing, SHARING_LABELS[sharing]),
                document.createTextNode(' '));
        });
        $legend.append($sharing);
        // The two looks an object can have that the icons and swatches do not show, as samples
        // (the same badges as on the objects) with labels; the full wording is behind the disclosure.
        var $lockSample = common.keySample('ea-key-badge', el('span', 'ea-badge ea-locked')
            .append(icon('lock'), document.createTextNode(' default')));
        var $stagedSample = common.keySample('ea-key-badge', el('span', 'ea-badge ea-badge-changed', 'staged'));
        $legend.append(common.keyList([
            {sample: $lockSample, label: 'Locked: ships in default'},
            {sample: $stagedSample, label: 'Staged: not applied yet'}
        ]));
        var $help = common.helpDisclosure(state.helpOpen, function (open) {
            state.helpOpen = open;
        }, 'An object with the lock ships in the app\'s default folder: it can be copied or ' +
            're-permissioned, not moved or deleted. ' +
            'Local changes to such an object can be removed only by editing its app\'s local file. ' +
            'Disabling an object stops it (a report stops running, a macro stops expanding) without deleting it, ' +
            'and can be undone with Enable. ' +
            'Staged changes are outlined and labelled until you apply them.');
        $legend.append($help);
        return $legend;
    }

    // Each staged change on an object, as {kind, text}. ``kind`` names the
    // part of the pending edit that its discard button clears.
    function changeParts(obj) {
        var pending = state.pending[obj.key];
        var parts = [];
        if (!pending) { return parts; }
        if (pending.del) { parts.push({ kind: 'del', text: 'will be deleted' }); }
        if (pending.moveTo) { parts.push({ kind: 'move', text: 'moving from ' + obj.app }); }
        if (pending.copyTo) { parts.push({ kind: 'copy', text: 'copying to ' + pending.copyTo }); }
        if (pending.acl) { parts.push({ kind: 'acl', text: 'permissions changed' }); }
        if (hasToggle(pending)) {
            parts.push({ kind: 'toggle', text: pending.disabled ? 'will be disabled' : 'will be enabled' });
        }
        if (pending.settings) {
            parts.push({ kind: 'settings', text: 'settings changed (' + size(pending.settings) + ')' });
        }
        return parts;
    }

    function changeBadges(obj) {
        return $.map(changeParts(obj), function (part) { return part.text; });
    }

    // Drop one staged change from one object, leaving its other changes.
    // Prototype-free, so only these six kinds are ever accepted.
    var DISCARD = newMap();
    DISCARD.del = { del: false };
    DISCARD.move = { moveTo: null };
    DISCARD.copy = { copyTo: null };
    DISCARD.acl = { acl: null };
    DISCARD.settings = { settings: null };
    DISCARD.toggle = { disabled: null };

    // A staged clone's own row: its key is the new object's, not the original's.
    function discardClone(cloneKey) {
        var clone = state.clones[cloneKey];
        if (!clone || state.busy) { return; }
        state.capRefusal = null;
        delete state.clones[cloneKey];
        state.message = { kind: 'info', lines: ['Discarded the staged clone ' + quoted(clone.name) + ' of ' +
            quoted(clone.sourceName) + '.'] };
        render();
        var fid = 'open:' + clone.source;
        var found = $root.find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0] ||
            $root.find('.ea-apply')[0];
        if (found) { found.focus(); }
    }

    function discardOne(objKey, kind) {
        if (kind === 'clone') { discardClone(objKey); return; }
        var obj = state.byKey[objKey];
        // While Apply runs the change has already been sent: keep it, so a
        // failure can still be retried.
        if (!obj || !DISCARD[kind] || state.busy) { return; }
        // The refusal described the state before this discard.
        state.capRefusal = null;
        // Its words, taken before it is cleared, for the message.
        var part = $.grep(changeParts(obj), function (p) { return p.kind === kind; })[0];
        var edits = $.extend({}, DISCARD[kind]);
        // setPending reads "back to its own app" as no move or copy.
        if (kind === 'move') { edits.moveTo = obj.app; }
        if (kind === 'copy') { edits.copyTo = obj.app; }
        setPending(obj, edits);
        var left = changeParts(obj).length;
        state.message = { kind: 'info', lines: ['Discarded the staged change ' + quoted(part ? part.text : kind) +
            ' for ' + quoted(obj.name) + '.' + (left ? ' Its other staged ' + (left === 1 ? 'change is' : 'changes are') +
            ' kept.' : '')] };
        render();
        // Keep the keyboard where it was: on this object's name. A filter can
        // hide its box once nothing is staged there; then go to Apply.
        var fid = 'open:' + objKey;
        var found = $root.find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0] ||
            $root.find('.ea-apply')[0];
        if (found) { found.focus(); }
    }

    // The small x on a staged-change badge. Its name says what it discards.
    function discardButton(obj, part) {
        return el('button', 'ea-discard-one', '\u00d7').prop('disabled', state.busy).attr({
            type: 'button', 'data-key': obj.key, 'data-kind': part.kind,
            'data-fid': 'discard:' + part.kind + ':' + obj.key,
            'aria-label': 'Discard staged change: ' + part.text + ' (' + obj.name + ')',
            title: 'Discard this staged change'
        });
    }

    // A staged copy, shown in the app it will be copied into. Its name opens
    // the original's panel; it has no tick box, as it does not exist yet.
    function renderGhost(obj) {
        var typeLabel = state.typeLabels[obj.type] || obj.type;
        var $li = el('li', 'ea-object ea-changed ea-ghost').attr('data-key', obj.key);
        $li.append(el('span', 'ea-select-spacer').attr('aria-hidden', 'true'));
        $li.append(icon(obj.type, typeLabel));
        $li.append(el('button', 'ea-object-name', obj.name).attr({
            type: 'button', title: 'Staged copy of ' + typeLabel.toLowerCase() + ' ' + obj.name + ' from ' + obj.app,
            'data-fid': 'ghost:' + obj.key
        }));
        $li.append(el('span', 'ea-tags').append(el('span', 'ea-badge ea-badge-changed', 'copy from ' + obj.app)
            .append(discardButton(obj, { kind: 'copy', text: 'copy from ' + obj.app + ' to ' +
                state.pending[obj.key].copyTo }))));
        return $li;
    }

    // A staged clone, shown in the app it will be made in: dashed like a copy. The
    // row's key is the original's, so the name opens the original's panel (the
    // clone does not exist yet); the clone's own key is on the discard button.
    function renderClone(clone) {
        var typeLabel = state.typeLabels[clone.type] || clone.type;
        var $li = el('li', 'ea-object ea-changed ea-ghost').attr('data-key', clone.source);
        $li.append(el('span', 'ea-select-spacer').attr('aria-hidden', 'true'));
        $li.append(icon(clone.type, typeLabel));
        $li.append(el('button', 'ea-object-name', clone.name).attr({
            type: 'button', title: 'Staged clone of ' + typeLabel.toLowerCase() + ' ' + clone.sourceName,
            'data-fid': 'cloned:' + clone.key
        }));
        var text = 'clone of ' + clone.sourceName;
        $li.append(el('span', 'ea-tags').append(el('span', 'ea-badge ea-badge-changed', text)
            .append(discardButton(clone, { kind: 'clone', text: text }))));
        return $li;
    }

    // A staged move, shown in the app the object is leaving, struck through as a
    // deletion is. Not ``ea-ghost`` (dashed, italic: "not here yet") nor
    // ``ea-deleted``: the object is still here until Apply, and is not being
    // deleted. It cannot be ticked or dragged; the real row is in the target app.
    function renderMovingOut(obj) {
        var pending = state.pending[obj.key];
        var typeLabel = state.typeLabels[obj.type] || obj.type;
        var acl = aclOf(obj);
        var $li = el('li', 'ea-object ea-changed ea-moving-out').attr('data-key', obj.key);
        $li.append(el('span', 'ea-select-spacer').attr('aria-hidden', 'true'));
        $li.append(icon(obj.type, typeLabel));
        // Its own data-fid: the target row is open:<key> and a copy is ghost:<key>.
        $li.append(el('button', 'ea-object-name', obj.name).attr({
            type: 'button', title: 'Staged move of ' + typeLabel.toLowerCase() + ' ' + obj.name + ' to ' + pending.moveTo,
            'data-fid': 'moving:' + obj.key
        }));
        var $tags = el('span', 'ea-tags');
        $tags.append(el('span', 'ea-badge ea-share ea-share-' + acl.sharing, SHARING_LABELS[acl.sharing] || acl.sharing));
        var text = 'moving to ' + pending.moveTo;
        $tags.append(el('span', 'ea-badge ea-badge-changed', text)
            .append(discardButton(obj, { kind: 'move', text: text })));
        $li.append($tags);
        return $li;
    }

    // A plain DOM element. The rows are the bulk of a large page (thousands of
    // them), and building each through jQuery chains cost about as much as the
    // browser's own layout. Same safety as el(): server data reaches the page
    // only through textContent and setAttribute, never as markup.
    function node(tag, className, text) {
        var made = document.createElement(tag);
        if (className) { made.className = className; }
        if (text !== undefined && text !== null) { made.textContent = text; }
        return made;
    }

    function setAttrs(made, attrs) {
        for (var name in attrs) { made.setAttribute(name, attrs[name]); }
        return made;
    }

    // The tick box of one object, in a box and in the table: one function, so the label and the
    // data-fid cannot drift between the two views.
    function selectTick(obj, typeLabel) {
        var tick = setAttrs(node('input', 'ea-select'), {
            type: 'checkbox', 'aria-label': 'Select ' + typeLabel.toLowerCase() + ' ' + obj.name,
            'data-fid': 'sel:' + obj.key
        });
        tick.checked = !!state.selected[obj.key];
        return tick;
    }

    function renderObject(obj) {
        var pending = state.pending[obj.key];
        var acl = aclOf(obj);
        var typeLabel = state.typeLabels[obj.type] || obj.type;
        var li = node('li', 'ea-object' + (pending ? ' ea-changed' : '') + (pending && pending.del ? ' ea-deleted' : ''));
        li.setAttribute('data-key', obj.key);
        if (obj.movable || obj.copyable) { li.setAttribute('draggable', 'true'); }

        li.appendChild(selectTick(obj, typeLabel));
        li.appendChild(icon(obj.type, typeLabel));
        li.appendChild(setAttrs(node('button', 'ea-object-name', obj.name), {
            type: 'button', title: typeLabel + ': ' + obj.name + ' (owner ' + obj.owner + ')',
            'data-fid': 'open:' + obj.key
        }));
        var tags = node('span', 'ea-tags');
        if (!obj.movable && !obj.removable) {
            var locked = setAttrs(node('span', 'ea-badge ea-locked'), { title: lockedTitle(obj) });
            locked.appendChild(icon('lock'));
            locked.appendChild(document.createTextNode(' default'));
            tags.appendChild(locked);
        }
        // Colour-coded by sharing, and always labelled, so colour is never the only cue.
        tags.appendChild(node('span', 'ea-badge ea-share ea-share-' + acl.sharing,
            SHARING_LABELS[acl.sharing] || acl.sharing));
        if (obj.disabled) { tags.appendChild(node('span', 'ea-badge', 'disabled')); }
        $.each(changeParts(obj), function (i, part) {
            var badge = node('span', 'ea-badge ea-badge-changed', part.text);
            badge.appendChild(discardButton(obj, part)[0]);
            tags.appendChild(badge);
        });
        li.appendChild(tags);
        return li;
    }

    // ``shape``: {pinned: how many of its real rows are listed only because they are ticked, only: the app is
    // on show only for them}.
    function renderApp(app, objects, hiddenStaged, shape) {
        var $box = el('section', 'ea-app').attr({ 'data-app': app.name, 'aria-label': 'App ' + app.label });
        if (!app.target) { $box.addClass('ea-app-fixed'); }
        if (app.pending) { $box.addClass('ea-app-new'); }
        if (!objects.length) { $box.addClass('ea-app-empty'); }
        if (state.appAcls[app.name]) { $box.addClass('ea-app-changed'); }
        var $head = el('header', 'ea-app-head');
        var $titleRow = el('div', 'ea-app-title-row');
        var real = $.grep(objects, function (item) { return !item.ghostOf && !item.clone; });
        if (real.length) {
            // One tick selects every object shown in the box (after filters);
            // half-ticked when only some of them are selected.
            var picked = $.grep(real, function (obj) { return state.selected[obj.key]; }).length;
            $titleRow.append(el('input', 'ea-select-app').attr({
                type: 'checkbox', 'data-app': app.name, 'data-fid': 'selapp:' + app.name,
                'aria-label': 'Select all ' + plural(real.length, 'object') + ' shown in ' + app.label,
                title: 'Select all objects shown in this app'
            }).prop({ checked: picked === real.length, indeterminate: picked > 0 && picked < real.length }));
        }
        $titleRow.append(el('h3', 'ea-app-title', app.label).attr('title', app.label + ' (' + app.name + ')'));
        if (app.pending) {
            $titleRow.append(el('button', 'ea-discard-app', '×').prop('disabled', state.busy).attr({
                type: 'button', 'data-app': app.name, 'data-fid': 'discard-app:' + app.name,
                'aria-label': 'Discard new app ' + app.label + ' (' + app.name + ')',
                title: 'Discard this new app and the changes staged into it'
            }));
        } else {
            if (app.target && state.data.can_create_apps) {
                $titleRow.append(el('button', 'btn ea-clone', 'Clone...').prop('disabled', state.busy).attr({
                    type: 'button', 'data-app': app.name, 'data-fid': 'clone:' + app.name,
                    'aria-label': 'Clone app ' + app.label + ' (' + app.name + ')',
                    title: 'Stage a new app holding copies of this app\'s objects'
                }));
            }
            // The package is of the app's files as they are on disk: only for
            // an app that is installed and listed, never the system folder.
            if (app.target && app.name !== 'system' && state.data.can_export) {
                $titleRow.append(el('button', 'btn ea-export', 'Export...').prop('disabled', state.busy).attr({
                    type: 'button', 'data-app': app.name, 'data-fid': 'export:' + app.name,
                    'aria-label': 'Export app ' + app.label + ' (' + app.name + ')',
                    title: 'Download this app as a package'
                }));
            }
            // Only where splunkd says the account may change this app's permissions.
            if (app.target && app.name !== 'system' && app.can_change_perms) {
                $titleRow.append(el('button', 'btn ea-app-perms', 'Permissions...').prop('disabled', state.busy).attr({
                    type: 'button', 'data-app': app.name, 'data-fid': 'perms:' + app.name,
                    'aria-label': 'Permissions of app ' + app.label + ' (' + app.name + ')',
                    title: 'Change who can read and write this app, and whether other apps see its settings'
                }));
            }
        }
        $head.append($titleRow);
        var $meta = el('div', 'ea-app-meta');
        $meta.append(el('code', null, app.name));
        // Real objects and staged rows (copies coming in, moves going out) are
        // counted apart: a clone's box holds only copies, and "0 objects" alone
        // reads as an empty box.
        var staged = objects.length - real.length;
        // A filter counts what passes it, and says how many more are there for being ticked. A box that lists only
        // ticked objects (the switch, or an app a filter hides) just says so.
        var count = state.selectedOnly || shape.only ? real.length + ' selected' : objectFilterOn() ?
            plural(real.length - shape.pinned, 'match', 'matches') + (shape.pinned ? ', plus ' + shape.pinned + ' selected' : '') :
            plural(real.length, 'object');
        $meta.append(el('span', null, count + (staged ? ', ' + staged + ' staged' : '')));
        if (app.pending) {
            $meta.append(el('span', 'ea-badge ea-badge-changed', app.cloneOf ? 'clone of ' + app.cloneOf : 'new app'));
        }
        if (state.appAcls[app.name]) {
            $meta.append(el('span', 'ea-badge ea-badge-changed', 'permissions changed').append(
                el('button', 'ea-discard-app-perms', '\u00d7').prop('disabled', state.busy).attr({
                    type: 'button', 'data-app': app.name, 'data-fid': 'discard-app-perms:' + app.name,
                    'aria-label': 'Discard staged change: permissions changed (' + app.label + ')',
                    title: 'Discard this staged change'
                })));
        }
        if (app.builtin) { $meta.append(el('span', 'ea-badge', 'built-in')); }
        if (app.disabled) { $meta.append(el('span', 'ea-badge', 'disabled')); }
        if (!app.target) {
            $meta.append(el('span', 'ea-badge').text('not a destination').attr('title',
                app.name === 'system' ? 'Objects in etc/system are not in an app; nothing can be moved here.' :
                    'This app is not listed for your account; nothing can be moved here.'));
        }
        $head.append($meta);
        $box.append($head);

        var $list = el('ul', 'ea-objects').attr({ 'data-app': app.name, 'aria-label': 'Objects in ' + app.label });
        if (!objects.length) {
            var empty = objectFilterOn() ? 'No matching objects.' :
                shownTypeCount() < state.data.types.length ? 'No objects of the selected types.' :
                    'No knowledge objects visible to your account.';
            $list.append(el('li', 'ea-empty', empty + (app.target ? ' Drop objects here to move or copy them.' : '')));
        }
        $.each(objects, function (i, item) {
            $list.append(item.clone ? renderClone(item.clone) :
                item.ghostOf ? (item.out ? renderMovingOut(item.ghostOf) : renderGhost(item.ghostOf)) :
                    renderObject(item));
        });
        if (hiddenStaged) {
            $list.append(el('li', 'ea-hidden-staged', hiddenStagedText(hiddenStaged)));
        }
        $box.append($list);
        return $box;
    }

    // ------------------------------------------------------------ the table view

    // The columns, in order. ``rank`` names the sort key a row carries for it (see tableRows).
    var TABLE_COLUMNS = [
        ['name', 'Name'], ['type', 'Type'], ['app', 'App'], ['owner', 'Owner'], ['sharing', 'Sharing'],
        ['state', 'State']
    ];
    var TABLE_COLUMN_LABELS = newMap();
    $.each(TABLE_COLUMNS, function (i, column) { TABLE_COLUMN_LABELS[column[0]] = column[1]; });
    // Private first, as the Sharing badges read from narrowest to widest.
    var SHARING_RANK = newMap();
    SHARING_RANK.user = 0;
    SHARING_RANK.app = 1;
    SHARING_RANK.global = 2;
    SHARING_RANK.system = 3;
    // Compares after any owner name (a user name never holds this character).
    var UNKNOWN_LAST = '\uffff';

    // One row per object on show (a staged copy or move is a badge on the object's own row, not a
    // row of its own) and one per staged clone, with the keys the sort compares worked out once:
    // a comparator that lower-cased or localeCompared would do that n log n times per redraw.
    function tableRows(apps, byApp) {
        var rows = [];
        $.each(apps, function (i, app) {
            $.each(byApp[app.name] || [], function (j, item) {
                if (item.ghostOf) { return; }
                var row;
                if (item.clone) {
                    // Its owner and sharing are not known until Splunk makes it: both sort after every
                    // known value (an empty owner would put the dashes first in Owner but last in Sharing).
                    row = { clone: item.clone, key: item.clone.key, name: item.clone.name, type: item.clone.type,
                        app: app, owner: UNKNOWN_LAST, sharing: 4, state: 0 };
                } else {
                    var acl = aclOf(item);
                    var staged = changeParts(item).length > 0;
                    row = { obj: item, key: item.key, name: item.name, type: item.type, app: app,
                        owner: acl.owner.toLowerCase(),
                        sharing: acl.sharing in SHARING_RANK ? SHARING_RANK[acl.sharing] : 4,
                        // Staged rows first, then disabled ones, then the rest.
                        state: staged ? 0 : item.disabled ? 1 : 2 };
                }
                row.nameKey = row.name.toLowerCase();
                row.typeKey = (state.typeLabels[row.type] || row.type).toLowerCase();
                row.appKey = app.label.toLowerCase();
                rows.push(row);
            });
        });
        return rows;
    }

    function sortTableRows(rows) {
        var column = state.tableSort.column;
        var sign = state.tableSort.dir === 'desc' ? -1 : 1;
        var field = { name: 'nameKey', type: 'typeKey', app: 'appKey', owner: 'owner', sharing: 'sharing',
            state: 'state' }[column] || 'nameKey';
        function order(a, b) { return a < b ? -1 : a > b ? 1 : 0; }
        return rows.sort(function (a, b) {
            // Ties always break the same way, ascending, so the order is stable whichever way it runs.
            return sign * order(a[field], b[field]) || order(a.nameKey, b.nameKey) ||
                order(a.appKey, b.appKey) || order(a.key, b.key);
        });
    }

    // ``tickable`` is how many drawn rows have a tick box and ``picked`` how many of them are ticked.
    // The header's own box acts on those rows only, never on rows the filters or the cap leave out.
    function tableHead(tickable, picked) {
        var head = node('thead');
        var tr = node('tr');
        var tickHead = setAttrs(node('th', 'ea-col-tick'), { scope: 'col' });
        if (tickable) {
            var all = setAttrs(node('input', 'ea-select-shown'), {
                type: 'checkbox', 'data-fid': 'selshown',
                'aria-label': 'Select all ' + plural(tickable, 'object') + ' shown',
                title: 'Select all objects shown in the table'
            });
            all.checked = picked === tickable;
            all.indeterminate = picked > 0 && picked < tickable;
            tickHead.appendChild(all);
        }
        tr.appendChild(tickHead);
        $.each(TABLE_COLUMNS, function (i, column) {
            var current = state.tableSort.column === column[0];
            var th = setAttrs(node('th'), { scope: 'col' });
            if (current) { th.setAttribute('aria-sort', state.tableSort.dir === 'desc' ? 'descending' : 'ascending'); }
            var button = setAttrs(node('button', 'ea-sort', column[1]), {
                type: 'button', 'data-fid': 'sort:' + column[0], 'data-sort': column[0]
            });
            if (current) {
                button.appendChild(setAttrs(node('span', 'ea-sort-arrow', state.tableSort.dir === 'desc' ? '▼' : '▲'),
                    { 'aria-hidden': 'true' }));
            }
            th.appendChild(button);
            tr.appendChild(th);
        });
        head.appendChild(tr);
        return head;
    }

    function appCell(app) {
        var td = node('td', 'ea-col-app');
        td.appendChild(node('span', null, app.label));
        // The folder name too, when the label is not it: two apps can share a label.
        if (app.label !== app.name) { td.appendChild(node('span', 'ea-muted ea-app-dir', app.name)); }
        return td;
    }

    function tableRow(row) {
        var obj = row.obj;
        var clone = row.clone;
        var typeLabel = state.typeLabels[row.type] || row.type;
        var pending = obj && state.pending[obj.key];
        var tr = node('tr', 'ea-row' + (clone ? ' ea-changed ea-ghost' : '') +
            (obj && changeParts(obj).length ? ' ea-changed' : '') + (pending && pending.del ? ' ea-deleted' : ''));
        // A clone's row opens its source's panel (the clone does not exist yet), as in the box.
        tr.setAttribute('data-key', clone ? clone.source : obj.key);

        // A staged clone is not an object yet (Boxes refuses to select it too): an empty cell keeps
        // the columns lined up.
        var tickCell = node('td', 'ea-col-tick');
        if (obj) { tickCell.appendChild(selectTick(obj, typeLabel)); }
        tr.appendChild(tickCell);

        var name = setAttrs(node('th', 'ea-col-name'), { scope: 'row' });
        name.appendChild(setAttrs(node('button', 'ea-object-name', row.name), clone ? {
            type: 'button', title: 'Staged clone of ' + typeLabel.toLowerCase() + ' ' + clone.sourceName,
            'data-fid': 'cloned:' + clone.key
        } : {
            type: 'button', title: typeLabel + ': ' + obj.name + ' (owner ' + aclOf(obj).owner + ')',
            'data-fid': 'open:' + obj.key
        }));
        if (obj && !obj.movable && !obj.removable) {
            // Icon only: the State column already says "default" for nothing staged.
            var lock = setAttrs(node('span', 'ea-locked'), { title: lockedTitle(obj) });
            lock.appendChild(icon('lock', 'Ships in the app\'s default folder'));
            name.appendChild(lock);
        }
        tr.appendChild(name);

        var type = node('td', 'ea-col-type');
        type.appendChild(icon(row.type));
        type.appendChild(document.createTextNode(' ' + typeLabel));
        tr.appendChild(type);

        tr.appendChild(appCell(row.app));

        if (clone) {
            // Splunk decides the clone's owner and sharing when it is made: do not guess.
            var unknown = 'Set by Splunk when the clone is made';
            tr.appendChild(setAttrs(node('td', 'ea-muted', '—'), { title: unknown }));
            tr.appendChild(setAttrs(node('td', 'ea-muted', '—'), { title: unknown }));
            var cloneState = node('td', 'ea-col-state');
            var text = 'clone of ' + clone.sourceName;
            var cloneBadge = node('span', 'ea-badge ea-badge-changed', text);
            cloneBadge.appendChild(discardButton(clone, { kind: 'clone', text: text })[0]);
            cloneState.appendChild(cloneBadge);
            tr.appendChild(cloneState);
            return tr;
        }

        var acl = aclOf(obj);
        tr.appendChild(node('td', 'ea-col-owner', acl.owner));
        var sharing = node('td', 'ea-col-sharing');
        // Colour-coded and always labelled, as in the box.
        sharing.appendChild(node('span', 'ea-badge ea-share ea-share-' + acl.sharing,
            SHARING_LABELS[acl.sharing] || acl.sharing));
        tr.appendChild(sharing);

        var stateCell = node('td', 'ea-col-state');
        var parts = changeParts(obj);
        if (obj.disabled) { stateCell.appendChild(node('span', 'ea-badge', 'disabled')); }
        $.each(parts, function (i, part) {
            var badge = node('span', 'ea-badge ea-badge-changed', part.text);
            badge.appendChild(discardButton(obj, part)[0]);
            stateCell.appendChild(badge);
        });
        if (!obj.disabled && !parts.length) { stateCell.appendChild(node('span', 'ea-muted', 'default')); }
        tr.appendChild(stateCell);
        return tr;
    }

    // The staged changes the filters keep out of every box, summed into one line under the table. A
    // move is counted where it goes only: the boxes also count "move away" at the source, and
    // adding that here would say one move twice.
    function hiddenStagedTotal(hidden) {
        var total = { copy: 0, move: 0, out: 0, del: 0, clone: 0, toggle: 0 };
        $.each(keys(hidden), function (i, app) {
            $.each(['copy', 'move', 'del', 'clone', 'toggle'], function (j, kind) { total[kind] += hidden[app][kind]; });
        });
        return total.copy + total.move + total.del + total.clone + total.toggle ? total : null;
    }

    function renderTable(apps, byApp, hidden, allTypes) {
        var rows = sortTableRows(tableRows(apps, byApp));
        var $wrap = el('div', 'ea-table-wrap');
        if (!rows.length) {
            // Apps on show with nothing to list (a staged new app): never a table of headers only.
            $wrap.append(el('p', 'ea-empty', objectFilterOn() ? 'No matching objects.' :
                !allTypes ? 'No objects of the selected types.' : 'No knowledge objects visible to your account.'));
        } else {
            if (rows.length > MAX_TABLE_ROWS) {
                // Above the table, so it is seen without scrolling past a thousand rows.
                // A staged change past the cap is not drawn, and the toolbar still counts it: say so.
                var cut = rows.slice(MAX_TABLE_ROWS);
                $.each(cut, function (i, row) { if (row.obj) { pastCap[row.obj.key] = true; } });
                var staged = $.grep(cut, function (row) { return row.state === 0; }).length;
                // With "Show selected only" on the filters are disabled: do not advise them.
                $wrap.append(el('p', 'ea-message ea-info', 'Showing the first ' + MAX_TABLE_ROWS + ' of ' +
                    rows.length + (state.selectedOnly ?
                        ' selected objects; sort by another column, or the other way, to see the rest.' :
                        ' objects; narrow them with the filters.') + (staged ? ' ' +
                    plural(staged, 'row with a staged change is', 'rows with staged changes are') +
                    ' not shown; sort by State to see ' + (staged === 1 ? 'it.' : 'them.') : '')));
            }
            var table = setAttrs(node('table', 'ea-objtable'), {
                'data-sort': state.tableSort.column + ':' + state.tableSort.dir
            });
            table.appendChild(node('caption', 'ea-sr-only', 'Knowledge objects'));
            var drawn = rows.slice(0, MAX_TABLE_ROWS);
            var tickable = $.grep(drawn, function (row) { return row.obj; });
            var picked = $.grep(tickable, function (row) { return state.selected[row.obj.key]; }).length;
            table.appendChild(tableHead(tickable.length, picked));
            var body = node('tbody');
            $.each(drawn, function (i, row) { body.appendChild(tableRow(row)); });
            table.appendChild(body);
            $wrap.append($(node('div', 'ea-table-scroll')).append(table));
        }
        var left = hiddenStagedTotal(hidden);
        if (left) { $wrap.append(el('p', 'ea-muted ea-hidden-staged-line', hiddenStagedText(left, state.selectedOnly))); }
        return $wrap;
    }

    function renderGrid() {
        pastCap = newMap();
        var byApp = objectsByApp();
        var hidden = hiddenStagedByApp();
        var onShow = appsOnShow(byApp, hidden);
        var apps = onShow.shown;
        // An app on show only because it holds a ticked object lists just those (and their staged rows).
        $.each(keys(onShow.only), function (i, name) {
            byApp[name] = $.grep(byApp[name], function (item) {
                return item.ghostOf ? state.selected[item.ghostOf.key] : state.selected[item.key];
            });
        });
        // Kept for the drag code: the apps the filters hid that can take a drop,
        // so dragstart does not rebuild the model of thousands of objects.
        hiddenTargets = {
            empty: $.grep(onShow.drop.empty, function (app) { return app.target; }),
            builtin: $.grep(onShow.drop.builtin, function (app) { return app.target; })
        };
        // Names the filters it was drawn with: tests wait on these, as the redraw
        // after a pause in typing is not otherwise observable.
        var $wrap = el('div', 'ea-grid-wrap').attr({ 'data-filter': state.filter, 'data-app-filter': state.appFilter,
            'data-owner-filter': state.ownerFilter, 'data-sharing-filter': state.sharingFilter,
            'data-state-filter': state.stateFilter });
        // The built-in apps the box actually hid: one on show for a ticked object or a staged change is not hidden.
        var builtinHidden = onShow.builtin.length;
        var typeCount = shownTypeCount();
        // ``shown``: every object row drawn. ``pinned``: those drawn only because they are ticked (they fail the
        // filters, or their app is on show only for them). Only ticked objects are tested, so this stays cheap.
        var shown = 0;
        var pinned = 0;
        var pinnedByApp = newMap();
        $.each(apps, function (i, app) {
            var real = $.grep(byApp[app.name] || [], function (item) { return !item.ghostOf && !item.clone; });
            shown += real.length;
            pinnedByApp[app.name] = onShow.only[app.name] ? real.length : $.grep(real, function (obj) {
                return state.selected[obj.key] && !matches(obj);
            }).length;
            pinned += pinnedByApp[app.name];
        });
        var matched = shown - pinned;
        var allTypes = typeCount === state.data.types.length;
        var extra = filterWords(false);
        extra = extra ? ', ' + extra : '';
        var countText = 'Showing ' + plural(apps.length, 'app') + ' and ' + plural(shown, 'object') + ' (' +
            (allTypes ? 'all types' : typeCount + ' of ' + state.data.types.length + ' types') + extra + ').';
        if (state.selectedOnly) {
            // The filters are off while this is on: say what is listed, and how to get them back.
            countText = 'Showing only the selected objects: ' + plural(shown, 'object') + ' in ' +
                plural(apps.length, 'app') + '. Turn off ' + quoted(SELECTED_ONLY_LABEL) + ' to use the filters again.';
        } else if (pinned) {
            // Part of the count line, so a filter's announcement says it too: the filter must not look broken.
            countText += ' ' + plural(pinned, 'object is', 'objects are') + ' listed only because ' +
                (pinned === 1 ? 'it is' : 'they are') + ' selected.';
        }
        gridCount = countText;
        var summary = countText;
        if (builtinHidden) {
            summary += ' ' + plural(builtinHidden, 'built-in app is', 'built-in apps are') +
                ' hidden; tick "Show Splunk\'s built-in apps" to see ' + (builtinHidden === 1 ? 'it.' : 'them.');
        }
        if (onShow.empty.length) {
            summary += ' ' + plural(onShow.empty.length, 'app with no matching objects is',
                'apps with no matching objects are') +
                ' hidden; untick ' + quoted(HIDE_EMPTY_LABEL) + ' to see ' + (onShow.empty.length === 1 ? 'it.' : 'them.');
        }
        $wrap.append(el('p', 'ea-muted ea-summary', summary));
        if (state.selectedOnly) {
            // Nothing to say about types or matches: the filters are not in use.
        } else if (!typeCount) {
            $wrap.append(el('p', 'ea-message ea-info', 'No object types are selected. Choose some under "Types".'));
        } else if (objectFilterOn() && !matched) {
            // The name filter alone keeps its sentence; with Owner, Sharing or State the filters are listed.
            var named = !menuFilterOn() ?
                'No objects match the filter ' + quoted(state.filter) : 'No objects match the filters: ' + filterWords(true);
            $wrap.append(el('p', 'ea-message ea-info', named +
                (builtinHidden || state.appFilter ? ' in the apps shown.' : '.') + (allTypes ? '' :
                ' Some types are hidden; choose "All" under "Types" to search every type.')));
        }
        if (!apps.length) {
            // The switch can hide every app: say so, rather than that none is visible.
            var none = state.appFilter ? 'No apps match the filter ' + quoted(state.appFilter) +
                (onShow.empty.length ? ' that have objects to list.' : '.') :
                (onShow.empty.length ? (menuFilterOn() ?
                    'No app has objects matching the filters: ' + filterWords(true) + '.' :
                    state.filter !== '' ? 'No app has objects matching ' + quoted(state.filter) + '.' :
                    'No app has any object to list.') :
                    'No apps are visible to your account.');
            $wrap.append(el('p', 'ea-empty', none));
            return $wrap;
        }
        if (state.view === 'table') { return $wrap.append(renderTable(apps, byApp, hidden, allTypes)); }
        var $grid = el('div', shown >= LARGE_GRID_ROWS ? 'ea-grid ea-grid-large' : 'ea-grid');
        $.each(apps, function (i, app) {
            // With "Show selected only" on, one summed line under the grid says what is not listed, as the Table does.
            $grid.append(renderApp(app, byApp[app.name] || [], state.selectedOnly ? null : hidden[app.name],
                { pinned: pinnedByApp[app.name], only: !!onShow.only[app.name] }));
        });
        $wrap.append($grid);
        var left = state.selectedOnly ? hiddenStagedTotal(hidden) : null;
        if (left) { $wrap.append(el('p', 'ea-muted ea-hidden-staged-line', hiddenStagedText(left, true))); }
        return $wrap;
    }

    // ---------------------------------------------------------------- panel

    function aclEditor(acl, enabled, prefix, onChange) {
        var $editor = el('div', 'ea-acl');
        var roles = ['*'].concat(state.data.roles);
        $.each(acl.read.concat(acl.write), function (i, role) {
            if ($.inArray(role, roles) === -1) { roles.push(role); }
        });
        var $table = el('table', 'ea-perms');
        var $head = el('tr');
        $head.append(el('th', null, 'Role'), el('th', null, 'Read'), el('th', null, 'Write'));
        $table.append(el('thead').append($head));
        var $body = el('tbody');
        $.each(roles, function (i, role) {
            var label = role === '*' ? 'Everyone (*)' : role;
            var $tr = el('tr').append(el('th', null, label).attr('scope', 'row'));
            $.each(['read', 'write'], function (j, kind) {
                $tr.append(el('td').append(el('input').attr({
                    type: 'checkbox', 'aria-label': kind + ' / ' + label, 'data-fid': prefix + kind + ':' + role
                }).prop({ checked: $.inArray(role, acl[kind]) !== -1, disabled: !enabled }).on('change', function () {
                    var list = $.grep(acl[kind], function (r) { return r !== role; });
                    if (this.checked) { list.push(role); }
                    var next = $.extend({}, acl);
                    next[kind] = list;
                    onChange(next);
                })));
            });
            $body.append($tr);
        });
        $editor.append($table.append($body));
        return $editor;
    }

    function ownerField(value, enabled, fid, onChange) {
        var listId = 'ea-users-list';
        var $input = el('input').attr({ type: 'text', list: listId, 'data-fid': fid, id: 'ea-owner',
            spellcheck: 'false' }).val(value).prop('disabled', !enabled);
        var $error = el('div', 'ea-field-error').attr({ id: 'ea-owner-error', role: 'alert' });
        $input.on('change', function () {
            var owner = $.trim($input.val());
            if (!owner) {
                $error.text('Owner is required. Use nobody for an object no one owns.');
                $input.attr({ 'aria-invalid': 'true', 'aria-describedby': 'ea-owner-error' });
                return;
            }
            onChange(owner);
        });
        var $list = el('datalist').attr('id', listId);
        $.each(['nobody'].concat(state.data.users), function (i, user) {
            $list.append(el('option').attr('value', user));
        });
        return el('div', 'ea-field').append(el('label', null, 'Owner').attr('for', 'ea-owner'), $input, $list, $error);
    }

    function sharingField(value, obj, enabled, fid, onChange, placeholder) {
        var $select = el('select').attr({ id: 'ea-sharing', 'data-fid': fid }).prop('disabled', !enabled);
        if (placeholder) { $select.append(el('option', null, placeholder).attr('value', '')); }
        $.each(SHARING_CHOICES, function (i, choice) {
            var $option = el('option', null, choice[1]).attr('value', choice[0]);
            if (obj && ((choice[0] === 'global' && !obj.can_share_global) || (choice[0] === 'app' && !obj.can_share_app))) {
                $option.prop('disabled', true);
            }
            $select.append($option);
        });
        $select.val(value).on('change', function () { onChange($select.val()); });
        var $field = el('div', 'ea-field').append(el('label', null, 'Sharing').attr('for', 'ea-sharing'), $select);
        // Say why a sharing level is unavailable rather than only greying it (S5).
        if (obj && enabled && (!obj.can_share_global || !obj.can_share_app)) {
            $field.append(el('div', 'ea-muted', 'Your account cannot share this object ' +
                (!obj.can_share_app ? 'with this app' + (!obj.can_share_global ? ' or ' : '') : '') +
                (!obj.can_share_global ? 'with all apps' : '') + ', so that choice is unavailable.'));
        }
        return $field;
    }

    function renderObjectPanel($panel, obj) {
        var typeLabel = state.typeLabels[obj.type] || obj.type;
        var pending = state.pending[obj.key];
        var acl = aclOf(obj);
        var $title = el('h2', 'ea-panel-title').attr({ tabindex: '-1', id: 'ea-panel-title' });
        $title.append(icon(obj.type, typeLabel), document.createTextNode(' ' + obj.name));
        $panel.append($title);
        $panel.append(el('p', 'ea-muted', typeLabel + ' in ' + appText(obj.app) + (obj.sharing === 'user' ? ', private to ' + obj.owner : '')));

        if (pending) {
            $panel.append(el('p', 'ea-badge ea-badge-changed ea-panel-state',
                'Staged: ' + changeBadges(obj).join(', ') + '. Apply to make the change.'));
        }

        var rerender = function () { render(); };
        var clonesOf = $.grep(keys(state.clones), function (key) { return state.clones[key].source === obj.key; });
        if (clonesOf.length) {
            $panel.append(el('p', 'ea-badge ea-badge-changed ea-panel-state', 'Staged: ' +
                plural(clonesOf.length, 'clone') + '. Apply to create ' + (clonesOf.length === 1 ? 'it.' : 'them.')));
        }

        var clonesStaged = clonesOf.length;
        // A staged move or copy is said as the object's row says it: the object is still in its own app
        // (the line under the title) until Apply.
        var $place = panelSection($panel, 'place', 'App, copy and clone',
            (pending && pending.moveTo ? 'moving to ' + appText(pending.moveTo) : 'in ' + appText(obj.app)) +
            (pending && pending.copyTo ? ', copying to ' + appText(pending.copyTo) : '') +
            (clonesStaged ? ', ' + plural(clonesStaged, 'clone') + ' staged' : ''),
            !!(pending && (pending.moveTo || pending.copyTo)) || clonesStaged > 0, false);

        // App (move)
        var $app = appOptions(el('select').attr({ id: 'ea-app', 'data-fid': 'panel-app' }), appOf(obj))
            .prop('disabled', !obj.movable || (pending && pending.del));
        if ($.inArray(obj.app, $.map(targetApps(), function (a) { return a.name; })) === -1) {
            $app.prepend(el('option', null, obj.app).attr('value', obj.app));
            $app.val(appOf(obj));
        }
        $app.on('change', function () {
            var hadCopy = pending && pending.copyTo;
            if (!targetFree(obj, $app.val())) { return; }
            var fits = withinCap(function () { setPending(obj, { moveTo: $app.val() }); });
            if (fits && hadCopy && $app.val() !== obj.app) {
                state.message = { kind: 'info', lines: ['Replaced the staged copy with a move: an object is either ' +
                    'moved or copied.'] };
            }
            rerender();
        });
        var $appField = el('div', 'ea-field').append(el('label', null, 'App').attr('for', 'ea-app'), $app);
        if (!obj.movable) {
            $appField.append(el('div', 'ea-muted', 'Ships in this app\'s default folder, so it cannot be moved or ' +
                'deleted. It can be copied to another app, and its permissions can still be changed.'));
            if (obj.local_file) {
                $appField.append(el('div', 'ea-muted', localChangesNote(obj)));
            }
        }
        $place.append($appField);

        var $copy = appOptions(el('select').attr({ id: 'ea-copy', 'data-fid': 'panel-copy' }),
            pending && pending.copyTo ? pending.copyTo : '', 'Do not copy')
            .prop('disabled', !obj.copyable || (pending && pending.del));
        $copy.on('change', function () {
            if ($copy.val() && !targetFree(obj, $copy.val())) { return; }
            var hadMove = pending && pending.moveTo;
            var fits = withinCap(function () { setPending(obj, { copyTo: $copy.val() || obj.app }); });
            if (fits && hadMove && $copy.val()) {
                state.message = { kind: 'info', lines: ['Replaced the staged move with a copy: an object is either ' +
                    'moved or copied.'] };
            }
            rerender();
        });
        var $copyField = el('div', 'ea-field').append(el('label', null, 'Copy to app').attr('for', 'ea-copy'), $copy);
        if (!obj.copyable) {
            $copyField.append(el('div', 'ea-muted', copyReason(obj)));
        } else {
            $copyField.append(el('div', 'ea-muted', 'Creates a second object with the same name, settings and ' +
                'permissions in that app. The original stays where it is.'));
            if (obj.type === 'nav') {
                $copyField.append(el('div', 'ea-muted', 'Refused if that app already has a menu of this name; ' +
                    'most apps have one called "default".'));
            } else if (obj.type === 'tag') {
                $copyField.append(el('div', 'ea-muted', 'Only enabled tags are copied.'));
            }
        }
        $place.append($copyField);

        // Not class ea-clone: that is the app box's "Clone..." button.
        var $cloneButton = el('button', 'btn', 'Clone in this app').attr({
            type: 'button', id: 'ea-clone-here', 'data-fid': 'panel-clone' })
            .prop('disabled', cloneBlocked(obj) || state.busy)
            .on('click', function () {
                withinCap(function () { stageClone(obj); });
                rerender();
            });
        var $cloneField = el('div', 'ea-field').append(el('label', null, 'Clone').attr('for', 'ea-clone-here'),
            $cloneButton);
        if (!obj.cloneable) {
            $cloneField.append(el('div', 'ea-muted', obj.copyable ?
                'Objects of this type cannot be cloned in their own app; copy them to another app instead.' :
                'Objects of this kind cannot be cloned or copied.'));
        } else if (pending && pending.del) {
            $cloneField.append(el('div', 'ea-muted', 'This object is staged for deletion.'));
        } else {
            $cloneField.append(el('div', 'ea-muted', 'Creates ' + quoted(cloneName(obj)) + ' in this app with ' +
                'the same settings and permissions.'));
        }
        $place.append($cloneField);

        var aclEnabled = obj.can_change_perms && !(pending && pending.del);
        var setAcl = function (next) {
            withinCap(function () { setPending(obj, { acl: next }); });
            rerender();
        };
        var $perms = panelSection($panel, 'perms', 'Permissions', sharingText(acl.sharing) + ', owner ' + acl.owner,
            !!(pending && pending.acl), false);
        if (!obj.can_change_perms) {
            $perms.append(el('p', 'ea-muted', 'Your account cannot change the permissions of this object.'));
        }
        $perms.append(sharingField(acl.sharing, obj, aclEnabled, 'panel-sharing', function (sharing) {
            setAcl($.extend({}, acl, { sharing: sharing }));
        }));
        $perms.append(ownerField(acl.owner, aclEnabled, 'panel-owner', function (owner) {
            setAcl($.extend({}, acl, { owner: owner }));
        }));
        if (acl.sharing === 'user') {
            $perms.append(el('p', 'ea-muted', 'A private object is visible only to its owner; it has no role permissions.'));
        } else {
            $perms.append(aclEditor(acl, aclEnabled, 'panel-', setAcl));
        }

        var $actions = el('div', 'ea-panel-actions');
        var toggleNote = null;
        if (hasToggle(pending)) {
            $actions.append(el('button', 'btn', obj.disabled ? 'Keep disabled' : 'Keep enabled')
                .attr({ type: 'button', 'data-fid': 'panel-untoggle' })
                .on('click', function () { setPending(obj, { disabled: null }); rerender(); }));
        } else {
            var wantDisabled = !obj.disabled;
            var toggleStopped = !obj.toggleable ? toggleReason(obj) :
                (pending && pending.del ? 'This object is staged for deletion.' : null);
            $actions.append(el('button', 'btn', wantDisabled ? 'Disable object' : 'Enable object')
                .attr({ type: 'button', 'data-fid': 'panel-toggle' })
                .prop('disabled', !!toggleStopped || state.busy)
                .on('click', function () {
                    var hadCopy = pending && pending.copyTo;
                    var fits = withinCap(function () { setPending(obj, { disabled: wantDisabled }); });
                    if (fits && hadCopy) {
                        state.message = { kind: 'info', lines: ['Replaced the staged copy with a ' +
                            (wantDisabled ? 'disable' : 'enable') + ': a copy cannot be disabled or enabled in ' +
                            'the same Apply.'] };
                    }
                    rerender();
                }));
            toggleNote = toggleStopped;
        }
        if (pending && pending.del) {
            $actions.append(el('button', 'btn', 'Keep this object').attr({ type: 'button', 'data-fid': 'panel-undelete' })
                .on('click', function () { setPending(obj, { del: false }); rerender(); }));
        } else {
            $actions.append(el('button', 'btn ea-danger', 'Delete object').attr({ type: 'button', 'data-fid': 'panel-delete' })
                .prop('disabled', !obj.removable)
                .attr('title', obj.removable ? 'Stage this object for deletion' : (obj.local_file ?
                    localChangesNote(obj) : 'Objects in the default folder cannot be deleted'))
                .on('click', function () { withinCap(function () { setPending(obj, { del: true }); }); rerender(); }));
        }
        if (pending) {
            $actions.append(el('button', 'btn', 'Undo staged changes').attr({ type: 'button', 'data-fid': 'panel-undo' })
                .on('click', function () { state.capRefusal = null; delete state.pending[obj.key]; rerender(); }));
        }
        $panel.append($actions);
        // Visible beside the button, not only a title: a disabled button explains itself.
        if (toggleNote) { $panel.append(el('p', 'ea-muted ea-toggle-reason', toggleNote)); }

        // The settings section: its heading says what is inside while it is collapsed.
        var details = state.details[obj.key];
        var staged = keys(stagedSettings(obj)).length > 0;
        var typing = settingsTyping(obj);
        if (!details || details === 'loading') {
            var $loading = panelSection($panel, 'settings', 'Settings', 'Loading...', staged, typing);
            $loading.append(el('p', 'ea-muted', 'Loading settings...'));
            loadDetails(obj);
        } else if (details.error) {
            var $failed = panelSection($panel, 'settings', 'Settings', 'could not be loaded', staged, typing);
            $failed.append(el('p', 'ea-message ea-error', 'Could not load the settings. ' + details.error));
        } else {
            var filtered = !!$.trim(state.settingFilter[obj.key] || '');
            var $settings = panelSection($panel, 'settings', details.explicit ? 'Settings set in this object' : 'Settings',
                plural(ownSettings(obj, details).length, 'setting') + (filtered ? ', filtered' : ''), staged, typing);
            renderSettings($settings, obj, details);
        }
    }

    function sharingText(sharing) {
        var found = $.grep(SHARING_CHOICES, function (choice) { return choice[0] === sharing; })[0];
        return found ? found[1] : sharing;
    }

    // An edit that differs from its original, or a started new setting: what closing the panel would lose.
    // Derived from the drafts on every draw, so the mark clears with them on every path.
    function settingsTyping(obj) {
        var edit = state.settingEdit;
        var add = state.settingAdd[obj.key];
        return !!((edit && edit.key === obj.key && edit.value !== edit.original) || (add && (add.name || add.value)));
    }

    // The settings the panel lists as the object's own: its stanza's, then the ones staged as new. Without an
    // explicit list (every setting is its own) it is all the settings splunkd reports.
    function ownSettings(obj, details) {
        var own = details.explicit ? details.explicit.slice() : [];
        var names = newMap();
        $.each(own, function (i, setting) { names[setting.name] = true; });
        var staged = stagedSettings(obj);
        $.each(keys(staged), function (i, name) {
            if (!names[name]) { own.push({ name: name, value: staged[name].value, truncated: false, secret: false, overrides: [] }); }
        });
        own.sort(function (a, b) { return a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1; });
        return details.explicit ? own : details.settings.slice();
    }

    // One collapsible section of the object panel: a heading whose button opens and closes it, and the body
    // (returned) that stays on the page, hidden, while collapsed so what was typed in it is not lost.
    function panelSection($panel, id, title, summary, changed, typing) {
        var open = !!state.panelSections[id];
        var bodyId = 'ea-section-' + id;
        var $button = el('button', 'ea-section-toggle').attr({ type: 'button', 'data-fid': 'panel-section:' + id,
            'aria-expanded': open ? 'true' : 'false', 'aria-controls': bodyId });
        $button.append(el('span', 'ea-section-chevron', open ? '\u25BE' : '\u25B8').attr('aria-hidden', 'true'),
            el('span', 'ea-section-title', title));
        if (!open) {
            // Spaces between the parts, so the button's name reads as words.
            $button.append(document.createTextNode(' '), el('span', 'ea-section-summary', summary));
            if (changed) { $button.append(document.createTextNode(' '), el('span', 'ea-badge ea-badge-changed ea-section-changed', 'changed')); }
            if (typing) { $button.append(document.createTextNode(' '), el('span', 'ea-section-typing', 'typing not staged')); }
        }
        $button.on('click', function () {
            var panel = $root.find('.ea-panel')[0];
            var top = panel ? panel.scrollTop : 0;
            state.panelSections[id] = !open;
            renderPanel();
            // The redraw puts focus back by data-fid; Safari does not focus a clicked button, so say it.
            focusFid('panel-section:' + id);
            panel = $root.find('.ea-panel')[0];
            if (panel) { panel.scrollTop = top; }
        });
        var $body = el('div', 'ea-section-body').attr({ id: bodyId, 'data-section-body': id });
        if (!open) { $body.attr('hidden', 'hidden'); }
        $panel.append(el('div', 'ea-panel-section').append(el('h3', 'ea-section-heading').append($button), $body));
        return $body;
    }

    var LAYER_TEXT = { 'default': 'default', local: 'local', user: 'private' };

    // ------------------------------------------------------------ settings
    //
    // The panel's settings section. Own settings (read from the object's
    // stanza) can be edited and added when splunkd and the account allow it
    // (details.editable); an edit is staged on the object like any other
    // change, with the old and the new value, and written by Apply. There is
    // no delete: splunkd has no call that removes one setting.

    function stagedSettings(obj) {
        var pending = state.pending[obj.key];
        return pending && pending.settings ? pending.settings : newMap();
    }

    // Stage ``value`` for a setting; staging what it already is drops the edit.
    function stageSetting(obj, name, value, previous) {
        var map = newMap();
        var current = stagedSettings(obj);
        $.each(keys(current), function (i, other) { map[other] = current[other]; });
        if (value === previous) { delete map[name]; } else { map[name] = { value: value, previous: previous }; }
        setPending(obj, { settings: map });
    }

    function focusFid(fid) {
        var find = function () {
            return $root.find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0];
        };
        var found = find();
        // A control inside a collapsed section: the page itself moves focus there (after Stage, Discard,
        // Edit, Cancel), so open the section, and only then, rather than focus nothing.
        for (var node = found && found.parentNode; node && node !== $root[0]; node = node.parentNode) {
            var section = node.getAttribute && node.getAttribute('data-section-body');
            if (section && node.hasAttribute('hidden')) {
                state.panelSections[section] = true;
                renderPanel();
                found = find();
                break;
            }
        }
        if (found) { found.focus(); }
    }

    // Copy with the clipboard API where the page may use it, else a hidden
    // textarea and execCommand (plain-http Splunk Web is not a secure context).
    function copyText(text, done) {
        var fallback = function () {
            var back = document.activeElement;
            var area = document.createElement('textarea');
            area.value = text;
            area.setAttribute('readonly', '');
            area.style.position = 'fixed';
            area.style.opacity = '0';
            document.body.appendChild(area);
            area.select();
            var ok = false;
            try { ok = document.execCommand('copy'); } catch (ignore) { ok = false; }
            document.body.removeChild(area);
            if (back && back.focus) { back.focus(); }
            return ok;
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(fallback()); });
        } else {
            done(fallback());
        }
    }

    // A value in a code block. The Copy button is drawn on hover and on
    // keyboard focus (the block is focusable through the button), and is left
    // out for a masked secret and for a value shown shortened, where it would
    // copy something other than the value.
    function valueBlock(name, text, truncated, secret, fid, extraClass) {
        var $wrap = el('div', 'ea-setting-value' + (extraClass ? ' ' + extraClass : ''));
        $wrap.append(el('pre', 'ea-code').append(el('code', null, text + (truncated ? ' ... (shortened)' : ''))));
        if (!truncated && !secret) {
            var $copy = el('button', 'btn btn-link ea-copy', 'Copy').attr({
                type: 'button', 'data-fid': fid, 'aria-label': 'Copy the value of ' + name
            });
            $copy.on('click', function () {
                copyText(text, function (ok) {
                    $copy.text(ok ? 'Copied' : 'Not copied');
                    $liveStatus.text('');
                    setTimeout(function () {
                        $liveStatus.text(ok ? 'Copied the value of ' + name + '.' : 'Could not copy the value of ' + name + '.');
                    }, 50);
                    setTimeout(function () { $copy.text('Copy'); }, 2000);
                });
            });
            $wrap.append($copy);
        }
        return $wrap;
    }

    // Where an edit is written, in words.
    function destinationText(obj, details) {
        var conf = details.explicit_conf + '.conf';
        if (details.edit_layer === 'user') {
            return 'the owner\'s private ' + conf + ' for ' + appText(obj.app);
        }
        return obj.app === 'system' ? 'etc/system/local/' + conf : 'the ' + conf + ' in ' + appText(obj.app) + '\'s local folder';
    }

    function nameProblem(obj, details, name) {
        if (!name) { return ''; }
        var taken = false;
        $.each(details.explicit || [], function (i, own) { if (own.name === name) { taken = true; } });
        if (taken || stagedSettings(obj)[name]) {
            return quoted(name) + ' is already set or staged: edit it in the list.';
        }
        if (name.length > 256 || /[=\u0000-\u001f]/.test(name) || /^[\[#]/.test(name) || name !== $.trim(name) ||
                name.indexOf('eai:') === 0) {
            return quoted(name) + ' is not a name a setting can have.';
        }
        if (details.free_text || $.inArray(name, details.addable) !== -1) { return ''; }
        var matched = false;
        $.each(details.addable_patterns, function (i, pattern) {
            try { if (new RegExp('^(?:' + pattern + ')$').test(name)) { matched = true; } } catch (ignore) { /* not a pattern JS reads */ }
        });
        return matched ? '' : 'splunkd does not list ' + quoted(name) + ' as a setting of this kind of object.';
    }

    function settingEditor(obj, details, setting) {
        var edit = state.settingEdit;
        var $editor = el('div', 'ea-setting-editor');
        var id = 'ea-edit-value';
        $editor.append(el('label', 'ea-setting-label', 'New value of ' + setting.name).attr('for', id));
        var $area = el('textarea', 'ea-setting-input').attr({ id: id, rows: 4, spellcheck: 'false',
            'data-fid': 'setting-edit-value:' + setting.name }).val(edit.value)
            .on('input', function () { edit.value = $area.val(); });
        $editor.append($area);
        if (setting.layer === 'default') {
            $editor.append(el('p', 'ea-muted', 'This setting is set in the app\'s default folder. Staging a new value ' +
                'writes it as a local setting, which then stays when the default changes.'));
        }
        var $actions = el('div', 'ea-panel-actions');
        $actions.append(el('button', 'btn btn-primary', 'Stage change').attr({ type: 'button',
            'data-fid': 'setting-stage:' + setting.name }).on('click', function () {
            // Over the cap: the editor stays open with what was typed.
            if (!withinCap(function () { stageSetting(obj, setting.name, $area.val(), setting.value); })) {
                render();
                focusFid('setting-edit-value:' + setting.name);
                return;
            }
            state.settingEdit = null;
            render();
            focusFid('setting-edit:' + setting.name);
        }));
        $actions.append(el('button', 'btn', 'Cancel').attr({ type: 'button',
            'data-fid': 'setting-cancel:' + setting.name }).on('click', function () {
            state.settingEdit = null;
            renderPanel();
            focusFid('setting-edit:' + setting.name);
        }));
        return $editor.append($actions);
    }

    // One setting as a dt/dd pair of the list. ``setting`` has name, value,
    // truncated and, for an own setting, layer, secret and overrides.
    function appendSetting($dl, obj, details, setting, inherited) {
        var staged = stagedSettings(obj)[setting.name];
        var editing = state.settingEdit && state.settingEdit.key === obj.key && state.settingEdit.name === setting.name;
        var $dt = el('dt').append(el('span', 'ea-setting-name', setting.name));
        if (setting.layer) {
            $dt.append(el('span', 'ea-badge ea-setting-layer', LAYER_TEXT[setting.layer] || setting.layer)
                .attr('title', setting.layer === 'user' ? 'Set in the owner\'s private folder' :
                    'Set in the app\'s ' + setting.layer + ' folder'));
        }
        if (inherited) {
            $dt.append(el('span', 'ea-badge ea-setting-inherited', 'inherited').attr('title',
                'Not set in this object: it comes from a default'));
        }
        if (staged) {
            $dt.append(el('span', 'ea-badge ea-badge-changed ea-setting-staged-badge',
                staged.previous === null ? 'new, staged' : 'staged'));
        }
        $dl.append($dt);
        var $dd = el('dd', 'ea-setting' + (staged ? ' ea-setting-staged' : ''));
        var fid = 'copy:' + setting.name;
        if (staged) {
            if (staged.previous !== null) {
                $dd.append(el('div', 'ea-setting-label', 'Old value'));
                $dd.append(valueBlock(setting.name, staged.previous, false, false, fid + ':old', 'ea-setting-old'));
            }
            $dd.append(el('div', 'ea-setting-label', 'New value'));
            $dd.append(valueBlock(setting.name, staged.value, false, false, fid + ':new', 'ea-setting-new'));
            $dd.append(el('p', 'ea-muted ea-setting-note', 'Apply writes this to ' + destinationText(obj, details) +
                (setting.layer === 'default' ? ', as a local setting that overrides the default' : '') +
                '. The object keeps its sharing and permissions.'));
            $dd.append(el('button', 'btn btn-link ea-setting-discard', 'Discard this change').attr({ type: 'button',
                'data-fid': 'setting-discard:' + setting.name, 'aria-label': 'Discard the staged change to ' + setting.name })
                .prop('disabled', state.busy).on('click', function () {
                    // Staging the old value again drops the edit.
                    stageSetting(obj, setting.name, staged.previous, staged.previous);
                    render();
                    focusFid(staged.previous === null ? 'setting-add-name' : 'setting-edit:' + setting.name);
                }));
            $dl.append($dd);
            return;
        }
        if (editing) {
            $dd.append(settingEditor(obj, details, setting));
            $dl.append($dd);
            return;
        }
        $dd.append(valueBlock(setting.name, setting.value, setting.truncated, setting.secret, fid, null));
        var lower = setting.overrides || [];
        if (lower.length) {
            var showKey = obj.key + '\u0000' + setting.name;
            var shown = !!state.showDefault[showKey];
            var hasDefault = $.grep(lower, function (o) { return o.layer === 'default'; }).length > 0;
            $dd.append(el('button', 'btn btn-link ea-show-default', (shown ? 'Hide ' : 'Show ') +
                (hasDefault ? 'default value' : 'overridden value')).attr({
                type: 'button', 'data-fid': 'show-default:' + setting.name, 'aria-expanded': shown ? 'true' : 'false',
                'aria-label': (shown ? 'Hide ' : 'Show ') + (hasDefault ? 'the default value of ' : 'the overridden value of ') + setting.name
            }).on('click', function () {
                if (state.showDefault[showKey]) { delete state.showDefault[showKey]; } else { state.showDefault[showKey] = true; }
                renderPanel();
            }));
            if (shown) {
                $.each(lower.slice().reverse(), function (i, other) {
                    var $row = el('div', 'ea-setting-lower');
                    $row.append(el('div', 'ea-setting-label', 'Value in ' + (LAYER_TEXT[other.layer] || other.layer) +
                        (other.layer === 'default' ? ' (hidden by the local value)' : ' (hidden)')));
                    $row.append(valueBlock(setting.name, other.value, other.truncated, setting.secret,
                        fid + ':' + other.layer, 'ea-setting-default'));
                    $dd.append($row);
                });
            }
        }
        if (!inherited && details.editable && !setting.secret && !setting.truncated) {
            $dd.append(el('button', 'btn ea-setting-edit', 'Edit').attr({ type: 'button',
                'data-fid': 'setting-edit:' + setting.name, 'aria-label': 'Edit ' + setting.name })
                .prop('disabled', state.busy).on('click', function () {
                    // original: what the editor started with, so "typed" means a change from it.
                    state.settingEdit = { key: obj.key, name: setting.name, value: setting.value,
                        original: setting.value };
                    renderPanel();
                    focusFid('setting-edit-value:' + setting.name);
                }));
        }
        if (!inherited && details.editable && (setting.secret || setting.truncated)) {
            $dd.append(el('div', 'ea-muted', setting.secret ? 'Masked value: edit it in the .conf file.' :
                'Too long to edit here: edit it in the .conf file.'));
        }
        $dl.append($dd);
    }

    function settingsList(obj, details, list, inheritedNames) {
        var $dl = el('dl', 'ea-settings');
        $.each(list, function (i, setting) {
            appendSetting($dl, obj, details, setting, !!(inheritedNames && inheritedNames[setting.name]));
        });
        return $dl;
    }

    function addSettingForm($panel, obj, details) {
        var draft = state.settingAdd[obj.key] = state.settingAdd[obj.key] || { name: '', value: '' };
        $panel.append(el('h4', null, 'Add a setting'));
        var hint = details.free_text ?
            'splunkd lists no settings for this kind of object: type the name of the setting.' :
            (details.addable.length ? 'Choose one of the ' + plural(details.addable.length, 'setting') +
                ' splunkd lists for this kind of object, or start typing.' : '') +
            (details.addable_patterns.length ? ' Names matching ' + details.addable_patterns.join(', ') + ' also work.' : '');
        var $name = el('input').attr({ type: 'text', id: 'ea-add-name', list: 'ea-add-names', spellcheck: 'false',
            autocomplete: 'off', 'data-fid': 'setting-add-name', 'aria-describedby': 'ea-add-hint ea-add-problem' }).val(draft.name);
        var $list = el('datalist').attr('id', 'ea-add-names');
        $.each(details.addable, function (i, name) { $list.append(el('option').attr('value', name)); });
        var $problem = el('div', 'ea-muted ea-setting-problem').attr('id', 'ea-add-problem');
        var $area = el('textarea', 'ea-setting-input').attr({ id: 'ea-add-value', rows: 3, spellcheck: 'false',
            'data-fid': 'setting-add-value' }).val(draft.value);
        var $stage = el('button', 'btn btn-primary', 'Stage new setting').attr({ type: 'button', 'data-fid': 'setting-add-stage' });
        var update = function () {
            var problem = nameProblem(obj, details, draft.name);
            $problem.text(problem);
            $name.attr('aria-invalid', problem ? 'true' : 'false');
            $stage.prop('disabled', !draft.name || !!problem || state.busy);
        };
        $name.on('input', function () { draft.name = $.trim($name.val()); update(); });
        $area.on('input', function () { draft.value = $area.val(); });
        $stage.on('click', function () {
            if (nameProblem(obj, details, draft.name) || !draft.name) { return; }
            var added = draft.name;
            // Over the cap: the form keeps what was typed.
            if (!withinCap(function () { stageSetting(obj, added, draft.value, null); })) {
                render();
                focusFid('setting-add-value');
                return;
            }
            delete state.settingAdd[obj.key];
            render();
            focusFid('setting-discard:' + added);
        });
        $panel.append(el('div', 'ea-field').append(el('label', null, 'Setting name').attr('for', 'ea-add-name'),
            $name, $list, el('div', 'ea-muted').attr('id', 'ea-add-hint').text(hint), $problem));
        $panel.append(el('div', 'ea-field').append(el('label', null, 'Value').attr('for', 'ea-add-value'), $area));
        $panel.append($stage);
        update();
    }

    var EDIT_NOTES = {
        kind: 'The settings of this kind of object are not edited here: dashboards, navigation menus and prebuilt ' +
            'panels are better edited in Splunk\'s own editors, and a lookup table file has no settings.',
        capability: 'Editing settings needs the admin_all_objects capability, as it reads and checks the ' +
            'configuration files.',
        write: 'Your account cannot write to this object, so its settings are read-only here.'
    };

    // The object's own settings first (read from its stanza in its app's
    // default and local files, as btool does); everything it inherits
    // (from [default] stanzas and etc/system/default) on request, or when the
    // filter has text.
    function renderSettings($panel, obj, details) {
        var showAll = state.showAllSettings[obj.key];
        var explicit = details.explicit;
        var text = ($.trim(state.settingFilter[obj.key] || '')).toLowerCase();
        var matches = function (setting) {
            return !text || setting.name.toLowerCase().indexOf(text) !== -1 ||
                String(setting.value).toLowerCase().indexOf(text) !== -1;
        };
        // Staged new settings are not in the file yet: list them with the own ones.
        var own = explicit ? ownSettings(obj, details) : [];
        var ownNames = newMap();
        $.each(own, function (i, setting) { ownNames[setting.name] = true; });
        var staged = stagedSettings(obj);

        if (explicit) {
            $panel.append(el('p', 'ea-muted', 'From its [' + obj.name + '] stanza in ' + details.explicit_conf +
                '.conf. Settings it inherits from defaults are listed only when you filter or ask for them.'));
            // A private object lives under etc/users and a props-based one is a line of a shared
            // stanza: the tab can show neither, so neither is offered the link.
            if (details.explicit_conf !== 'props' && obj.sharing !== 'user') {
                $panel.append(el('button', 'btn btn-link ea-show-precedence', 'Show in Configuration precedence').attr({
                    type: 'button', 'data-fid': 'panel-precedence'
                }).on('click', function () { showInPrecedence(obj, details); }));
            }
        } else {
            $panel.append(el('p', 'ea-muted', details.explicit_note === 'capability' ?
                'All settings, including inherited defaults: telling the object\'s own settings apart needs the ' +
                'admin_all_objects capability, as it reads the configuration files.' :
                'All of this object\'s settings are its own.'));
        }
        if (!details.editable && EDIT_NOTES[details.edit_note]) {
            $panel.append(el('p', 'ea-muted ea-edit-note', EDIT_NOTES[details.edit_note]));
        }
        if (!own.length && !details.settings.length) {
            $panel.append(el('p', 'ea-muted', 'This object has no settings to show.'));
        } else {
            var $filter = el('input', 'ea-setting-filter').attr({ type: 'text', id: 'ea-setting-filter',
                'data-fid': 'setting-filter', spellcheck: 'false', autocomplete: 'off' }).val(state.settingFilter[obj.key] || '')
                .on('input', function () {
                    state.settingFilter[obj.key] = $filter.val();
                    renderPanel();
                });
            $panel.append(el('div', 'ea-field').append(el('label', null, 'Filter settings').attr('for', 'ea-setting-filter'),
                $filter, el('div', 'ea-muted', 'Matches names and values, including settings the object inherits.')));
        }

        if (text) {
            // Everything that matches: own settings, then inherited ones.
            // Staged settings stay listed whatever the filter says, so a stage never seems to vanish.
            var shown = $.grep(own, function (setting) { return matches(setting) || !!staged[setting.name]; });
            var inheritedNames = newMap();
            $.each(details.settings, function (i, setting) {
                if (ownNames[setting.name] || staged[setting.name] || !matches(setting)) { return; }
                inheritedNames[setting.name] = true;
                shown.push(setting);
            });
            $panel.append(el('p', 'ea-muted ea-setting-count', plural(shown.length, 'setting') + ' match' +
                (shown.length === 1 ? 'es' : '') + ' ' + quoted($.trim(state.settingFilter[obj.key])) + '.'));
            if (shown.length) { $panel.append(settingsList(obj, details, shown, inheritedNames)); }
        } else if (explicit) {
            if (own.length) {
                $panel.append(settingsList(obj, details, own));
            } else {
                $panel.append(el('p', 'ea-muted', 'None: every setting of this object comes from defaults.'));
            }
            if (details.settings.length > explicit.length) {
                $panel.append(el('button', 'btn btn-link ea-show-all', showAll ? 'Hide the inherited settings' :
                    'Show all ' + plural(details.settings.length, 'setting') + ', including inherited defaults').attr({
                    type: 'button', 'data-fid': 'show-all:' + obj.key, 'aria-expanded': showAll ? 'true' : 'false'
                }).on('click', function () {
                    if (state.showAllSettings[obj.key]) { delete state.showAllSettings[obj.key]; } else {
                        state.showAllSettings[obj.key] = true;
                    }
                    renderPanel();
                }));
                if (showAll) {
                    $panel.append(el('h4', null, 'All settings, as splunkd reports them'));
                    $panel.append(settingsList(obj, details, details.settings));
                }
            }
        } else if (details.settings.length) {
            $panel.append(settingsList(obj, details, details.settings));
        }

        if (details.editable) {
            if (details.addable.length || details.addable_patterns.length || details.free_text) {
                addSettingForm($panel, obj, details);
            } else if (details.explicit_conf === 'props') {
                $panel.append(el('p', 'ea-muted', 'This object is the one line shown: the other lines of its stanza ' +
                    'belong to other objects, so settings are not added here.'));
            }
            $panel.append(el('p', 'ea-muted ea-no-delete', 'A local setting cannot be removed here, so there is no delete. ' +
                'Writing the default value back would not remove it either: edit the .conf file to remove it.'));
        }
    }

    // The panel for one app's own permissions: the same two settings as Apps >
    // Manage Apps > Permissions. Every change is staged at once, as in the
    // object panel, so nothing typed here is lost on closing.
    function renderAppPermsPanel($panel) {
        var app = state.apps[state.panel.app];
        var acl = appAclOf(app);
        var staged = !!state.appAcls[app.name];
        $panel.append(el('h2', 'ea-panel-title', 'Permissions of ' + app.label).attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-muted').append(el('code', null, app.name)));
        if (staged) {
            $panel.append(el('p', 'ea-badge ea-badge-changed ea-panel-state',
                'Staged: permissions changed. Apply to make the change.'));
        }
        var setAcl = function (next) {
            withinCap(function () { setAppAcl(app, next); });
            render();
        };
        var $set = el('fieldset', 'ea-export-choice ea-app-sharing');
        $set.append(el('legend', null, 'Sharing for config-file-only objects'));
        $.each([['app', 'This app only (' + app.label + ')', app.can_share_app],
            ['global', 'All apps (system)', app.can_share_global]], function (i, option) {
            var $label = el('label', 'ea-check');
            $label.append(el('input').attr({ type: 'radio', name: 'ea-app-sharing', value: option[0],
                'data-fid': 'appperms-sharing:' + option[0] })
                .prop({ checked: acl.sharing === option[0], disabled: !option[2] })
                .on('change', function () {
                    if (this.checked) { setAcl($.extend({}, acl, { sharing: option[0] })); }
                }));
            $label.append(document.createTextNode(' ' + option[1]));
            $set.append($label);
        });
        $panel.append($set);
        if (!app.can_share_app || !app.can_share_global) {
            $panel.append(el('p', 'ea-muted', 'Your account cannot share this app ' +
                (!app.can_share_app ? 'with this app only' + (!app.can_share_global ? ' or ' : '') : '') +
                (!app.can_share_global ? 'with all apps' : '') + ', so that choice is unavailable.'));
        }
        $panel.append(aclEditor(acl, true, 'appperms-', setAcl));
        if (!acl.read.length) {
            $panel.append(el('p', 'ea-message ea-error ea-panel-warning', 'No role will be able to read this app.')
                .attr('role', 'alert'));
        }
        var $actions = el('div', 'ea-panel-actions');
        if (staged) {
            $actions.append(el('button', 'btn', 'Undo staged changes').attr({ type: 'button', 'data-fid': 'appperms-undo' })
                .on('click', function () { state.capRefusal = null; delete state.appAcls[app.name]; render(); }));
        }
        $actions.append(el('button', 'btn', 'Close').attr({ type: 'button', 'data-fid': 'appperms-close' })
            .on('click', closePanel));
        $panel.append($actions);
    }

    function renderBulkPanel($panel) {
        var selected = $.map(keys(state.selected), function (k) { return state.byKey[k] || null; });
        var editable = $.grep(selected, function (obj) { return obj.can_change_perms; });
        var draft = state.panel.draft = state.panel.draft || { sharing: '', owner: '', perms: false,
            acl: { sharing: 'app', owner: '', read: ['*'], write: [] } };
        var canStage = function () {
            return editable.length > 0 && !!(draft.sharing || draft.owner || draft.perms);
        };
        $panel.append(el('h2', 'ea-panel-title', 'Permissions for ' + plural(selected.length, 'selected object'))
            .attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-muted', 'Fields left unchanged keep each object\'s own value. ' +
            (selected.length - editable.length ? plural(selected.length - editable.length, 'object') +
                ' cannot be re-permissioned by your account and will be skipped.' : '')));

        $panel.append(sharingField(draft.sharing, null, true, 'bulk-sharing', function (sharing) {
            draft.sharing = sharing;
            renderPanel();
        }, 'Leave unchanged'));
        var $owner = el('input').attr({ type: 'text', list: 'ea-users-list', id: 'ea-owner', 'data-fid': 'bulk-owner',
            placeholder: 'Leave unchanged', spellcheck: 'false' }).val(draft.owner)
            .on('input', function () {
                draft.owner = $.trim($owner.val());
                $root.find('[data-fid="bulk-stage"]').prop('disabled', !canStage());
            });
        var $list = el('datalist').attr('id', 'ea-users-list');
        $.each(['nobody'].concat(state.data.users), function (i, user) { $list.append(el('option').attr('value', user)); });
        $panel.append(el('div', 'ea-field').append(el('label', null, 'Owner').attr('for', 'ea-owner'), $owner, $list));

        var $perms = el('label', 'ea-check');
        $perms.append(el('input').attr({ type: 'checkbox', 'data-fid': 'bulk-perms' }).prop('checked', draft.perms)
            .on('change', function () { draft.perms = this.checked; renderPanel(); }));
        $perms.append(document.createTextNode(' Replace read and write roles'));
        $panel.append($perms);
        if (draft.perms) {
            $panel.append(aclEditor(draft.acl, true, 'bulk-', function (next) {
                draft.acl = next;
                renderPanel();
            }));
            $panel.append(el('p', 'ea-muted', 'Role permissions do not apply to objects that end up private.'));
        }

        var $actions = el('div', 'ea-panel-actions');
        $actions.append(el('button', 'btn btn-primary', 'Stage for ' + plural(editable.length, 'object'))
            .attr({ type: 'button', 'data-fid': 'bulk-stage' })
            .prop('disabled', !canStage())
            .on('click', function () {
                var staged = 0;
                var refused = 0;
                var fits = withinCap(function () {
                    $.each(editable, function (i, obj) {
                        // A sharing level splunkd says this object cannot take
                        // would only fail at Apply; skip it now and say so.
                        if ((draft.sharing === 'global' && !obj.can_share_global) ||
                                (draft.sharing === 'app' && !obj.can_share_app)) {
                            refused += 1;
                            return;
                        }
                        var acl = aclOf(obj);
                        var next = $.extend({}, acl);
                        if (draft.sharing) { next.sharing = draft.sharing; }
                        if (draft.owner) { next.owner = draft.owner; }
                        if (draft.perms) { next.read = draft.acl.read.slice(); next.write = draft.acl.write.slice(); }
                        setPending(obj, { acl: next });
                        // setPending drops an edit that matches the object as it is.
                        if (state.pending[obj.key] && state.pending[obj.key].acl) { staged += 1; }
                    });
                });
                if (!fits) {
                    // Over the cap: the panel stays open with its choices.
                    render();
                    focusFid('bulk-stage');
                    return;
                }
                var lines = staged ? ['Staged permission changes for ' + plural(staged, 'object') +
                    '. Apply to make them.'] : ['Nothing was staged.'];
                if (refused) {
                    lines.push(plural(refused, 'object') + ' cannot be shared that way by your account and ' +
                        (refused === 1 ? 'was' : 'were') + ' left unchanged.');
                }
                state.message = { kind: 'info', lines: lines };
                closePanel();
            }));
        $actions.append(el('button', 'btn', 'Cancel').attr({ type: 'button', 'data-fid': 'bulk-cancel' })
            .on('click', closePanel));
        $panel.append($actions);
    }

    // The form for a new app, or a clone (``state.panel.cloneOf``). Typing
    // updates the reasons and the Stage button in place: re-rendering the
    // panel on every key would drop the caret.
    function renderNewAppPanel($panel) {
        var cloneOf = state.panel.cloneOf;
        var draft = state.panel.draft;
        var touched = state.panel.touched = state.panel.touched || newMap();
        var source = cloneOf ? state.apps[cloneOf] : null;
        $panel.append(el('h2', 'ea-panel-title', source ? 'Clone ' + source.label : 'New app')
            .attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-muted', source ?
            'Stages a new app and a copy of every object in ' + appText(cloneOf) + ' that can be copied. ' +
                'Nothing is created until you apply. Each copy can be discarded on its own first.' :
            'Stages a new app from the barebones template. Nothing is created until you apply.'));

        var fields = newMap();
        var addField = function (field, label, required) {
            var id = 'ea-newapp-' + field;
            var $input = el('input').attr({ type: 'text', id: id, 'data-fid': 'newapp-' + field,
                spellcheck: 'false', autocomplete: 'off', 'aria-describedby': id + '-error' }).val(draft[field]);
            if (required) { $input.attr('aria-required', 'true'); }
            var $error = el('div', 'ea-field-error').attr({ id: id + '-error', role: 'alert' });
            $input.on('input', function () {
                draft[field] = $input.val();
                touched[field] = true;
                update();
            });
            fields[field] = { $input: $input, $error: $error };
            $panel.append(el('div', 'ea-field').append(el('label', null, label).attr('for', id), $input, $error));
        };
        addField('name', 'App ID (the directory name, required)', true);
        addField('label', 'Label (shown in Splunk Web, required)', true);
        var $visible = el('label', 'ea-check');
        $visible.append(el('input').attr({ type: 'checkbox', 'data-fid': 'newapp-visible' }).prop('checked', !!draft.visible)
            .on('change', function () { draft.visible = this.checked; }));
        $visible.append(document.createTextNode(' Visible in the app list'));
        $panel.append($visible);
        addField('description', 'Description', false);
        addField('author', 'Author', false);
        addField('version', 'Version', false);

        var $actions = el('div', 'ea-panel-actions');
        var $stage = el('button', 'btn btn-primary', source ? 'Stage clone' : 'Stage new app')
            .attr({ type: 'button', 'data-fid': 'newapp-stage' })
            .on('click', function () {
                // A refusal (too many staged) sets its own message; either way
                // the panel closes so the message is in view.
                if ($.isEmptyObject(newAppProblems(draft)) && !withinCap(function () { stageNewApp(draft, cloneOf); })) {
                    // Over the request cap: the form stays open with its draft.
                    render();
                    focusFid('newapp-stage');
                    return;
                }
                closePanel();
            });
        $actions.append($stage);
        $actions.append(el('button', 'btn', 'Cancel').attr({ type: 'button', 'data-fid': 'newapp-cancel' })
            .on('click', closePanel));
        $panel.append($actions);

        function update() {
            var problems = newAppProblems(draft);
            $.each(keys(fields), function (i, field) {
                // A reason shows once the person has typed in the field, or
                // always for one that is filled in (a clone starts with values).
                var show = problems[field] && (touched[field] || $.trim(draft[field]));
                fields[field].$error.text(show ? problems[field] : '');
                fields[field].$input.attr('aria-invalid', show ? 'true' : 'false');
            });
            $stage.prop('disabled', !$.isEmptyObject(problems));
        }
        update();
    }

    function formatBytes(count) {
        if (count >= 1024 * 1024) { return (count / (1024 * 1024)).toFixed(1) + ' MB'; }
        return Math.max(1, Math.round(count / 1024)) + ' KB';
    }

    // The files an export left out, for the message: compiled Python is only
    // counted (an installed app has dozens), anything else is named. The server
    // counts compiled files itself (``compiled``) and cuts a very long list at
    // the response header's cap, saying how many it cut (``more``).
    function leftOutText(paths, compiled, more) {
        var named = [];
        compiled = compiled || 0;
        $.each(paths, function (i, path) {
            if (/(^|\/)__pycache__\//.test(path) || /\.py[co]$/.test(path)) { compiled += 1; } else { named.push(path); }
        });
        if (compiled) { named.push(plural(compiled, 'compiled Python file')); }
        // A list cut to nothing still says how many files it held.
        if (more) { named.push(named.length ? 'and ' + more + ' more' : plural(more, 'file')); }
        return named.join(', ');
    }

    // Hands the file to the browser as a download, as it was received: the
    // endpoint sends the archive itself with Content-Disposition: attachment.
    function saveFile(filename, blob) {
        var url = window.URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        window.setTimeout(function () { window.URL.revokeObjectURL(url); }, 10000);
    }

    // Asks the endpoint for an export. Resolves with {summary, blob}: the summary
    // the server put in the X-EasyAdmin-Export header, and the file. Rejects with
    // what errorText reads (status, responseJSON), or {unreadable: true} when the
    // file came but its summary did not. fetch is used rather than $.ajax, which
    // cannot hand back a Blob.
    function fetchExport(url, method, body) {
        var headers = { 'X-Requested-With': 'XMLHttpRequest' };
        if (method === 'POST') {
            headers['X-Splunk-Form-Key'] = splunkUtil.getFormKey();
            headers['Content-Type'] = 'application/json';
        }
        var init = { method: method, credentials: 'same-origin', cache: 'no-store', headers: headers };
        if (body !== undefined) { init.body = body; }
        return window.fetch(url, init).then(function (response) {
            if (!response.ok) {
                // The error bodies are JSON, as splunkd's own are.
                return response.json().then(function (json) { return json; }, function () { return undefined; })
                    .then(function (json) { throw { status: response.status, responseJSON: json }; });
            }
            var summary;
            try {
                summary = JSON.parse(response.headers.get('X-EasyAdmin-Export'));
            } catch (e) {
                summary = null;
            }
            return response.blob().then(function (blob) {
                if (!summary || typeof summary.filename !== 'string') { throw { unreadable: true }; }
                return { summary: summary, blob: blob };
            }, function () { throw { status: 0 }; });
        }, function () { throw { status: 0 }; });
    }

    function moreText(count) {
        return count ? ['and ' + count + ' more'] : [];
    }

    function downloadExport(panel) {
        panel.working = true;
        panel.status = null;
        renderPanel();
        var url = ENDPOINT + '?output_mode=json&export=' + encodeURIComponent(panel.app) +
            '&merge=' + (panel.merge ? '1' : '0') + '&contents=' + encodeURIComponent(panel.contents) +
            '&format=' + encodeURIComponent(panel.format);
        fetchExport(url, 'GET').then(function (result) {
            var body = result.summary;
            try {
                saveFile(body.filename, result.blob);
            } catch (e) {
                panel.status = { ok: false, text: 'The package arrived but the browser could not save it.' };
                return;
            }
            var text = 'Downloaded ' + body.filename + ' (' + plural(body.files, 'file') + ', ' +
                formatBytes(body.bytes) + ').';
            if (body.contents === 'config') {
                text += ' Configuration only: the default, local, metadata and lookups folders.';
            }
            var left = leftOutText(body.excluded || [], body.excluded_compiled, body.excluded_more);
            if (left) { text += ' Left out: ' + left + '.'; }
            panel.status = { ok: true, text: text };
        }, function (failure) {
            panel.status = { ok: false, text: failure && failure.unreadable ?
                'The package arrived but the browser could not save it.' : errorText(failure) };
        }).then(finish, finish);

        function finish() {
            panel.working = false;
            if (state.panel === panel) {
                renderPanel();
                focusFid('export-download');
            }
        }
    }

    // One group of radio buttons of the export form: [value, fid suffix, label] options.
    function exportChoice(panel, legend, name, key, options) {
        var $set = el('fieldset', 'ea-export-choice');
        $set.append(el('legend', null, legend));
        $.each(options, function (i, option) {
            var $label = el('label', 'ea-check');
            $label.append(el('input').attr({ type: 'radio', name: name, 'data-fid': 'export-' + option[1] })
                .prop({ checked: panel[key] === option[0], disabled: !!panel.working })
                .on('change', function () { panel[key] = option[0]; }));
            $label.append(document.createTextNode(' ' + option[2]));
            $set.append($label);
        });
        return $set;
    }

    // The export form: local settings, contents and format, then Download.
    function renderExportPanel($panel) {
        var panel = state.panel;
        var app = state.apps[panel.app];
        $panel.append(el('h2', 'ea-panel-title', 'Export ' + (app ? app.label : panel.app))
            .attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-muted', 'Downloads the app\'s files as one package (.spl or .tgz), to install as an app ' +
            'elsewhere. To move knowledge objects into an existing app, stage a copy instead.'));
        var $set = el('fieldset', 'ea-export-choice');
        $set.append(el('legend', null, 'Local settings'));
        $.each([[true, 'merge', 'Merge into default (how Splunk packages an app)'],
            [false, 'keep', 'Keep local as its own folder (the app folder as it is on disk)']], function (i, option) {
            var $label = el('label', 'ea-check');
            $label.append(el('input').attr({ type: 'radio', name: 'ea-export-merge', 'data-fid': 'export-' + option[1] })
                .prop({ checked: panel.merge === option[0], disabled: !!panel.working })
                .on('change', function () { panel.merge = option[0]; }));
            $label.append(document.createTextNode(' ' + option[2]));
            $set.append($label);
        });
        $panel.append($set);
        $panel.append(exportChoice(panel, 'Contents', 'ea-export-contents', 'contents', [
            ['all', 'all', 'Everything (the app folder)'],
            ['config', 'config', 'Configuration only (default, local, metadata and lookups; no scripts or other files)']]));
        $panel.append(exportChoice(panel, 'Format', 'ea-export-format', 'format', [
            ['spl', 'spl', '.spl'], ['tgz', 'tgz', '.tgz (the same package, named .tgz)']]));
        $panel.append(el('p', 'ea-muted', 'Stored passwords (passwords.conf), compiled Python and symbolic links ' +
            'are left out. Private objects belong to a user, not the app, so they are never included.'));
        if (panel.status) {
            $panel.append(el('div', 'ea-message ' + (panel.status.ok ? 'ea-success' : 'ea-error'), panel.status.text)
                .attr({ role: panel.status.ok ? 'status' : 'alert', 'data-fid': 'export-status' }));
        }
        var $actions = el('div', 'ea-panel-actions');
        $actions.append(el('button', 'btn btn-primary', panel.working ? 'Preparing...' : 'Download')
            .prop('disabled', !!panel.working).attr({ type: 'button', 'data-fid': 'export-download' })
            .on('click', function () { downloadExport(panel); }));
        $actions.append(el('button', 'btn', 'Cancel').attr({ type: 'button', 'data-fid': 'export-cancel' })
            .on('click', closePanel));
        $panel.append($actions);
    }

    // The selected objects as the export asks for them: only what the page still lists.
    function exportRefs() {
        var refs = [];
        $.each(keys(state.selected), function (i, objKey) {
            var obj = state.byKey[objKey];
            if (obj) { refs.push({ type: obj.type, ns: obj.ns, app: obj.app, name: obj.name }); }
        });
        return refs;
    }

    function objectText(item) {
        return (state.typeLabels[item.type] || item.type) + ' ' + quoted(item.name) + ' (' + item.app + ')';
    }

    // The sentence for an export body over the cap. Not common.sizeRefusal, whose tail tells the
    // person to send "the changes" in smaller batches: an export sends no changes.
    function exportRefusal(bytes, limit) {
        return 'Nothing was exported. This export is ' + sizeText(bytes, limit) + ', and one export can send at most ' +
            sizeText(limit, limit) + '. Export fewer objects at a time.';
    }

    // The sentence for a selection of more objects than one export holds, or null when it fits. The
    // server's own wording in the present tense, plus the next step.
    function exportCountRefusal(count) {
        if (count <= MAX_EXPORT_OBJECTS) { return null; }
        return 'One export can hold at most ' + MAX_EXPORT_OBJECTS + ' objects: ' + count + ' are selected. ' +
            'Export fewer objects at a time.';
    }

    function downloadObjectsExport(panel) {
        var refs = exportRefs();
        // Counted first, as the object limit is the one a large selection hits (2,000 references are
        // about 300 KB). Download is disabled above it, so this is the backstop: the panel shows the
        // same message and nothing is sent.
        if (exportCountRefusal(refs.length)) {
            panel.warning = panel.errors = panel.status = null;
            renderPanel();
            // Download is disabled, so it cannot take focus; the title can.
            var title = document.getElementById('ea-panel-title');
            if (title) { title.focus(); }
            return;
        }
        // Built once and measured before it is sent: the server refuses a body over the cap with
        // 413, but only after the whole of it has been uploaded.
        var body = JSON.stringify({ export_objects: refs, mode: panel.layers, files: panel.files,
            permissions: panel.permissions });
        var limit = requestLimit();
        var bytes = common.requestBytes(body);
        panel.warning = panel.errors = null;
        if (bytes > limit) {
            // The panel stays open with the person's choices and selection, as Apply keeps its
            // staged work when it refuses; nothing is sent and nothing is marked as working.
            // It keeps the selection it measured: once the selection changes, it no longer holds.
            panel.status = { ok: false, text: exportRefusal(bytes, limit), refs: JSON.stringify(exportRefs()) };
            renderPanel();
            focusFid('objexport-download');
            return;
        }
        panel.working = true;
        panel.status = null;
        renderPanel();
        fetchExport(ENDPOINT + '?output_mode=json', 'POST', body).then(function (result) {
            var body = result.summary;
            try {
                saveFile(body.filename, result.blob);
            } catch (e) {
                panel.status = { ok: false, text: 'The files arrived but the browser could not save them.' };
                return;
            }
            panel.status = { ok: true, text: 'Downloaded ' + body.filename + ' (' + plural(body.objects, 'object') +
                ', ' + plural(body.files, 'file') + ', ' + formatBytes(body.bytes) + ').' };
            // A very long list reaches the page cut (the summary is a response header): say how many are not shown.
            // A list can even be cut to nothing (one entry longer than the cap): the count still warns.
            var fromDefault = body.from_default || [];
            var fromDefaultCount = fromDefault.length + (body.from_default_more || 0);
            if (fromDefaultCount) {
                panel.warning = 'No local settings were found for ' + plural(fromDefaultCount, 'object') +
                    ', so their default settings were exported' + (fromDefault.length ? ': ' +
                    $.map(fromDefault, objectText).concat(moreText(body.from_default_more)).join(', ') : '') + '.';
            }
            var notExported = body.not_exported || [];
            if (notExported.length) {
                panel.errors = $.map(notExported, function (item) {
                    return objectText(item) + ' was not exported: ' + item.reason;
                });
                if (body.not_exported_more) { panel.errors.push(moreText(body.not_exported_more)[0]); }
            } else if (body.not_exported_more) {
                panel.errors = [plural(body.not_exported_more, 'object') +
                    (body.not_exported_more === 1 ? ' was' : ' were') + ' not exported; the list is too long to show here.'];
            }
        }, function (failure) {
            panel.status = { ok: false, text: failure && failure.unreadable ?
                'The files arrived but the browser could not save them.' : errorText(failure) };
        }).then(finish, finish);

        function finish() {
            panel.working = false;
            if (state.panel === panel) {
                renderPanel();
                focusFid('objexport-download');
            } else if (panel.warning || panel.errors) {
                // The panel was closed while it prepared: the download still happened, so say what it left out.
                state.message = { kind: 'info', lines: [panel.warning].concat(panel.errors || []).filter(Boolean) };
                render();
            }
        }
    }

    // One group of radio buttons: [value, fid suffix, label] options, kept in panel[key].
    function objectsExportChoice(panel, legend, name, key, options) {
        var $set = el('fieldset', 'ea-export-choice');
        $set.append(el('legend', null, legend));
        $.each(options, function (i, option) {
            var $label = el('label', 'ea-check');
            $label.append(el('input').attr({ type: 'radio', name: name, 'data-fid': 'objexport-' + option[1] })
                .prop({ checked: panel[key] === option[0], disabled: !!panel.working })
                .on('change', function () { panel[key] = option[0]; }));
            $label.append(document.createTextNode(' ' + option[2]));
            $set.append($label);
        });
        return $set;
    }

    // Export the ticked objects as .conf files in a .zip laid out like an app folder.
    function renderObjectsExportPanel($panel) {
        var panel = state.panel;
        var refs = exportRefs();
        var count = refs.length;
        // A size refusal is about the selection it measured. Ticking or clearing objects beside the
        // open panel changes that, so the refusal goes rather than state a size that is now wrong.
        if (panel.status && panel.status.refs !== undefined && panel.status.refs !== JSON.stringify(refs)) {
            panel.status = null;
        }
        $panel.append(el('h2', 'ea-panel-title', 'Export ' + plural(count, 'selected object'))
            .attr({ tabindex: '-1', id: 'ea-panel-title' }));
        $panel.append(el('p', 'ea-muted', 'Downloads one .zip with a folder per app, laid out as Splunk lays out an app ' +
            '(for example search/local/savedsearches.conf), to unpack into an app.'));
        $panel.append(objectsExportChoice(panel, 'Settings', 'ea-objexport-layers', 'layers', [
            ['local', 'local', 'Local only (what was changed on this instance; an object with no local settings ' +
                'is exported from default, with a warning)'],
            ['merged', 'merged', 'Merged with default (the object\'s own default settings with local on top, ' +
                'written under default)']]));
        $panel.append(objectsExportChoice(panel, 'Files', 'ea-objexport-files', 'files', [
            ['bundle', 'bundle', 'One .conf file per file (objects from the same file together)'],
            ['each', 'each', 'One .conf file per object']]));
        var $perms = el('label', 'ea-check');
        $perms.append(el('input').attr({ type: 'checkbox', 'data-fid': 'objexport-perms' })
            .prop({ checked: !!panel.permissions, disabled: !!panel.working })
            .on('change', function () { panel.permissions = this.checked; }));
        $perms.append(document.createTextNode(' Include permissions (metadata)'));
        $panel.append($perms);
        $panel.append(el('p', 'ea-muted', 'Dashboards, navigation menus and prebuilt panels come as their XML files, ' +
            'data models with their JSON definition and lookup table files as they are. A field extraction, alias, ' +
            'calculated field or automatic lookup is its one line of the props.conf stanza. Changes that are staged ' +
            'and not applied yet are not included. Values are exported as stored, passwords and keys included.'));
        if (panel.status) {
            $panel.append(el('div', 'ea-message ' + (panel.status.ok ? 'ea-success' : 'ea-error'), panel.status.text)
                .attr({ role: panel.status.ok ? 'status' : 'alert', 'data-fid': 'objexport-status' }));
        }
        if (panel.warning) {
            $panel.append(el('div', 'ea-message ea-warning', panel.warning)
                .attr({ role: 'status', 'data-fid': 'objexport-warning' }));
        }
        if (panel.errors) {
            var $errors = el('div', 'ea-message ea-error').attr({ role: 'alert', 'data-fid': 'objexport-errors' });
            $.each(panel.errors, function (i, line) { $errors.append(el('div', null, line)); });
            $panel.append($errors);
        }
        var over = exportCountRefusal(count);
        if (over) {
            $panel.append(el('div', 'ea-message ea-error', over)
                .attr({ role: 'alert', id: 'ea-objexport-limit', 'data-fid': 'objexport-limit' }));
        }
        var $actions = el('div', 'ea-panel-actions');
        var $download = el('button', 'btn btn-primary', panel.working ? 'Preparing...' : 'Download')
            .prop('disabled', !!panel.working || !count || !!over)
            .attr({ type: 'button', 'data-fid': 'objexport-download' })
            .on('click', function () { downloadObjectsExport(panel); });
        if (over) { $download.attr('aria-describedby', 'ea-objexport-limit'); }
        $actions.append($download);
        $actions.append(el('button', 'btn', 'Cancel').prop('disabled', !!panel.working)
            .attr({ type: 'button', 'data-fid': 'objexport-cancel' }).on('click', closePanel));
        $panel.append($actions);
    }

    function renderPanel() {
        var snap = snapshot();
        buildPanel();
        restore(snap);
    }

    function buildPanel() {
        $root.find('.ea-panel').remove();
        // The panel is fixed over the page and belongs to the Apps tab: on the Configuration
        // precedence tab it is not drawn, but state.panel is kept (with what was typed in it), so
        // Apps draws it again as it was left. Every redraw comes through here, including an
        // answer that lands after the tab switch.
        var shown = !!(state.panel && state.data && state.tab === 'apps');
        // The stylesheet reserves room beside the toolbar while a panel is open.
        $root.toggleClass('ea-panel-open', shown);
        if (!shown) { return; }
        var $panel = el('aside', 'ea-panel').attr({ role: 'dialog', 'aria-labelledby': 'ea-panel-title' });
        $panel.append(el('button', 'btn btn-link ea-panel-close', 'Close').attr({ type: 'button', 'data-fid': 'panel-close' })
            .on('click', closePanel));
        if (state.capRefusal) {
            $panel.append(el('div', 'ea-message ea-error ea-panel-refusal', state.capRefusal).attr('role', 'alert'));
        }
        if (state.panel.mode === 'object') {
            renderObjectPanel($panel, state.byKey[state.panel.key]);
        } else if (state.panel.mode === 'newapp') {
            renderNewAppPanel($panel);
        } else if (state.panel.mode === 'export') {
            renderExportPanel($panel);
        } else if (state.panel.mode === 'objexport') {
            renderObjectsExportPanel($panel);
        } else if (state.panel.mode === 'appperms') {
            renderAppPermsPanel($panel);
        } else {
            renderBulkPanel($panel);
        }
        $root.append($panel);
    }

    // A New app or Clone panel. ``initial`` is the draft it opened with (the
    // clone's pre-filled values are not typing); it is kept rather than
    // recomputed later, because freeAppName() changes once apps are staged.
    function newAppPanel(cloneOf) {
        return { mode: 'newapp', cloneOf: cloneOf, draft: newAppDraft(cloneOf), initial: newAppDraft(cloneOf) };
    }

    // What the open panel holds that is not staged yet, which closing it would
    // lose, or null when it holds nothing. ``what`` names it, so the question
    // asked before throwing it away says what is at stake; ``many`` picks
    // "they are" over "it is". The object panel's other controls stage as they
    // change.
    function panelDraft() {
        var panel = state.panel;
        if (!panel) { return null; }
        if (panel.mode === 'object') {
            var edit = state.settingEdit;
            var add = state.settingAdd[panel.key];
            var parts = [];
            if (edit && edit.key === panel.key && edit.value !== edit.original) {
                parts.push('your edit to the setting ' + quoted(edit.name));
            }
            if (add && (add.name || add.value)) {
                var addName = $.trim(add.name || '');
                parts.push(addName ? 'the new setting ' + quoted(addName) : 'the new setting you started');
            }
            if (!parts.length) { return null; }
            // The object can be gone after a reload, which closes the panel
            // anyway; say what is lost without it then.
            var obj = state.byKey[panel.key];
            var of = obj ? ' of ' + (state.typeLabels[obj.type] || obj.type).toLowerCase() + ' ' + quoted(obj.name) : '';
            return { what: parts.join(' and ') + of, many: parts.length > 1 };
        }
        if (panel.mode === 'appperms') { return null; }   // every change is staged as it is made
        if (panel.mode === 'bulk') {
            if (!(panel.draft && (panel.draft.sharing || panel.draft.owner || panel.draft.perms))) { return null; }
            var count = 0;
            $.each(keys(state.selected), function (i, k) { if (state.byKey[k]) { count += 1; } });
            return { what: 'the permissions you chose for ' + plural(count, 'selected object'), many: true };
        }
        var changed = false;
        $.each(['name', 'label', 'visible', 'description', 'author', 'version'], function (i, field) {
            if (panel.draft && panel.initial && panel.draft[field] !== panel.initial[field]) { changed = true; }
        });
        if (!changed) { return null; }
        return { what: panel.cloneOf ? 'what you typed in the form to clone ' + appText(panel.cloneOf)
            : 'what you typed in the New app form', many: false };
    }

    // Called first by the toolbar's buttons, which the panel no longer covers.
    // Closes the open panel, asking first when that would lose typing; false
    // means the person declined and the button must do nothing. ``asked`` is
    // true when the caller's own question already covered the typing.
    function leavePanel(asked) {
        if (!state.panel) { return true; }
        var draft = asked ? null : panelDraft();
        if (draft && !window.confirm('Discard ' + draft.what + ' and continue? ' +
            (draft.many ? 'They are' : 'It is') + ' not staged yet.')) {
            return false;
        }
        // The drafts go too, or a reopened panel would still show the editor.
        if (state.panel.mode === 'object') {
            if (state.settingEdit && state.settingEdit.key === state.panel.key) { state.settingEdit = null; }
            delete state.settingAdd[state.panel.key];
        }
        state.capRefusal = null;
        state.panel = null;
        state.returnFocus = null;
        render();
        return true;
    }

    function openPanel(panel) {
        state.capRefusal = null;
        state.panel = panel;
        state.returnFocus = document.activeElement;
        renderPanel();
        $root.find('#ea-panel-title').focus();
    }

    function closePanel() {
        var returnTo = state.returnFocus;
        state.capRefusal = null;
        state.panel = null;
        render();
        if (returnTo && returnTo.getAttribute) {
            var fid = returnTo.getAttribute('data-fid');
            var found = $root.find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0];
            if (found) { found.focus(); }
        }
    }

    // ------------------------------------------------- configuration tab

    // Each request takes a number; only the latest one may change the tab, so a slow
    // answer to an earlier request never overwrites a newer result.
    var confSeq = 0;

    function confRequest(params, done) {
        var conf = state.conf;
        var seq = ++confSeq;
        conf.loading = true;
        conf.error = null;
        render();
        $.ajax({ url: CONF_ENDPOINT, type: 'GET', dataType: 'json', cache: false,
            data: $.extend({ output_mode: 'json' }, params) })
            .done(function (body) { if (seq === confSeq) { done(body); } })
            .fail(function (xhr) { if (seq === confSeq) { conf.error = errorText(xhr); } })
            .always(function () {
                if (seq !== confSeq) { return; }
                conf.loading = false;
                render();
            });
    }

    function loadConf() {
        var conf = state.conf;
        if (!conf.list) {
            confRequest({}, function (body) {
                conf.list = body.confs;
                if ($.inArray(conf.name, conf.list) === -1) {
                    if (conf.focus) {
                        // Said plainly: showing another file would answer a question nobody asked.
                        conf.missing = conf.focus;
                        conf.name = '';
                        conf.data = null;
                        return;
                    }
                    if (conf.list.length) { conf.name = conf.list[0]; }
                }
                loadConf();
            });
            return;
        }
        if (!conf.name) { return; }   // waiting for a file to be chosen
        var params = { conf: conf.name };
        if (conf.all) { params.all = '1'; }
        confRequest(params, function (body) {
            conf.data = body;
            if (conf.focus && conf.focus.conf === conf.name) {
                var found = $.grep(body.stanzas, function (stanza) { return stanza.name === conf.focus.stanza; })[0];
                if (found) {
                    conf.open[found.name] = true;
                    conf.single[found.name] = true;   // a new object's stanza is all settings set once
                    conf.focusPending = true;
                }
            }
        });
    }

    function missingText(missing) {
        return missing.conf + '.conf was not found in any app or in etc/system, so the stanza [' +
            missing.stanza + '] cannot be shown. Choose a file above, or Reload to look again.';
    }

    // The link's own stanza is not in its file (removed outside the page since the panel
    // loaded): said on the page and to a screen reader, not left to the generic empty text.
    function absentText(conf) {
        if (!conf.data || !conf.focus || conf.focus.conf !== conf.data.conf) { return ''; }
        var found = $.grep(conf.data.stanzas, function (stanza) { return stanza.name === conf.focus.stanza; });
        return found.length ? '' : 'No app or etc/system sets a [' + conf.focus.stanza + '] stanza in ' +
            conf.data.conf + '.conf.';
    }

    // Selects a tab: the one place that sets the tab, its address and the type menu.
    function switchTab(id) {
        state.tab = id;
        state.typesOpen = false;
        try {
            window.history.replaceState(null, '', id === 'conf' ? '#precedence' : '#');
        } catch (ignore) { /* history may be unavailable in a sandboxed frame */ }
    }

    // The details panel's link: the precedence tab on the object's file, filtered to its stanza.
    function showInPrecedence(obj, details) {
        if (!leavePanel()) { return; }   // the fixed panel would cover the tab; asks if typing is lost
        var conf = state.conf;
        conf.focus = { conf: details.explicit_conf, stanza: obj.name };
        conf.focusPending = false;
        conf.missing = null;
        conf.name = details.explicit_conf;
        conf.filter = obj.name;
        conf.app = '';        // an app filter could hide the very stanza asked for
        conf.all = true;      // a stanza without a conflict is listed too
        conf.open = Object.create(null);
        conf.single = Object.create(null);
        conf.data = null;
        conf.list = null;     // the cached list may predate a file made since
        switchTab('conf');
        loadConf();
        render();
        focusFid('tab:conf');
    }

    function renderTabs() {
        var $tabs = el('div', 'ea-tabs').attr({ role: 'tablist', 'aria-label': 'App management views' });
        var pending = size(state.pending) + size(state.clones) + size(state.newApps);
        $.each([['apps', 'Apps'], ['conf', 'Configuration precedence']], function (i, tab) {
            var active = state.tab === tab[0];
            var $tab = el('button', 'ea-tab', tab[1]).attr({
                type: 'button', role: 'tab', 'aria-selected': active ? 'true' : 'false',
                id: 'ea-tab-' + tab[0], 'aria-controls': 'ea-tabpanel',
                // Roving tabindex: Tab reaches the active tab; arrows move between them.
                tabindex: active ? '0' : '-1', 'data-fid': 'tab:' + tab[0]
            }).toggleClass('ea-tab-active', active).on('click', function () {
                switchTab(tab[0]);
                if (tab[0] === 'conf' && !state.conf.data && !state.conf.loading) { loadConf(); }
                render();
            });
            if (tab[0] === 'apps' && pending) {
                $tab.append(el('span', 'ea-tab-count', String(pending)).attr('title', plural(pending, 'staged change')));
            }
            $tabs.append($tab);
        });
        return $tabs;
    }

    function layerText(source) {
        return (source.app === 'system' ? 'etc/system' : source.app) + ' / ' + source.layer;
    }

    function renderConfToolbar() {
        var conf = state.conf;
        var $bar = el('div', 'ea-toolbar');
        var $file = el('select', 'ea-conf-file').attr({ 'aria-label': 'Configuration file', 'data-fid': 'conf-file' })
            .prop('disabled', conf.loading || !conf.list);
        // While the object's file is missing nothing is chosen, so any real choice is a change.
        if (!conf.name) { $file.append(el('option', null, 'Choose a file').attr('value', '')); }
        $.each(conf.list || [conf.name], function (i, name) {
            $file.append(el('option', null, name + '.conf').attr('value', name));
        });
        $file.val(conf.name).on('change', function () {
            conf.name = $(this).val();
            conf.focus = null;
            conf.missing = null;
            conf.data = null;
            conf.app = '';     // the app may have no copy of the new file
            conf.open = Object.create(null);
            conf.single = Object.create(null);
            loadConf();
        });
        $bar.append($file);
        $bar.append(el('input', 'ea-filter ea-conf-filter').attr({
            type: 'text', placeholder: 'Filter stanzas', 'aria-label': 'Filter stanzas by name', 'data-fid': 'conf-filter'
        }).val(conf.filter).on('input', function () {
            conf.filter = $(this).val();
            conf.focus = null;
            render();
        }));
        var $app = el('select', 'ea-conf-app').attr({ 'aria-label': 'Only stanzas set by app', 'data-fid': 'conf-app' });
        $app.append(el('option', null, 'Any app').attr('value', ''));
        var apps = [];
        $.each(conf.data ? conf.data.order : [], function (i, layer) {
            if ($.inArray(layer.app, apps) === -1) { apps.push(layer.app); }
        });
        $.each(apps.sort(), function (i, name) {
            $app.append(el('option', null, name === 'system' ? 'etc/system' : appText(name)).attr('value', name));
        });
        $app.val(conf.app);
        // The menu is capped in width, so a long name is cut short: the title gives all of it.
        if ($app.val()) { $app.attr('title', $app.val() === 'system' ? 'etc/system' : appText($app.val())); }
        $app.on('change', function () {
            conf.app = $(this).val();
            conf.focus = null;
            render();
        });
        $bar.append($app);
        var $all = el('label', 'ea-check');
        $all.append(el('input').attr({ type: 'checkbox', 'data-fid': 'conf-all' }).prop('checked', conf.all)
            .on('change', function () {
                conf.all = this.checked;
                conf.focus = null;
                loadConf();
            }));
        $all.append(document.createTextNode(' Include stanzas without conflicts'));
        $bar.append($all);
        $bar.append(el('span', 'ea-actions').append(el('button', 'btn', 'Reload').attr({ type: 'button', 'data-fid': 'conf-reload' })
            .prop('disabled', conf.loading).on('click', function () {
                conf.list = null;
                // The missing-file message says "Reload to look again": look for that same file
                // and stanza, not whichever file happens to be first in the list.
                if (conf.missing) { conf.name = conf.missing.conf; }
                conf.focus = conf.missing;
                conf.missing = null;
                loadConf();
            })));
        return $bar;
    }

    function renderSetting(setting, searchTime) {
        var $tr = el('tr');
        var $name = el('th', 'ea-prec-name').attr('scope', 'row').append(el('code', null, setting.name));
        if (setting.conflict) {
            $name.append(el('span', 'ea-badge ea-badge-changed', 'values differ'));
        } else if (setting.overridden) {
            $name.append(el('span', 'ea-badge', 'same value'));
        }
        if (setting.secret) {
            $name.append(el('span', 'ea-badge', 'secret, hidden').attr('title', 'The value is a password or key, so it is not shown.'));
        }
        $tr.append($name);
        var $list = el('ol', 'ea-prec-sources');
        $.each(setting.sources, function (i, source) {
            // For a search-time file the app a search runs in decides which
            // value applies, so no value is styled as in effect or struck
            // through: the numbered order alone shows the global ranking.
            var winner = source.effective && !searchTime;
            var $li = el('li').toggleClass('ea-prec-effective', winner)
                .toggleClass('ea-prec-overridden', !source.effective && !searchTime);
            $li.append(el('span', 'ea-badge' + (winner ? ' ea-share ea-share-global' : ''),
                searchTime ? (source.effective ? 'first in global order' : 'later in global order') :
                    (source.effective ? 'in effect' : 'overridden')));
            $li.append(el('span', 'ea-prec-layer', layerText(source)));
            $li.append(el('code', 'ea-prec-value', source.value === '' ? '(empty)' : source.value));
            $list.append($li);
        });
        return $tr.append(el('td').append($list));
    }

    function renderStanza(stanza) {
        var conf = state.conf;
        var $details = el('details', 'ea-stanza').prop('open', !!conf.open[stanza.name]);
        // "toggle" does not bubble, so each details element gets its own handler.
        $details.on('toggle', function () {
            if (this.open) { conf.open[stanza.name] = true; } else { delete conf.open[stanza.name]; }
        });
        var $summary = el('summary', 'ea-stanza-head').attr('data-fid', 'stanza:' + stanza.name);
        $summary.append(el('code', 'ea-stanza-name', '[' + stanza.name + ']'));
        if (stanza.conflicts) {
            $summary.append(el('span', 'ea-badge ea-badge-changed', plural(stanza.conflicts, 'conflicting setting')));
        }
        $summary.append(el('span', 'ea-muted ea-stanza-apps', 'Set in: ' + $.map(stanza.apps, function (app) {
            return app === 'system' ? 'etc/system' : app;
        }).join(', ')));
        $details.append($summary);

        var several = $.grep(stanza.settings, function (s) { return s.overridden; });
        var once = stanza.settings.length - several.length;
        var shown = conf.single[stanza.name] ? stanza.settings : several;
        if (shown.length) {
            var $table = el('table', 'ea-prec');
            $table.append(el('thead').append(el('tr').append(el('th', null, 'Setting'),
                el('th', null, 'Where it is set, highest priority first'))));
            var $tbody = el('tbody');
            $.each(shown, function (i, setting) { $tbody.append(renderSetting(setting, conf.data.search_time)); });
            $details.append($table.append($tbody));
        }
        if (once) {
            $details.append(el('button', 'btn btn-link ea-prec-more', conf.single[stanza.name] ?
                'Hide the ' + plural(once, 'setting') + ' set in one place only' :
                'Show ' + plural(once, 'more setting') + ' set in one place only').attr({
                type: 'button', 'data-fid': 'single:' + stanza.name
            }).on('click', function () {
                if (conf.single[stanza.name]) { delete conf.single[stanza.name]; } else { conf.single[stanza.name] = true; }
                conf.open[stanza.name] = true;
                render();
            }));
        }
        return $details;
    }

    function renderConfView() {
        var conf = state.conf;
        var $wrap = el('div', 'ea-conf');
        $wrap.append(renderConfToolbar());
        if (conf.loading) {
            $wrap.append(el('div', 'ea-message ea-info ea-busy', 'Reading ' + conf.name + '.conf from every app...'));
        }
        if (conf.error) {
            $wrap.append(el('div', 'ea-message ea-error', 'Could not read the configuration. ' + conf.error));
            if (!conf.loading) {
                $wrap.append(el('button', 'btn', 'Try again').attr({ type: 'button', 'data-fid': 'conf-retry' })
                    .on('click', loadConf));
            }
        }
        if (conf.missing && !conf.data && !conf.loading) {
            $wrap.append(el('div', 'ea-message ea-info ea-prec-missing', missingText(conf.missing)));
            return $wrap;
        }
        // The explanation is folded away so the stanzas start near the top.
        var $how = el('details', 'ea-prec-how').prop('open', !!conf.howOpen).on('toggle', function () {
            conf.howOpen = this.open;
        });
        $how.append(el('summary', null, 'How the order works').attr('data-fid', 'conf-how'));
        $how.append(el('p', 'ea-muted ea-prec-note', 'Like btool, this reads every app\'s ' +
            'default and local folders and etc/system, and lists each setting that is set in more than one place, ' +
            'highest priority first. The order is Splunk\'s global one: etc/system/local, then each app\'s local ' +
            'folder in ASCII order of its directory name (uppercase before lowercase), then each app\'s default ' +
            'folder in the same order, then etc/system/default. Passwords and keys are never shown.'));
        $wrap.append($how);
        if (!conf.data) { return $wrap; }

        if (conf.data.search_time) {
            var indexTime = conf.data.conf === 'props' || conf.data.conf === 'transforms';
            $wrap.append(el('div', 'ea-message ea-info ea-prec-searchtime', conf.data.conf + '.conf is read at ' +
                'search time, per app: the app a search runs in, and each object\'s sharing, decide which value ' +
                'applies there. The lists below are in the global order' + (indexTime ?
                    ', which is also the one used for index-time settings in this file.' :
                    ', which applies only outside any app.')));
        }
        var order = el('p', 'ea-prec-order').append(el('span', 'ea-muted', conf.data.search_time ?
            'Global order, highest first: ' : conf.data.conf + '.conf is read from, highest first: '));
        $.each(conf.data.order, function (i, layer) {
            order.append(el('span', 'ea-badge', layerText(layer)), document.createTextNode(' '));
        });
        $wrap.append(order);

        var needle = conf.filter.toLowerCase();
        var stanzas = $.grep(conf.data.stanzas, function (stanza) {
            return (!needle || stanza.name.toLowerCase().indexOf(needle) !== -1) &&
                (!conf.app || $.inArray(conf.app, stanza.apps) !== -1);
        });
        var arrived = conf.focus && conf.focus.conf === conf.data.conf ? conf.focus.stanza : null;
        if (arrived !== null) {
            var at = -1;
            $.each(stanzas, function (i, stanza) { if (stanza.name === arrived) { at = i; } });
            if (at > 0) { stanzas.unshift(stanzas.splice(at, 1)[0]); }   // before the cap can drop it
        }
        var absent = absentText(conf);
        if (absent) { $wrap.append(el('div', 'ea-message ea-info ea-prec-absent', absent)); }
        var summary = plural(conf.data.conflicting_stanzas, 'stanza') + ' in ' + conf.data.conf + '.conf ' +
            (conf.data.conflicting_stanzas === 1 ? 'has' : 'have') + ' settings with different values in different places.';
        if (stanzas.length !== conf.data.stanzas.length) {
            summary += ' ' + plural(stanzas.length, 'stanza') + (stanzas.length === 1 ? ' matches' : ' match') +
                ' the filters.';
        }
        $wrap.append(el('p', 'ea-summary', summary));
        if (!stanzas.length) {
            var filters = [];
            if (conf.filter) { filters.push(quoted(conf.filter)); }
            if (conf.app) { filters.push('set by ' + (conf.app === 'system' ? 'etc/system' : conf.app)); }
            $wrap.append(el('p', 'ea-empty', conf.data.stanzas.length ? 'No stanzas match ' + filters.join(' ') + '.' :
                (conf.all ? 'No settings were found in ' + conf.data.conf + '.conf.' :
                    'No conflicts: no setting in ' + conf.data.conf + '.conf has different values in different places.')));
            return $wrap;
        }
        var $list = el('div', 'ea-stanzas');
        $.each(stanzas.slice(0, MAX_STANZAS), function (i, stanza) { $list.append(renderStanza(stanza)); });
        $wrap.append($list);
        if (stanzas.length > MAX_STANZAS) {
            $wrap.append(el('p', 'ea-message ea-info', 'Showing the first ' + MAX_STANZAS + ' of ' + stanzas.length +
                ' stanzas. Filter by name or app to see the rest.'));
        }
        return $wrap;
    }

    // Once, after the link's stanza is drawn: later renders must not take focus back.
    function focusArrivedStanza() {
        var conf = state.conf;
        if (!conf.focusPending || conf.loading || !conf.focus) { return; }
        conf.focusPending = false;
        focusFid('stanza:' + conf.focus.stanza);
        var active = document.activeElement;
        if (active && active.scrollIntoView) { active.scrollIntoView({ block: 'nearest' }); }
    }

    function render() {
        // "Show selected only" lists nothing once nothing is selected (Clear selection, an Apply or Reload that
        // took the objects away): turn it off here, so every path that redraws the page does, and the filters
        // are enabled again. The paths that only tick (selectionChanged) do it there.
        if (state.selectedOnly && !size(state.selected)) { state.selectedOnly = false; selectedOnlyEnded = true; }
        common.applyTheme($root);
        if (!$body[0].parentNode) {
            // First render: replace the view's "Loading..." text with the
            // persistent live regions and the body that renders rebuild.
            $root.empty().append($liveStatus, $liveAlert, $body, $hiddenDrop);
        }
        hideHiddenDrop();   // a render means no drag the page knows of is under way
        flushFilters();
        var snap = snapshot();
        $body.empty();
        var statusBefore = lastStatus;
        announce();
        if (!state.data) {
            $body.append(renderMessages());
            return;
        }
        $body.append(renderTabs());
        var $panel = el('div', 'ea-tabpanel').attr({ id: 'ea-tabpanel', role: 'tabpanel',
            'aria-labelledby': 'ea-tab-' + state.tab });
        $body.append($panel);
        if (state.tab === 'conf') {
            selectedOnlyEnded = false;   // no list on this tab to speak of; App management is drawn afresh later
            $panel.append(renderConfView());
            buildPanel();
            restore(snap);
            focusArrivedStanza();
            return;
        }
        $panel.append(renderToolbar());
        if (state.restartNotice) { $panel.append(renderRestartNotice()); }
        $panel.append(renderMessages());
        // Drawn before the bar, which counts the selected objects the table left out.
        var $grid = renderGrid();
        $panel.append(renderSelectionBar());
        $panel.append(renderLegend());
        $panel.append($grid);
        buildPanel();
        restore(snap);
        if (selectedOnlyEnded && !state.busy) {
            // The switch went off above (Clear selection, an Apply or Reload that left nothing selected) and the
            // filtered list is back: say so, after what this render's message said (an old one is not re-read).
            // Once the reload is done: while busy the page says what it is loading.
            selectedOnlyEnded = false;
            announceCount((lastStatus !== statusBefore && lastStatus ? lastStatus + ' ' : '') + 'Nothing selected. ' +
                gridCount);
        }
    }

    // A filter changed: swap in a new grid and leave the rest of the page alone.
    // The toolbar field is never replaced, so the caret stays where the person
    // is typing and no focus has to be restored (which forced a layout of the
    // whole page, about 40% of a large model's render). Nothing inside the grid
    // has a handler bound directly (they are all delegated from $root), so the
    // old grid needs no jQuery clean-up and can be replaced natively.
    function renderFilterResults() {
        var old = $root.find('.ea-grid-wrap')[0];
        if (!old || !state.data || state.tab !== 'apps' || (state.selectedOnly && !size(state.selected))) {
            render();
            return;
        }
        var scroll = newMap();
        $(old).find('.ea-objects').each(function () { scroll[this.getAttribute('data-app')] = this.scrollTop; });
        var tableTop = 0;
        $(old).find('.ea-table-scroll').each(function () { tableTop = this.scrollTop; });
        var active = document.activeElement;
        var fid = active && old.contains(active) ? active.getAttribute('data-fid') : null;
        var next = renderGrid()[0];
        old.parentNode.replaceChild(next, old);
        // The bar counts the selected objects the table's cap leaves out, so a new sort or filter changes it (with
        // nothing selected it only holds a hint). jQuery's replaceWith, as selectionChanged does: its buttons
        // have directly bound handlers.
        if (size(state.selected)) { $root.find('.ea-selection').first().replaceWith(renderSelectionBar()); }
        $(next).find('.ea-objects').each(function () {
            var top = scroll[this.getAttribute('data-app')];
            if (top) { this.scrollTop = top; }
        });
        if (tableTop) { $(next).find('.ea-table-scroll').each(function () { this.scrollTop = tableTop; }); }
        if (fid) {
            // Focus was on a row control (reached by Tab) and the swap dropped it.
            var found = $(next).find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0];
            if (found) { found.focus(); }
        }
        announceCount(gridCount + unseenNote);
    }

    // The selection changed (a tick, or an app's select-all): update what it drives
    // and nothing else. A full render() here cost 1 s at 5,000 rows and 2.5 s at
    // 20,000, for a tick. Three things read state.selected while drawing: the app's
    // select-all box or the table's header box (checked or half-ticked), the selection bar, and the open bulk
    // permissions panel. Keep this function in step with anything new that does. Which rows are listed reads it
    // too (a ticked object is always listed), but only on the next redraw: an unticked row stays where it is
    // until then, so rows do not jump under the pointer and a mis-click can be undone. The one exception is
    // "Show selected only" with nothing left selected: the switch and the list it narrowed end now, below.
    // ``box`` is the .ea-app section, or the .ea-objtable, the tick is in; its ticks are the same set
    // renderApp and renderTable count, and reading them is O(rows in it), not O(model).
    // ``rangeText``: what a range of ticks says for itself when this ends "Show selected only", see below.
    function selectionChanged(box, rangeText) {
        if (box) {
            var $ticks = $(box).find('.ea-select');
            var picked = $ticks.filter(':checked').length;
            $(box).find('.ea-select-app, .ea-select-shown').first().prop({
                checked: $ticks.length > 0 && picked === $ticks.length,
                indeterminate: picked > 0 && picked < $ticks.length
            });
        }
        // jQuery's replaceWith, not replaceChild: the bar's buttons have directly
        // bound handlers whose data jQuery must clean up.
        $root.find('.ea-selection').first().replaceWith(renderSelectionBar());
        if (state.panel && (state.panel.mode === 'bulk' || state.panel.mode === 'objexport')) {
            // The export panel shows the selection's count and whether it fits one export. Its
            // own controls are kept in the panel, so a rebuild loses nothing.
            // buildPanel, not renderPanel: its snapshot and restore scan every
            // [data-fid] on the page, and focus is on the tick, which is untouched.
            buildPanel();
        }
        if (state.selectedOnly && !size(state.selected)) {
            // Nothing is selected, so "Show selected only" has nothing to list: end it, as render() does, and draw the
            // filtered list again. After the click, as a change handler's redraw can lose the next one (afterPress).
            redrawAfterPress(function () {
                if (!state.selectedOnly || size(state.selected)) { return; }
                // Off here, not in render(), so this announcement (with a range's words) is the only one.
                state.selectedOnly = false;
                render();
                // The row just unticked may be gone from the list it came back to, and focus with it.
                var active = document.activeElement;
                if (!active || !$root[0].contains(active)) { focusFid('filter'); }
                announceCount((rangeText || 'Nothing selected.') + ' ' + gridCount);
            });
        }
    }

    // --------------------------------------------------------------- events

    // Range selection is the table's only (the Boxes view keeps single clicks). The anchor is the object
    // key of the last row box clicked without Shift; it is not state: nothing draws from it. A change
    // event carries no shiftKey, but the browser sends a click (with it, from a mouse or from Shift+Space)
    // just before it, so the click leaves a note for the change that follows.
    var tableAnchor = null;
    var tickClick = null;

    $root.on('click', '.ea-objtable .ea-select', function (event) {
        tickClick = { box: this, shift: !!event.shiftKey };
    });

    // Gives every tick from ``from`` to ``to`` (positions in ``ticks``, either way round) the state
    // ``on``, and returns how many it set. A clone's row has no tick, so it is never in the list.
    function tickRange(ticks, from, to, on) {
        var low = Math.min(from, to);
        var high = Math.max(from, to);
        for (var i = low; i <= high; i += 1) {
            var key = $(ticks[i]).closest('[data-key]').attr('data-key');
            ticks[i].checked = on;
            if (on) { state.selected[key] = true; } else { delete state.selected[key]; }
        }
        return high - low + 1;
    }

    $root.on('change', '.ea-select', function () {
        // The box's li and the table's tr both carry the object's key; a clone's row has no tick.
        var objKey = $(this).closest('[data-key]').attr('data-key');
        var table = $(this).closest('.ea-objtable')[0];
        var shift = !!(tickClick && tickClick.box === this && tickClick.shift);
        tickClick = null;
        var counted = 0;
        if (table && shift && tableAnchor !== null) {
            // Keys hold quotes and spaces, so the anchor is found by comparing, not by a selector.
            var ticks = $(table).find('.ea-select').toArray();
            var anchorFid = 'sel:' + tableAnchor;
            var from = -1;
            var to = ticks.indexOf(this);
            for (var i = 0; i < ticks.length; i += 1) {
                if (ticks[i].getAttribute('data-fid') === anchorFid) { from = i; break; }
            }
            // An anchor no longer drawn (a filter, a new order's cap) leaves a plain click.
            if (from !== -1 && to !== -1) { counted = tickRange(ticks, from, to, this.checked); }
        }
        if (!counted) {
            if (this.checked) { state.selected[objKey] = true; } else { delete state.selected[objKey]; }
        }
        if (table && !(shift && counted)) { tableAnchor = objKey; }
        // Not flushFilters(): as with a select-all, a tick acts on the list the person
        // can see; a pending filter redraws the grid later from state.selected.
        // "Show selected only" ends with the last tick, and its redraw speaks for it (with the range's words).
        var ending = state.selectedOnly && !size(state.selected);
        selectionChanged($(this).closest('.ea-app, .ea-objtable')[0], counted > 1 ?
            plural(counted, 'object') + ' unticked; nothing selected.' : '');
        if (counted > 1 && !ending) {
            // Only the box clicked speaks for itself; the others in the range change silently. The bar,
            // just redrawn, has the whole sentence when some of what is left selected is out of sight.
            var left = size(state.selected);
            announceCount(plural(counted, 'object') + (this.checked ? ' ticked; ' : ' unticked; ') +
                (unseenNote ? unseenNote.trim() : left ? plural(left, 'object') + ' selected.' : 'nothing selected.'));
        }
    });

    // Left and Right move between the tabs, as in any tab list.
    $root.on('keydown', '.ea-tab', function (event) {
        if (event.which !== 37 && event.which !== 39) { return; }
        event.preventDefault();
        var $tabs = $root.find('.ea-tab');
        var next = ($tabs.index(this) + (event.which === 39 ? 1 : $tabs.length - 1)) % $tabs.length;
        $tabs.eq(next).click();
        $root.find('.ea-tab').eq(next).focus();
    });

    $root.on('click', '.ea-discard-one', function (event) {
        event.stopPropagation();
        discardOne(this.getAttribute('data-key'), this.getAttribute('data-kind'));
    });

    $root.on('click', '.ea-discard-app', function (event) {
        event.stopPropagation();
        discardNewApp(this.getAttribute('data-app'));
    });

    $root.on('click', '.ea-clone', function () {
        var name = this.getAttribute('data-app');
        openPanel(newAppPanel(name));
    });

    $root.on('click', '.ea-app-perms', function () {
        if (!leavePanel()) { return; }
        openPanel({ mode: 'appperms', app: this.getAttribute('data-app') });
    });

    // The x on an app's "permissions changed" badge. Focus returns to that
    // app's Permissions... button, or to Apply when the filters hide the box.
    $root.on('click', '.ea-discard-app-perms', function (event) {
        event.stopPropagation();
        var name = this.getAttribute('data-app');
        if (!state.appAcls[name] || state.busy) { return; }
        state.capRefusal = null;
        delete state.appAcls[name];
        state.message = { kind: 'info', lines: ['Discarded the staged change "permissions changed" for ' +
            appText(name) + '.'] };
        render();
        var fid = 'perms:' + name;
        var found = $root.find('[data-fid]').filter(function () { return this.getAttribute('data-fid') === fid; })[0] ||
            $root.find('.ea-apply')[0];
        if (found) { found.focus(); }
    });

    $root.on('click', '.ea-export', function () {
        if (!leavePanel()) { return; }
        openPanel({ mode: 'export', app: this.getAttribute('data-app'), merge: true, contents: 'all', format: 'spl',
            working: false, status: null });
    });

    $root.on('change', '.ea-select-app, .ea-select-shown', function () {
        var box = $(this).closest('.ea-app, .ea-objtable')[0];
        var on = this.checked;
        // The box's (or the table's) own ticks are the objects shown in it: a staged copy or a move's
        // old row draws a spacer, a clone's row an empty cell, not a tick, so it cannot be selected.
        $(box).find('.ea-select').each(function () {
            var objKey = $(this).closest('[data-key]').attr('data-key');
            if (on) { state.selected[objKey] = true; } else { delete state.selected[objKey]; }
            this.checked = on;
        });
        selectionChanged(box);
    });

    // A click anywhere outside the type menu closes it, as a drop-down should.
    // (A click inside it re-renders the menu, detaching the target, hence the
    // contains() check.)
    $(document).on('click', function (event) {
        if (state.typesOpen && document.contains(event.target) && !$(event.target).closest('.ea-types').length) {
            state.typesOpen = false;
            render();
        }
    });

    $root.on('click', '.ea-object-name', function () {
        // A box's row and a table's row both carry the object's key (the table's row is not an .ea-object).
        var objKey = $(this).closest('[data-key]').attr('data-key');
        openPanel({ mode: 'object', key: objKey });
    });

    // A column header of the table: the same column again reverses the order, another starts
    // ascending. The column comes from the page's own button; one that names no column is ignored.
    $root.on('click', '.ea-sort', function () {
        var column = this.getAttribute('data-sort');
        if (!TABLE_COLUMN_LABELS[column]) { return; }
        var dir = state.tableSort.column === column && state.tableSort.dir === 'asc' ? 'desc' : 'asc';
        state.tableSort = { column: column, dir: dir };
        renderFilterResults();
        // A new order is read from its first row: the header stays in view, the rows go back to the top.
        $root.find('.ea-table-scroll').each(function () { this.scrollTop = 0; });
        // After the redraw, which announces the count itself: the order is what changed, and what
        // it pushed past the table's cap.
        announceCount('Sorted by ' + TABLE_COLUMN_LABELS[column] + ', ' + (dir === 'desc' ? 'descending' : 'ascending') +
            '.' + unseenNote);
    });

    // Drag and drop. Dragging a selected object carries every selected one;
    // dragging an unselected one carries just that object.
    $root.on('dragstart', '.ea-object[draggable="true"]', function (event) {
        var objKey = this.getAttribute('data-key');
        state.dragKeys = state.selected[objKey] ? keys(state.selected) : [objKey];
        var transfer = event.originalEvent.dataTransfer;
        transfer.effectAllowed = 'copyMove';
        // Firefox starts a drag only when some data is set.
        transfer.setData('text/plain', state.byKey[objKey] ? state.byKey[objKey].name : '');
        $(this).addClass('ea-dragging');
        // After dragstart, not in it (see $hiddenDrop).
        setTimeout(showHiddenDrop, 0);
    });

    $root.on('dragend', '.ea-object', function () {
        state.dragKeys = null;
        $(this).removeClass('ea-dragging');
        $root.find('.ea-drop').removeClass('ea-drop');
        hideHiddenDrop();
    });

    // A filter redraw can replace the dragged row mid-drag; its dragend then
    // fires on a detached node and never reaches $root.
    $(document).on('dragend', function () {
        state.dragKeys = null;
        hideHiddenDrop();
    });

    // The list opens when the pointer enters the area and stays open until the
    // drag ends or the other area is entered (they share the space above the
    // row), so it does not flicker as the pointer moves between items. The
    // strip counts are worked out once it is open, when it has a size.
    $root.on('dragenter', '.ea-hidden-area', function () {
        if (!state.dragKeys || $(this).hasClass('ea-hidden-open')) { return; }
        stopHiddenScroll();
        $hiddenDrop.find('.ea-hidden-area').removeClass('ea-hidden-open');
        $(this).addClass('ea-hidden-open');
        updateHiddenScroll(hiddenAreas[$(this).attr('data-kind')]);
    });

    // Held over a strip, the list scrolls from a timer until the pointer leaves it.
    $root.on('dragenter', '.ea-hidden-scroll', function () {
        if (!state.dragKeys) { return; }
        var $strip = $(this);
        if (hiddenScrollStrip && hiddenScrollStrip[0] === this) { return; }
        startHiddenScroll($strip, hiddenAreas[$strip.closest('.ea-hidden-area').attr('data-kind')]);
    });

    $root.on('dragleave', '.ea-hidden-scroll', function (event) {
        if (!this.contains(event.originalEvent.relatedTarget)) { stopHiddenScroll(); }
    });

    $root.on('drop', '.ea-hidden-scroll', function (event) {
        event.preventDefault();   // a strip takes no drop; the drag ends and hides the areas
        stopHiddenScroll();
    });

    $root.on('dragover', '.ea-hidden-area', function (event) {
        if (state.dragKeys) { event.preventDefault(); }   // keeps the area a live drag target
    });

    $root.on('dragover', '.ea-app, .ea-hidden-target', function (event) {
        var app = state.apps[this.getAttribute('data-app')];
        if (!state.dragKeys || !app || !app.target) { return; }
        event.preventDefault();   // marks the box as a valid drop target
        // The pointer shows a copy when Ctrl (Cmd) is held, or when nothing
        // dragged can be moved (it ships in a default folder).
        var original = event.originalEvent;
        var copying = original.ctrlKey || original.metaKey || !$.grep(state.dragKeys, function (k) {
            return state.byKey[k] && state.byKey[k].movable;
        }).length;
        original.dataTransfer.dropEffect = copying ? 'copy' : 'move';
        $(this).addClass('ea-drop');
    });

    $root.on('dragleave', '.ea-app, .ea-hidden-target', function (event) {
        if (!this.contains(event.originalEvent.relatedTarget)) { $(this).removeClass('ea-drop'); }
    });

    // A listed hidden app takes a drop exactly as its box would.
    $root.on('drop', '.ea-app, .ea-hidden-target', function (event) {
        event.preventDefault();
        var app = this.getAttribute('data-app');
        var dragged = state.dragKeys || [];
        var original = event.originalEvent;
        state.dragKeys = null;
        hideHiddenDrop();
        withinCap(function () {
            stageTransfer(dragged, app, original.ctrlKey || original.metaKey ? 'copy' : 'auto');
        });
        render();
    });

    $root.on('focusout', '.ea-types', function (event) {
        var next = event.relatedTarget;
        // A re-render inside the menu also fires focusout, with no next
        // element; only a move to a control outside the menu closes it.
        if (state.typesOpen && next && document.contains(next) && !$(next).closest('.ea-types').length) {
            state.typesOpen = false;
            render();
        }
    });

    $(document).on('keydown', function (event) {
        if (event.which !== 27) { return; }
        if (state.typesOpen) {
            state.typesOpen = false;
            render();
            $root.find('[data-fid="types-button"]').focus();
        } else if (state.panel && state.tab === 'apps') {
            // Not on the precedence tab: a key press must not discard a panel nobody can see.
            closePanel();
        }
    });

    // Leaving with staged changes silently discards them; let the browser ask.
    $(window).on('beforeunload', function () {
        if (size(state.pending) || size(state.clones) || size(state.newApps) || size(state.appAcls)) {
            return 'There are staged changes that have not been applied.';
        }
        return undefined;
    });

    start();
}, function (err) {
    // A script this page needs did not load: most often easyadmin_common.js, the helpers it
    // shares with Role and User management (an interrupted download, or a Splunk Web that ran
    // this script before that one). Without this the panel would say "Loading..." for ever.
    // Plain DOM, because the shared helpers may be what is missing; the module names come from
    // RequireJS, not from data, and go in as text.
    require(['splunkjs/mvc/simplexml/ready!'], function () {
        var root = document.getElementById('easyadmin-apps');
        if (!root) { return; }
        // The shared splunkIsDark lives in the file that failed, so this repeats its rule: the
        // first opaque background behind the panel, dark when its luminance is below 0.2. It
        // runs before the alert is drawn so the message is never a pale box on a dark page.
        var dark = false;
        for (var node = root.parentNode; node && node.nodeType === 1; node = node.parentNode) {
            var rgb = /rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+%?))?/
                .exec(window.getComputedStyle(node).backgroundColor || '');
            if (!rgb || (rgb[4] !== undefined && parseFloat(rgb[4]) === 0)) { continue; }
            var lin = function (v) {
                var c = parseFloat(v) / 255;
                return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
            };
            dark = 0.2126 * lin(rgb[1]) + 0.7152 * lin(rgb[2]) + 0.0722 * lin(rgb[3]) < 0.2;
            break;
        }
        root.classList.toggle('ea-dark', dark);
        var missing = (err && err.requireModules) || [];
        var message = document.createElement('div');
        message.className = 'ea-message ea-error';
        message.setAttribute('role', 'alert');
        message.textContent = 'App management could not start: '
            + (missing.length ? 'the script "' + missing.join('", "') + '" did not load. '
                : 'a script it needs did not load. ')
            + 'Reload the page. If this keeps happening, reinstall the Easy Admin app.';
        root.textContent = '';
        root.appendChild(message);
    });
});
