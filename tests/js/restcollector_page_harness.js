/*
 * Smoke harness for the restcollector page scripts: dev tooling, never packaged.
 *
 * Why it exists: in Easy Admin's #155 a one-argument slip in applyTheme (splunkIsDark was called without the
 * page root) kept both pages on "Loading..." and was found only by the UI tests, about 50 minutes
 * into the full `live` stage. This loads the real page scripts in a Node `vm` against a small
 * stand-in for the browser, jQuery, RequireJS and Splunk Web, and reports what happened, in
 * well under a second.
 *
 * It is a smoke test: it proves a page loads, asks for its data and draws. It does not prove how
 * the page looks or behaves under the mouse; the UI tests stay the judge of that.
 *
 * Usage: node restcollector_page_harness.js <config.json> <result.json>
 *   config:  scripts (absolute paths, in the order the view lists them), root_id, loading_text,
 *            later_status (optional: an HTTP error status answered to every GET after the first),
 *            model (the endpoint's GET answer), later_models (optional: the answers to the second, third... GET, the last
 *            one repeated; a Reload after the server's data changed), post_answer (optional: what a POST to the endpoint, an Apply,
 *            answers with, as JSON; without it the POST is refused with HTTP 500), details (optional: the answer to the
 *            panel's GET of one object's settings, as JSON; without it that GET gets the page data), get_answers (optional: {url path: {status, json, pending}}, the answer to a GET of another endpoint the page reads; any other GET is refused with HTTP 500), fetch (the answer to an export request: {status, headers, json, body, network_error}; default HTTP 500), endpoint (its URL path), endpoint_status (200 or
 *            an error status), prefs ({theme} or null to make the preference request fail),
 *            background (the colour the root's parent reports, an "rgb(...)" string),
 *            system_dark (optional: whether the operating system asks for dark; defines window.matchMedia,
 *            which answers for (prefers-color-scheme: dark) only, throwing on every other query, and on that
 *            query when it is "throws"; absent, there is no window.matchMedia),
 *            nav_links (optional): a list of {href, text}, drawn in a <nav id="appbar"> outside the page's
 *            root, like Splunk's app bar; steps may also be {add_link: {href, text}} (a link Splunk draws
 *            later), {mousedown: selector} or {at_document: type} (an event page code dispatches at the
 *            document itself, which is no element),
 *            search (the page's query string, e.g. "?ea_max_request_bytes=600"), steps (what a
 *            person does once the page has drawn: a list of {click: selector}, {check:
 *            selector}, {toggle: selector} (opens or closes a <details> and fires its toggle event), {hover: selector} (the pointer moves onto it: mouseout on the last one, then mouseover), {leave: true} (the pointer leaves the page), {focus: selector} (focusout on the focused element, then focus and focusin), {blur: true} (focus goes to the body), {fill: selector, value: text} (sets the value, fires input, and change when change is true) or {key: "Escape", shift: bool, ctrl: bool} (a key press on the focused element), each acting on the first match (or the one at index nth) and followed by a drain (not when drain is false, except for a key press); a selector with
 *            no match is an error, so a renamed control cannot make a test pass by doing nothing).
 *            post_answers (optional: {url path: {status, json, pending, reject}} or a list of them, the answer to a POST to that URL; the last repeats; pending: true is never answered; reject: {status, text} fails as jQuery does, e.g. {status: 200, text: "parsererror"}), get_answers values may also be a list (the first, second... GET of that URL) and {hold: true} keeps an answer back until a {release: true} step, confirm_result (false: the page's confirm dialogs are cancelled), hash (the page's #fragment),
 *            probe (optional): a list of selectors to report on once the steps have run.
 *   result:  errors, requests (method, url and the body a POST sent), confirms (the text of each confirm dialog), downloads (file names the page saved, and the
 *            text of a file it built from strings), reloads, root_text,
 *            active (the focused element: tag, classes, attrs), root_classes, roles, buttons ({text, title, disabled}), probes ({selector: [{text, attrs, disabled}]}
 *            for every element the selector matches, in document order, so a test can read aria-sort,
 *            aria-pressed or the order of rows; a selector that matches nothing gives []). It goes to a file, not
 *            stdout, because page code may log.
 *
 * Extending it: a page that starts using a jQuery method, selector form or DOM method the stub
 * lacks fails loudly ("the test's jQuery stub has no .x()"; "stub selector engine cannot parse")
 * instead of passing by accident. A DOM property it lacks does not: it reads as undefined.
 * A step's gap is listed in the result's errors; a probe's, or a config the harness cannot use,
 * ends the run with exit status 1 and the error on stderr.
 * Add the missing piece here, keeping jQuery 3's meaning.
 *
 * Plain ES2015 and built-in modules only, so it runs on Node 18 or later.
 */
'use strict';

var fs = require('fs');
var vm = require('vm');

var major = parseInt(process.versions.node.split('.')[0], 10);
if (major < 18) {
    process.stderr.write('Node.js 18 or later is needed; this is ' + process.version + '\n');
    process.exit(2);
}

var config = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
var resultPath = process.argv[3];

var errors = [];
var requests = [];
var downloads = [];

// The text of each Blob a page builds from strings, by the object URL it got for it. A download
// made from a fetched Blob (the app exports) has none: only its file name is noted.
var blobText = new WeakMap();
var objectText = {};
class PageBlob extends Blob {
    constructor(parts, options) {
        super(parts, options);
        if (Array.isArray(parts) && parts.every(function (part) { return typeof part === 'string'; })) {
            blobText.set(this, parts.join(''));
        }
    }
}
class PageURL extends URL {
    static createObjectURL(blob) {
        var url = URL.createObjectURL(blob);
        if (blobText.has(blob)) { objectText[url] = blobText.get(blob); }
        return url;
    }
}
var reloads = [];
var confirms = [];   // the text of each confirm dialog the page opened
var modelGets = 0;   // GETs of the page data so far: the first gets config.model, later ones later_models
var answerCounts = {};   // requests so far per URL, for the answers given as a list

function note(err) {
    errors.push(err && err.stack ? String(err.stack) : String(err));
}

// ---------------------------------------------------------------- timers
//
// A virtual clock: tasks run in time order, then in the order they were queued, and nothing
// waits for real time. Callbacks that jQuery or RequireJS would run later never run inline.

var tasks = [];
var held = [];   // answers marked {hold: true}, kept until a {release: true} step
var now = 0;
var seq = 0;
var cancelled = new Set();

function later(fn, delay) {
    seq += 1;
    tasks.push({ at: now + (delay > 0 ? delay : 0), seq: seq, fn: fn });
    return seq;
}

// Counted over the whole run, so a page that keeps queueing timers from promise callbacks is
// stopped too. Returns how many tasks this call ran.
var totalRan = 0;

function drain() {
    var ran = 0;
    while (tasks.length) {
        if (totalRan >= 10000) {
            note(new Error('timers never settled: 10000 tasks ran and more are queued'));
            tasks.length = 0;
            return ran;
        }
        var best = 0;
        for (var i = 1; i < tasks.length; i += 1) {
            if (tasks[i].at < tasks[best].at || (tasks[i].at === tasks[best].at && tasks[i].seq < tasks[best].seq)) {
                best = i;
            }
        }
        var task = tasks.splice(best, 1)[0];
        if (cancelled.has(task.seq)) { continue; }
        now = task.at;
        ran += 1;
        totalRan += 1;
        try { task.fn(); } catch (err) { note(err); }
    }
    return ran;
}

// ---------------------------------------------------------------- DOM

function unsupported(what) {
    throw new Error('the test\'s DOM stub has no ' + what + '; add it to tests/js/restcollector_page_harness.js');
}

class Text {
    constructor(data) { this.nodeType = 3; this.nodeName = '#text'; this.data = String(data); this.parentNode = null; }
    get textContent() { return this.data; }
    set textContent(value) { this.data = String(value); }
    get nodeValue() { return this.data; }
    cloneNode() { return new Text(this.data); }
}

// ---- selectors: tag, #id, .class, [attr], [attr="v"], :checked, descendant (space) and comma.
// Anything else throws, so a new form fails loudly instead of matching nothing.

function parseSelector(text) {
    var groups = text.split(',').map(function (part) { return part.trim(); });
    return groups.map(function (group) {
        if (!group) { throw new Error('stub selector engine cannot parse "' + text + '"'); }
        var compounds = [];
        var pos = 0;
        while (pos < group.length) {
            while (group[pos] === ' ') { pos += 1; }
            if (pos >= group.length) { break; }
            var compound = { tag: null, id: null, classes: [], attrs: [], checked: false };
            var start = pos;
            var m;
            while (pos < group.length && group[pos] !== ' ') {
                var rest = group.slice(pos);
                if ((m = /^[A-Za-z][A-Za-z0-9-]*|^\*/.exec(rest)) && pos === start) {
                    compound.tag = m[0] === '*' ? null : m[0].toLowerCase();
                } else if ((m = /^#([A-Za-z0-9_-]+)/.exec(rest))) {
                    compound.id = m[1];
                } else if ((m = /^\.([A-Za-z0-9_-]+)/.exec(rest))) {
                    compound.classes.push(m[1]);
                } else if ((m = /^\[([A-Za-z0-9_:-]+)(?:=(?:"([^"]*)"|'([^']*)'))?\]/.exec(rest))) {
                    compound.attrs.push({ name: m[1], value: m[2] !== undefined ? m[2] : m[3] });
                } else if ((m = /^:checked/.exec(rest))) {
                    compound.checked = true;
                } else {
                    throw new Error('stub selector engine cannot parse "' + text + '"');
                }
                pos += m[0].length;
            }
            compounds.push(compound);
        }
        if (!compounds.length) { throw new Error('stub selector engine cannot parse "' + text + '"'); }
        return compounds;
    });
}

function matchesCompound(el, c) {
    if (c.tag && el.tagName.toLowerCase() !== c.tag) { return false; }
    if (c.id && el.getAttribute('id') !== c.id) { return false; }
    var i;
    for (i = 0; i < c.classes.length; i += 1) {
        if (!el.classList.contains(c.classes[i])) { return false; }
    }
    for (i = 0; i < c.attrs.length; i += 1) {
        var have = el.getAttribute(c.attrs[i].name);
        if (have === null) { return false; }
        if (c.attrs[i].value !== undefined && have !== c.attrs[i].value) { return false; }
    }
    if (c.checked && el.checked !== true) { return false; }
    return true;
}

function matchesChain(el, chain) {
    var last = chain.length - 1;
    if (!matchesCompound(el, chain[last])) { return false; }
    var node = el.parentNode;
    var i = last - 1;
    while (i >= 0) {
        while (node && node.nodeType === 1 && !matchesCompound(node, chain[i])) { node = node.parentNode; }
        if (!node || node.nodeType !== 1) { return false; }
        node = node.parentNode;
        i -= 1;
    }
    return true;
}

function matchesSelector(el, selector) {
    return parseSelector(selector).some(function (chain) { return matchesChain(el, chain); });
}

function descendants(node, out) {
    node.childNodes.forEach(function (child) {
        if (child.nodeType === 1) { out.push(child); descendants(child, out); }
    });
    return out;
}

class ClassList {
    constructor(el) { this.el = el; }
    names() { return (this.el.getAttribute('class') || '').split(/\s+/).filter(Boolean); }
    store(names) { this.el.setAttribute('class', names.join(' ')); }
    contains(name) { return this.names().indexOf(name) >= 0; }
    add() {
        var names = this.names();
        Array.prototype.forEach.call(arguments, function (n) { if (names.indexOf(n) < 0) { names.push(n); } });
        this.store(names);
    }
    remove() {
        var drop = Array.prototype.slice.call(arguments);
        this.store(this.names().filter(function (n) { return drop.indexOf(n) < 0; }));
    }
    toggle(name, force) {
        var on = force === undefined ? !this.contains(name) : !!force;
        if (on) { this.add(name); } else { this.remove(name); }
        return on;
    }
}

class Element {
    constructor(tag, doc) {
        this.nodeType = 1;
        this.tagName = String(tag).toUpperCase();
        this.nodeName = this.tagName;
        this.ownerDocument = doc;
        this.parentNode = null;
        this.childNodes = [];
        this.attrs = new Map();
        this.classList = new ClassList(this);
        this.style = { setProperty: function () {}, removeProperty: function () {} };
        this.value = '';
        this.checked = false;
        this.disabled = false;
        this.indeterminate = false;
        this.scrollTop = 0;
        this.scrollLeft = 0;
        this.offsetWidth = 0;
        this.offsetHeight = 0;
        this.offsetTop = 0;
        this.offsetLeft = 0;
        this.clientWidth = 0;
        this.clientHeight = 0;
    }
    // A native click is only used to start a download: note the file name the page asked for,
    // and the text of a file the page built itself (a CSV export), so its content can be checked.
    click() {
        var download = { filename: this.download, href: String(this.href) };
        if (Object.prototype.hasOwnProperty.call(objectText, download.href)) { download.text = objectText[download.href]; }
        downloads.push(download);
    }
    get children() { return this.childNodes.filter(function (n) { return n.nodeType === 1; }); }
    get firstChild() { return this.childNodes[0] || null; }
    get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
    get nextSibling() {
        var s = this.parentNode ? this.parentNode.childNodes : [];
        return s[s.indexOf(this) + 1] || null;
    }
    get previousSibling() {
        var s = this.parentNode ? this.parentNode.childNodes : [];
        return s[s.indexOf(this) - 1] || null;
    }
    get id() { return this.getAttribute('id') || ''; }
    set id(v) { this.setAttribute('id', v); }
    get className() { return this.getAttribute('class') || ''; }
    set className(v) { this.setAttribute('class', v); }
    get textContent() {
        return this.childNodes.map(function (n) { return n.textContent; }).join('');
    }
    set textContent(value) {
        this.childNodes.forEach(function (n) { n.parentNode = null; });
        this.childNodes = [];
        if (value !== '' && value !== null && value !== undefined) { this.appendChild(new Text(value)); }
    }
    getAttribute(name) { return this.attrs.has(name) ? this.attrs.get(name) : null; }
    setAttribute(name, value) { this.attrs.set(name, String(value)); }
    removeAttribute(name) { this.attrs.delete(name); }
    hasAttribute(name) { return this.attrs.has(name); }
    detach(node) {
        if (node.parentNode) {
            var siblings = node.parentNode.childNodes;
            siblings.splice(siblings.indexOf(node), 1);
            node.parentNode = null;
        }
    }
    appendChild(node) {
        this.detach(node);
        node.parentNode = this;
        this.childNodes.push(node);
        return node;
    }
    insertBefore(node, ref) {
        if (!ref) { return this.appendChild(node); }
        this.detach(node);
        node.parentNode = this;
        this.childNodes.splice(this.childNodes.indexOf(ref), 0, node);
        return node;
    }
    removeChild(node) {
        if (node.parentNode !== this) { throw new Error('removeChild: not a child of this node'); }
        this.detach(node);
        return node;
    }
    replaceChild(node, old) {
        this.insertBefore(node, old);
        this.removeChild(old);
        return old;
    }
    remove() { this.detach(this); }
    contains(node) {
        while (node) { if (node === this) { return true; } node = node.parentNode; }
        return false;
    }
    cloneNode(deep) {
        var copy = new Element(this.tagName, this.ownerDocument);
        this.attrs.forEach(function (v, k) { copy.attrs.set(k, v); });
        copy.value = this.value;
        copy.checked = this.checked;
        copy.disabled = this.disabled;
        if (deep) { this.childNodes.forEach(function (n) { copy.appendChild(n.cloneNode(true)); }); }
        return copy;
    }
    matches(selector) { return matchesSelector(this, selector); }
    closest(selector) {
        var node = this;
        while (node && node.nodeType === 1) {
            if (node.matches(selector)) { return node; }
            node = node.parentNode;
        }
        return null;
    }
    querySelectorAll(selector) {
        return descendants(this, []).filter(function (el) { return matchesSelector(el, selector); });
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    focus() { this.ownerDocument.activeElement = this; }
    blur() { if (this.ownerDocument.activeElement === this) { this.ownerDocument.activeElement = this.ownerDocument.body; } }
    select() {}
    setSelectionRange() {}
    // Tables, as the shared helpers read them.
    get tHead() { return this.children.filter(function (c) { return c.tagName === 'THEAD'; })[0] || null; }
    get tBodies() { return this.children.filter(function (c) { return c.tagName === 'TBODY'; }); }
    get rows() {
        var out = [];
        var collect = function (section) { section.children.forEach(function (r) { if (r.tagName === 'TR') { out.push(r); } }); };
        if (this.tagName === 'TABLE') {
            if (this.tHead) { collect(this.tHead); }
            this.tBodies.forEach(collect);
        } else {
            collect(this);
        }
        return out;
    }
    get cells() { return this.children.filter(function (c) { return c.tagName === 'TD' || c.tagName === 'TH'; }); }
    get cellIndex() { return this.parentNode ? this.parentNode.cells.indexOf(this) : -1; }
    addEventListener() { unsupported('addEventListener (use jQuery .on())'); }
}

// Native listeners on the document, capture phase only (the one form the shared script uses, for
// links Splunk draws and redraws). They run before any jQuery handler, as in a browser.
var captureListeners = [];

var documentListeners = new Map();

var document = {
    nodeType: 9,
    nodeName: '#document',
    parentNode: null,
    activeElement: null,
    readyState: 'complete',
    createElement: function (tag) { return new Element(tag, document); },
    createElementNS: function (ns, tag) { return new Element(tag, document); },
    createTextNode: function (text) { return new Text(text); },
    getElementById: function (id) {
        return descendants(document, []).filter(function (el) { return el.getAttribute('id') === id; })[0] || null;
    },
    querySelectorAll: function (selector) {
        return descendants(document, []).filter(function (el) { return matchesSelector(el, selector); });
    },
    querySelector: function (selector) { return document.querySelectorAll(selector)[0] || null; },
    contains: function (node) {
        while (node) { if (node === document) { return true; } node = node.parentNode; }
        return false;
    },
    addEventListener: function (type, fn, capture) {
        if (capture !== true) { unsupported('document.addEventListener without capture (use jQuery .on())'); }
        captureListeners.push({ type: type, fn: fn });
    },
    execCommand: function () { return false; }
};
document.childNodes = [];
document.documentElement = new Element('html', document);
document.body = new Element('body', document);
document.documentElement.appendChild(document.body);
document.childNodes.push(document.documentElement);
document.documentElement.parentNode = document;
document.activeElement = document.body;

// ---------------------------------------------------------------- jQuery

var listeners = new Map();   // target (element, window, document) -> [{type, ns, selector, fn}]

function listenersOf(target) {
    if (!listeners.has(target)) { listeners.set(target, []); }
    return listeners.get(target);
}

function makeEvent(type, target, extra) {
    var event = {
        type: type, target: target, currentTarget: target, which: 0, key: undefined,
        defaultPrevented: false, propagationStopped: false,
        preventDefault: function () { event.defaultPrevented = true; },
        isDefaultPrevented: function () { return event.defaultPrevented; },
        stopPropagation: function () { event.propagationStopped = true; },
        stopImmediatePropagation: function () { event.propagationStopped = true; }
    };
    if (extra) { Object.keys(extra).forEach(function (k) { event[k] = extra[k]; }); }
    return event;
}

function dispatch(target, type, extra) {
    var event = makeEvent(type, target, extra);
    var node = target;
    if (document.contains(target)) {
        event.currentTarget = document;
        captureListeners.slice().forEach(function (l) {
            if (l.type === type && !event.propagationStopped) { l.fn.call(document, event); }
        });
    }
    while (node && !event.propagationStopped) {
        var list = (listeners.get(node) || []).slice();
        for (var i = 0; i < list.length; i += 1) {
            var l = list[i];
            if (l.type !== type) { continue; }
            var owner = node;
            if (l.selector) {
                owner = null;
                var hit = target;
                while (hit && hit !== node) {
                    if (hit.nodeType === 1 && matchesSelector(hit, l.selector)) { owner = hit; break; }
                    hit = hit.parentNode;
                }
                if (!owner) { continue; }
            }
            event.currentTarget = owner;
            l.fn.call(owner, event);
        }
        node = node === windowObject ? null : (node.parentNode || (node === document ? windowObject : null));
    }
    return event;
}

function isNode(x) { return x instanceof Element || x instanceof Text; }

function toJQ(x) {
    return x instanceof JQ ? x.toArray() : Array.isArray(x) ? x : [x];
}

class JQ {
    constructor(items) {
        var list = [];
        items.forEach(function (n) { if (n !== undefined && n !== null && list.indexOf(n) < 0) { list.push(n); } });
        for (var i = 0; i < list.length; i += 1) { this[i] = list[i]; }
        this.length = list.length;
    }
    toArray() { return Array.prototype.slice.call(this); }
    get(i) { return i === undefined ? this.toArray() : this[i < 0 ? this.length + i : i]; }
    eq(i) { return new JQ([this[i < 0 ? this.length + i : i]]); }
    first() { return this.eq(0); }
    each(fn) {
        for (var i = 0; i < this.length; i += 1) { if (fn.call(this[i], i, this[i]) === false) { break; } }
        return this;
    }
    find(selector) {
        var out = [];
        this.each(function () { if (this.querySelectorAll) { out = out.concat(this.querySelectorAll(selector)); } });
        return new JQ(out);
    }
    closest(selector) {
        var out = [];
        this.each(function () { if (this.closest) { out.push(this.closest(selector)); } });
        return new JQ(out.filter(Boolean));
    }
    children() {
        var out = [];
        this.each(function () { out = out.concat(this.children); });
        return new JQ(out);
    }
    parent() { return new JQ(this.toArray().map(function (n) { return n.parentNode; }).filter(function (n) { return n && n.nodeType === 1; })); }
    filter(test) {
        var list = this.toArray().filter(function (n, i) {
            return typeof test === 'function' ? test.call(n, i, n) : matchesSelector(n, test);
        });
        return new JQ(list);
    }
    is(test) { return this.filter(test).length > 0; }
    index() {
        var node = this[0];
        if (!node || !node.parentNode) { return -1; }
        return node.parentNode.children.indexOf(node);
    }
    // Content arrives as nodes or jQuery sets; a string would be parsed as HTML by jQuery, and
    // the pages never do that, so it is refused here rather than guessed at.
    nodesOf(args) {
        var out = [];
        Array.prototype.forEach.call(args, function (a) {
            if (typeof a === 'string') { throw new Error('the test\'s jQuery stub does not parse HTML strings; the pages must build nodes'); }
            out = out.concat(toJQ(a));
        });
        return out;
    }
    append() {
        var nodes = this.nodesOf(arguments);
        var target = this[0];
        if (target) { nodes.forEach(function (n) { target.appendChild(n); }); }
        return this;
    }
    prepend() {
        var nodes = this.nodesOf(arguments);
        var target = this[0];
        if (target) {
            var first = target.firstChild;
            nodes.forEach(function (n) { target.insertBefore(n, first); });
        }
        return this;
    }
    empty() { this.each(function () { this.textContent = ''; }); return this; }
    remove() { this.each(function () { this.parentNode && this.parentNode.removeChild(this); }); return this; }
    after() {
        // jQuery's .after(node): inserts after the first match, as a following sibling.
        var nodes = this.nodesOf(arguments);
        var target = this[0];
        if (target && target.parentNode) {
            var parent = target.parentNode;
            var next = parent.childNodes[parent.childNodes.indexOf(target) + 1] || null;
            nodes.forEach(function (n) { parent.insertBefore(n, next); });
        }
        return this;
    }
    replaceWith() {
        var nodes = this.nodesOf(arguments);
        this.each(function () {
            var parent = this.parentNode;
            var self = this;
            nodes.forEach(function (n) { parent.insertBefore(n, self); });
            parent.removeChild(this);
        });
        return this;
    }
    text(value) {
        if (value === undefined) { return this.toArray().map(function (n) { return n.textContent; }).join(''); }
        this.each(function () { this.textContent = typeof value === 'function' ? value() : value; });
        return this;
    }
    val(value) {
        if (value === undefined) { return this[0] ? this[0].value : undefined; }
        this.each(function () { this.value = String(value); });
        return this;
    }
    attr(name, value) {
        if (name && typeof name === 'object') {
            var self = this;
            Object.keys(name).forEach(function (k) { self.attr(k, name[k]); });
            return this;
        }
        if (value === undefined) {
            var have = this[0] ? this[0].getAttribute(name) : null;
            return have === null ? undefined : have;
        }
        this.each(function () { this.setAttribute(name, value); });
        return this;
    }
    removeAttr(name) { this.each(function () { this.removeAttribute(name); }); return this; }
    prop(name, value) {
        if (name && typeof name === 'object') {
            var self = this;
            Object.keys(name).forEach(function (k) { self.prop(k, name[k]); });
            return this;
        }
        // jQuery tells a getter from a setter by the argument count: prop('disabled', undefined) sets.
        if (arguments.length < 2) { return this[0] ? this[0][name] : undefined; }
        this.each(function () { this[name] = value; });
        return this;
    }
    addClass(names) {
        this.each(function () { var el = this; String(names).split(/\s+/).filter(Boolean).forEach(function (n) { el.classList.add(n); }); });
        return this;
    }
    removeClass(names) {
        this.each(function () { var el = this; String(names).split(/\s+/).filter(Boolean).forEach(function (n) { el.classList.remove(n); }); });
        return this;
    }
    toggleClass(names, state) {
        this.each(function () { var el = this; String(names).split(/\s+/).filter(Boolean).forEach(function (n) { el.classList.toggle(n, state); }); });
        return this;
    }
    hasClass(name) { return this.toArray().some(function (n) { return n.classList.contains(name); }); }
    on(types, selector, fn) {
        if (typeof selector === 'function') { fn = selector; selector = null; }
        this.each(function () {
            var target = this;
            String(types).split(/\s+/).filter(Boolean).forEach(function (t) {
                var parts = t.split('.');
                listenersOf(target).push({ type: parts[0], ns: parts.slice(1).join('.'), selector: selector, fn: fn });
            });
        });
        return this;
    }
    off(types) {
        this.each(function () {
            var target = this;
            if (types === undefined) { listeners.delete(target); return; }
            var wanted = String(types).split(/\s+/).filter(Boolean).map(function (t) { return t.split('.'); });
            listeners.set(target, listenersOf(target).filter(function (l) {
                return !wanted.some(function (w) { return (!w[0] || w[0] === l.type) && (!w[1] || w[1] === l.ns); });
            }));
        });
        return this;
    }
    trigger(type, extra) {
        var name = String(type).split('.')[0];
        this.each(function () {
            // jQuery's trigger('focus') also moves focus, as the browser would.
            if (name === 'focus' && this.focus) { this.focus(); }
            dispatch(this, name, extra);
        });
        return this;
    }
    focus() { this.each(function () { if (this.focus) { this.focus(); } }); return this; }
    click() { return this.trigger('click'); }
}

// A method the stub lacks must fail the test, not return undefined and let the page limp on.
Object.setPrototypeOf(JQ.prototype, new Proxy(Object.prototype, {
    get: function (target, name, receiver) {
        if (typeof name === 'symbol' || name in target) { return Reflect.get(target, name, receiver); }
        // An index past the end (an empty match's [0]) is undefined, as in jQuery.
        if (name === 'then' || name === 'toJSON' || name === 'inspect' || /^\d+$/.test(name)) { return undefined; }
        throw new Error('the test\'s jQuery stub has no .' + name + '(); add it to tests/js/restcollector_page_harness.js');
    }
}));

function Deferred() {
    var state = 'pending';
    var args = [];
    var handlers = { done: [], fail: [], always: [] };
    var api = {
        // As jQuery's, both return the deferred (a page chains .promise() on the one it resolves at once).
        resolve: function () { settle('done', arguments); return api; },
        reject: function () { settle('fail', arguments); return api; },
        done: function (fn) { handlers.done.push(fn); flush(); return api; },
        fail: function (fn) { handlers.fail.push(fn); flush(); return api; },
        always: function (fn) { handlers.always.push(fn); flush(); return api; },
        then: function (ok, bad) {
            if (ok) { handlers.done.push(ok); }
            if (bad) { handlers.fail.push(bad); }
            flush();
            return api;
        },
        abort: function () {},
        promise: function () { return api; }
    };
    function settle(kind, values) {
        if (state !== 'pending') { return; }
        state = kind;
        args = Array.prototype.slice.call(values);
        flush();
    }
    function flush() {
        if (state === 'pending') { return; }
        ['done', 'fail', 'always'].forEach(function (kind) {
            var list = handlers[kind];
            handlers[kind] = [];
            if (kind !== 'always' && kind !== state) { return; }
            list.forEach(function (fn) { fn.apply(null, args); });
        });
    }
    return api;
}

function newContextValue(json) {
    return vm.runInContext('JSON.parse', context)(json);
}

function ajax(options) {
    var method = String(options.type || options.method || 'GET').toUpperCase();
    var url = String(options.url).split('?')[0];
    requests.push({ method: method, url: String(options.url),
        data: typeof options.data === 'string' ? options.data : null,
        headers: options.headers || {} });
    var deferred = Deferred();
    var xhr = { status: 0, responseJSON: undefined, responseText: '' };
    later(function () {
        if (method === 'GET' && url === prefsUrl) {
            if (config.prefs) {
                deferred.resolve(newContextValue(JSON.stringify({ entry: [{ content: { theme: config.prefs.theme } }] })), 'success', xhr);
            } else {
                xhr.status = 500;
                deferred.reject(xhr, 'error', 'Internal Server Error');
            }
        } else if (method === 'GET' && config.get_answers && (Object.prototype.hasOwnProperty.call(config.get_answers, String(options.url)) ||
                Object.prototype.hasOwnProperty.call(config.get_answers, url))) {
            // Another page endpoint the page reads (the Delete panel asks App management's): {status, json}.
            var key = Object.prototype.hasOwnProperty.call(config.get_answers, String(options.url)) ? String(options.url) : url;
            var other = config.get_answers[key];
            // A list is a run of answers to the first, second... GET of that URL; the last repeats.
            if (Array.isArray(other)) {
                answerCounts[key] = (answerCounts[key] || 0) + 1;
                other = other[Math.min(answerCounts[key], other.length) - 1];
            }
            xhr.status = other.status || 200;
            var answer = function () {
                if (xhr.status >= 400) {
                    xhr.responseJSON = other.json;
                    deferred.reject(xhr, 'error', 'error');
                } else {
                    deferred.resolve(newContextValue(JSON.stringify(other.json)), 'success', xhr);
                }
            };
            if (other.pending) {
                // Never answered: the page stays in its loading state.
            } else if (other.hold) {
                held.push(answer);   // answered when a {release: true} step says so
            } else {
                answer();
            }
        } else if (method === 'GET' && url === config.endpoint && config.details && options.data &&
                typeof options.data === 'object' && options.data.type) {
            xhr.status = 200;
            deferred.resolve(newContextValue(JSON.stringify(config.details)), 'success', xhr);
        } else if (method === 'GET' && url === config.endpoint) {
            if (config.later_status && modelGets) {
                // A Reload (or the reload after a save) that fails after the first load succeeded.
                modelGets += 1;
                xhr.status = config.later_status;
                deferred.reject(xhr, 'error', 'error');
            } else if (config.endpoint_status === 200) {
                xhr.status = 200;
                var following = config.later_models || [];
                var answer = modelGets && following.length ? following[Math.min(modelGets, following.length) - 1] : config.model;
                modelGets += 1;
                deferred.resolve(newContextValue(JSON.stringify(answer)), 'success', xhr);
            } else {
                xhr.status = config.endpoint_status;
                deferred.reject(xhr, 'error', 'error');
            }
        } else if (method === 'POST' && config.post_answers && Object.prototype.hasOwnProperty.call(config.post_answers, url)) {
            // The answer to a POST to this URL: {status, json} (a list is a run of answers; the last repeats).
            var given = config.post_answers[url];
            if (Array.isArray(given)) {
                answerCounts['POST ' + url] = (answerCounts['POST ' + url] || 0) + 1;
                given = given[Math.min(answerCounts['POST ' + url], given.length) - 1];
            }
            xhr.status = given.status || 200;
            if (given.pending) {
                // Never answered: the page stays waiting (a test of what it shows meanwhile).
            } else if (given.reject) {
                // A request that failed as jQuery reports it: {status, text} (a 200 whose body is not JSON, a timeout).
                xhr.status = given.reject.status;
                deferred.reject(xhr, given.reject.text || 'error', 'error');
            } else if (xhr.status >= 400) {
                xhr.responseJSON = given.json;
                deferred.reject(xhr, 'error', 'error');
            } else {
                deferred.resolve(newContextValue(JSON.stringify(given.json)), 'success', xhr);
            }
        } else if (method === 'POST' && url === config.endpoint && config.post_answer) {
            xhr.status = 200;
            deferred.resolve(newContextValue(JSON.stringify(config.post_answer)), 'success', xhr);
        } else {
            // Nothing is sent anywhere: an unexpected request is recorded and refused.
            xhr.status = 500;
            deferred.reject(xhr, 'error', 'the test harness answers only the preference and the page data');
        }
    }, 0);
    return deferred;
}

// The two exports use fetch (a Blob cannot come out of $.ajax). Like ajax, it records the request and
// refuses by default (HTTP 500); config.fetch is {status, headers, json, body}: the answer to give.
function fetchStub(url, init) {
    init = init || {};
    var method = String(init.method || 'GET').toUpperCase();
    requests.push({ method: method, url: String(url), data: typeof init.body === 'string' ? init.body : null,
        headers: init.headers || {} });
    var answer = config.fetch || { status: 500 };
    if (answer.network_error) { return Promise.reject(new TypeError('Failed to fetch')); }
    var headers = answer.headers || {};
    return Promise.resolve({
        ok: answer.status >= 200 && answer.status < 300,
        status: answer.status,
        headers: { get: function (name) { return Object.prototype.hasOwnProperty.call(headers, name) ? headers[name] : null; } },
        json: function () {
            return answer.json === undefined ? Promise.reject(new SyntaxError('no JSON')) : Promise.resolve(answer.json);
        },
        blob: function () { return Promise.resolve(new Blob([Buffer.from(answer.body || '', 'binary')])); }
    });
}

function $(arg) {
    if (typeof arg === 'function') { later(arg, 0); return undefined; }
    if (arg instanceof JQ) { return arg; }
    if (typeof arg === 'string') {
        if (arg.trim().charAt(0) === '<') { throw new Error('the test\'s jQuery stub does not parse HTML strings; the pages must build nodes'); }
        return new JQ(document.querySelectorAll(arg));
    }
    if (Array.isArray(arg)) { return new JQ(arg); }
    return new JQ([arg]);
}
$.each = function (obj, fn) {
    if (obj && typeof obj.length === 'number' && typeof obj !== 'function') {
        for (var i = 0; i < obj.length; i += 1) { if (fn.call(obj[i], i, obj[i]) === false) { break; } }
    } else {
        var keys = Object.keys(obj || {});
        for (var j = 0; j < keys.length; j += 1) { if (fn.call(obj[keys[j]], keys[j], obj[keys[j]]) === false) { break; } }
    }
    return obj;
};
$.grep = function (list, fn, invert) {
    return Array.prototype.filter.call(list, function (v, i) { return !!fn(v, i) !== !!invert; });
};
$.map = function (obj, fn) {
    var out = [];
    var add = function (v) {
        if (v === null || v === undefined) { return; }
        if (Array.isArray(v)) { out = out.concat(v); } else { out.push(v); }
    };
    if (obj && typeof obj.length === 'number') {
        for (var i = 0; i < obj.length; i += 1) { add(fn(obj[i], i)); }
    } else {
        Object.keys(obj || {}).forEach(function (k) { add(fn(obj[k], k)); });
    }
    return out;
};
$.inArray = function (value, list, from) { return Array.prototype.indexOf.call(list, value, from || 0); };
$.isArray = Array.isArray;
$.isEmptyObject = function (obj) { for (var k in obj) { return false; } return true; };
$.trim = function (text) { return text === null || text === undefined ? '' : String(text).trim(); };
$.extend = function (target) {
    var deep = false;
    var args = Array.prototype.slice.call(arguments);
    if (typeof args[0] === 'boolean') { deep = args.shift(); }
    target = args.shift() || {};
    args.forEach(function (src) {
        Object.keys(src || {}).forEach(function (k) {
            var v = src[k];
            if (deep && v && typeof v === 'object' && !Array.isArray(v)) { target[k] = $.extend(true, target[k] || {}, v); }
            else if (v !== undefined) { target[k] = v; }
        });
    });
    return target;
};
$.ajax = ajax;
$.Deferred = Deferred;
// $.when(a, b): done with each one's value once all are done; failed as soon as one fails.
$.when = function () {
    var list = Array.prototype.slice.call(arguments);
    var all = Deferred();
    var values = [];
    var left = list.length;
    if (!left) { all.resolve(); return all; }
    list.forEach(function (d, i) {
        d.done(function () {
            values[i] = arguments.length > 1 ? Array.prototype.slice.call(arguments) : arguments[0];
            left -= 1;
            if (!left) { all.resolve.apply(null, values); }
        }).fail(function () { all.reject.apply(null, arguments); });
    });
    return all;
};
// Same guard as the prototype: a static helper the stub lacks must fail loudly.
var jq = new Proxy($, {
    get: function (target, name, receiver) {
        if (typeof name === 'symbol' || name in target) { return Reflect.get(target, name, receiver); }
        throw new Error('the test\'s jQuery stub has no $.' + name + '(); add it to tests/js/restcollector_page_harness.js');
    }
});

// ---------------------------------------------------------------- AMD

var definitions = Object.create(null);
var modules = Object.create(null);

function fakeSplunkUtil() {
    return {
        make_url: function (path) { return '/en-US' + path; },
        getConfigValue: function (name) { return name === 'USERNAME' ? 'admin' : undefined; },
        getFormKey: function () { return 'form-key'; }
    };
}

function resolve(name, chain) {
    if (name in modules) { return modules[name]; }
    var def = definitions[name];
    if (!def) {
        var missing = new Error('module ' + name + ' is not defined');
        missing.requireModules = [name];
        throw missing;
    }
    if (chain.indexOf(name) >= 0) { throw new Error('circular module dependency: ' + chain.concat(name).join(' > ')); }
    var deps = def.deps.map(function (d) { return resolve(d, chain.concat(name)); });
    modules[name] = def.factory.apply(null, deps);
    return modules[name];
}

function define(name, deps, factory) {
    definitions[name] = { deps: deps, factory: factory };
}

function requireModules(deps, ok, fail) {
    later(function () {
        var values;
        try {
            values = deps.map(function (d) { return resolve(d, []); });
        } catch (err) {
            if (err && err.requireModules) {
                if (fail) { fail({ requireModules: err.requireModules }); } else { note(err); }
            } else {
                note(err);
            }
            return;
        }
        if (ok) { ok.apply(null, values); }
    }, 0);
}

modules.jquery = jq;
modules['splunk.util'] = fakeSplunkUtil();
modules['splunkjs/mvc/simplexml/ready!'] = {};

var prefsUrl = '/en-US/splunkd/__raw/servicesNS/admin/user-prefs/data/user-prefs/general';

// ---------------------------------------------------------------- window and run

var pageHash = config.hash || '';

var windowObject = {
    document: document,
    location: { search: config.search || '', pathname: '/en-US/app/restcollector/view', href: '',
        replace: function (url) { reloads.push(String(url)); } },
    history: { replaceState: function (state, title, url) {
        // The address changes and no hashchange fires, as in a browser.
        pageHash = String(url || '').indexOf('#') >= 0 ? String(url).slice(String(url).indexOf('#')) : '';
    } },
    navigator: { userAgent: 'restcollector-page-harness' },
    getComputedStyle: function (el) {
        return { backgroundColor: el === document.body ? config.background : 'rgba(0, 0, 0, 0)' };
    },
    confirm: function (text) { confirms.push(String(text)); return config.confirm_result !== false; },
    setTimeout: function (fn, delay) { return later(fn, delay); },
    clearTimeout: function (id) { cancelled.add(id); },
    // An interval is registered but never fired: a smoke run must end, and nothing the page
    // draws at load depends on one.
    setInterval: function () { seq += 1; return seq; },
    clearInterval: function (id) { cancelled.add(id); },
    fetch: fetchStub,
    URL: PageURL,
    Blob: PageBlob,
    TextEncoder: TextEncoder,
    console: { log: function () {}, warn: function () {}, error: function () {}, info: function () {}, debug: function () {} },
    require: requireModules,
    define: define,
    $: jq,
    jQuery: jq
};
if (config.system_dark !== undefined) {
    windowObject.matchMedia = function (query) {
        if (config.system_dark === 'throws' || query !== '(prefers-color-scheme: dark)') {
            throw new Error('matchMedia refused ' + query);
        }
        return { matches: config.system_dark };
    };
}
windowObject.window = windowObject;
windowObject.self = windowObject;
windowObject.define.amd = true;
// Absolute, as in a browser: the shared script reads links against it.
windowObject.location.href = 'http://splunk.test' + windowObject.location.pathname + windowObject.location.search;
// Setting location.hash changes the address and, when it is a change, fires hashchange later.
Object.defineProperty(windowObject.location, 'hash', {
    enumerable: true,
    get: function () { return pageHash; },
    set: function (value) {
        var next = String(value);
        if (next && next.charAt(0) !== '#') { next = '#' + next; }
        if (next === pageHash) { return; }
        pageHash = next;
        later(function () { dispatch(pageWindow, 'hashchange'); }, 0);
    }
});

var context = vm.createContext(windowObject);
// What the page's own `window` is: not the sandbox object, so a listener it adds to the window is found here.
var pageWindow = vm.runInContext('window', context);

// A promise callback runs as a microtask, after this script's synchronous part, and a rejection
// nobody handles reaches here as an uncaught exception. Both are noted, never lost.
// Before the harness is ready no callback has run, so the error is the harness's own (a config it
// cannot use): noting it would end the run with exit status 0, no result and no message.
var ready = false;
process.on('uncaughtException', function (err) {
    if (!ready) { giveUp(err); }
    note(err);
});
// Say what failed and stop. writeSync, so exit() cannot cut the message off.
function giveUp(err) {
    fs.writeSync(2, String(err && err.stack ? err.stack : err) + '\n');
    process.exit(1);
}

var root = document.createElement('div');
root.setAttribute('id', config.root_id);
root.textContent = config.loading_text;
document.body.appendChild(root);

// Splunk's own app bar, outside the page's root: links the page did not draw.
function addLink(spec, parent) {
    var a = document.createElement('a');
    a.setAttribute('href', spec.href);
    a.textContent = spec.text || spec.href;
    parent.appendChild(a);
    return a;
}
var appBar = document.createElement('nav');
appBar.setAttribute('id', 'appbar');
document.body.appendChild(appBar);
(config.nav_links || []).forEach(function (spec) { addLink(spec, appBar); });

function writeResult() {
    var roles = [];
    descendants(root, []).forEach(function (el) {
        if (el.hasAttribute('role')) { roles.push({ role: el.getAttribute('role'), text: el.textContent }); }
    });
    // Each button's text, title and disabled state: a disabled control must say why (UX S5).
    var buttons = descendants(root, []).filter(function (el) {
        return el.tagName.toLowerCase() === 'button';
    }).map(function (el) {
        return { text: el.textContent, title: el.getAttribute('title'), disabled: !!el.disabled };
    });
    var probes = {};
    (config.probe || []).forEach(function (selector) {
        probes[selector] = document.querySelectorAll(selector).map(function (el) {
            var attrs = {};
            el.attrs.forEach(function (value, name) { attrs[name] = value; });
            return { text: el.textContent, attrs: attrs, disabled: !!el.disabled, checked: !!el.checked,
                hidden: !!el.hidden, value: typeof el.value === 'string' ? el.value : null };
        });
    });
    fs.writeFileSync(resultPath, JSON.stringify({
        errors: errors,
        requests: requests,
        confirms: confirms,
        downloads: downloads,
        reloads: reloads,
        root_text: root.textContent,
        root_classes: root.classList.names(),
        roles: roles,
        buttons: buttons,
        probes: probes,
        active: document.activeElement ? {
            tag: document.activeElement.tagName.toLowerCase(),
            classes: document.activeElement.classList.names(),
            attrs: Array.from(document.activeElement.attrs.entries()).reduce(function (o, e) { o[e[0]] = e[1]; return o; }, {})
        } : null
    }));
}

config.scripts.forEach(function (file) {
    try {
        vm.runInContext(fs.readFileSync(file, 'utf8'), context, { filename: file });
    } catch (err) {
        note(err);
    }
});
drain();

// What the person does once the page has drawn. An action runs the page's own handlers; a
// failure is noted, never thrown, so the result still says what happened.
var lastHover = null;   // the element the last hover step pointed at
(config.steps || []).forEach(function (step) {
    try {
        if (step.key) {
            // A key press on whatever has focus; it bubbles to the document like the browser's.
            // A focused element a redraw has since removed no longer holds focus: the key goes to the body.
            var focused = document.activeElement;
            dispatch(focused && document.contains(focused) ? focused : document.body, 'keydown',
                { key: step.key, which: step.key === 'Escape' ? 27 : 0, shiftKey: !!step.shift, ctrlKey: !!step.ctrl });
            drain();
            return;
        }
        if (step.release) {
            held.splice(0).forEach(function (answer) { later(answer, 0); });
            drain();
            return;
        }
        if (step.leave || step.blur) {
            // The pointer leaves the page's content, or focus goes to nothing (the body).
            if (step.leave && lastHover) {
                dispatch(lastHover, 'mouseout', { relatedTarget: document.body });
                lastHover = null;
            }
            if (step.blur) {
                var was = document.activeElement;
                if (was && was !== document.body) { dispatch(was, 'focusout', { relatedTarget: null }); }
                document.body.focus();
            }
            drain();
            return;
        }
        if (step.hash !== undefined) {
            // The person (or Back) changes the address.
            windowObject.location.hash = step.hash;
            drain();
            return;
        }
        if (step.add_link) {
            // Splunk redraws its app bar, or draws a menu lazily: a link that was not there at load.
            addLink(step.add_link, appBar);
            drain();
            return;
        }
        if (step.at_document) {
            dispatch(document, step.at_document);
            drain();
            return;
        }
        var selector = step.mousedown || step.click || step.check || step.uncheck || step.fill || step.toggle
            || step.hover || step.focus;
        var target = document.querySelectorAll(selector)[step.nth || 0];
        if (!target) { throw new Error('step finds nothing for "' + selector + '"'); }
        if (step.check) { target.checked = true; dispatch(target, 'change'); }
        else if (step.uncheck) { target.checked = false; dispatch(target, 'change'); }
        else if (step.fill) {
            target.value = step.value;
            dispatch(target, 'input');
            if (step.change) { dispatch(target, 'change'); }
        }
        else if (step.mousedown) { dispatch(target, 'mousedown', { button: 0 }); }
        else if (step.hover) {
            // As the browser orders them: leave the old element (naming the new one), then enter.
            if (lastHover && lastHover !== target) { dispatch(lastHover, 'mouseout', { relatedTarget: target }); }
            lastHover = target;
            dispatch(target, 'mouseover', { relatedTarget: null });
        }
        else if (step.focus) {
            var current = document.activeElement;
            if (current && current !== document.body && current !== target) {
                dispatch(current, 'focusout', { relatedTarget: target });
            }
            target.focus();
            dispatch(target, 'focusin', { relatedTarget: null });
        }
        else if (step.toggle) {
            // A <details> opened or closed as the browser does it: the open attribute flips and
            // toggle (which does not bubble) fires on the element. Clicking its summary does not.
            if (target.hasAttribute('open')) { target.removeAttribute('open'); } else { target.setAttribute('open', ''); }
            target.open = target.hasAttribute('open');
            dispatch(target, 'toggle');
        }
        else {
            var clicked = dispatch(target, 'click');
            // A link to an address in the page goes there unless the page took the click.
            var href = target.getAttribute && target.getAttribute('href');
            if (!clicked.defaultPrevented && target.tagName.toLowerCase() === 'a' && href && href.charAt(0) === '#') {
                windowObject.location.hash = href;
            }
        }
    } catch (err) {
        note(err);
    }
    // drain: false leaves queued timers (a filter's pause) for the next step, as a quick person would.
    if (step.drain !== false) { drain(); }
});

// The result is written only once nothing is left to run. Microtasks (promise callbacks) run
// after each synchronous drain, so an error in one, or a timer one queued, would otherwise be
// missed. While a drain still runs something, an empty setImmediate keeps Node alive for one
// more turn: its microtasks run, and beforeExit fires again to drain what they queued.
process.on('beforeExit', function () {
    if (drain() > 0) {
        setImmediate(function () {});
        return;
    }
    // An exception that leaves this handler reaches uncaughtException, which keeps Node alive, so
    // beforeExit fires and throws again for ever: a probe selector the stub cannot parse is one.
    try {
        writeResult();
    } catch (err) {
        giveUp(err);
    }
});
ready = true;
