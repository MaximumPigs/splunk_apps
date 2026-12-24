/*
 * Calls the pure helpers in easyadmin_common.js and reports what they return: dev tooling,
 * never packaged. The harness next to it loads whole pages; this one loads only the shared
 * script, with the least stand-in that lets its factory run, so a helper can be checked
 * against its Python twin in milliseconds.
 *
 * Usage: node easyadmin_helpers_runner.js <common.js> <config.json> <result.json>
 *   config:  cases, a list of {fn, args, search, media}. ``search`` is the page's query string.
 *            ``media`` (optional) defines window.matchMedia: "throws" makes it throw, any other value is
 *            the ``matches`` it answers for (prefers-color-scheme: dark), and it throws on every other
 *            query. Absent, there is no window.matchMedia.
 *   result:  results, one per case, each {value} or {error}. It goes to a file, not stdout.
 *
 * Strings cross as JSON, so a lone surrogate arrives as the JavaScript string the page would
 * hold. Plain ES2015 and built-in modules only, so it runs on Node 18 or later.
 */
'use strict';

var fs = require('fs');
var vm = require('vm');

var common = process.argv[2];
var config = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));

var location = { search: '', href: 'http://h/en-US/app/easyadmin/role_management?theme=dark' };
var factory = null;
var sandbox = {
    window: { location: location },
    TextEncoder: TextEncoder,
    URL: URL,
    define: function (name, deps, body) { factory = { name: name, deps: deps, body: body }; }
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(common, 'utf8'), sandbox, { filename: common });
if (!factory || factory.name !== 'easyadmin_common') {
    throw new Error('easyadmin_common.js did not define the module "easyadmin_common"');
}

// jQuery and splunk.util are only touched by the helpers the cases do not call (the DOM ones,
// and the preference URL, built once at load).
var stubs = {
    jquery: function () { throw new Error('this runner has no jQuery'); },
    'splunk.util': {
        make_url: function (path) { return '/en-US' + path; },
        getConfigValue: function () { return 'admin'; }
    }
};
stubs.jquery.map = function (list, fn) { return list.map(function (item) { return fn(item); }); };
var api = factory.body(stubs.jquery, stubs['splunk.util']);

var results = config.cases.map(function (one) {
    location.search = one.search || '';
    delete sandbox.window.matchMedia;
    if (one.media !== undefined) {
        sandbox.window.matchMedia = function (query) {
            if (one.media === 'throws' || query !== '(prefers-color-scheme: dark)') {
                throw new Error('matchMedia refused ' + query);
            }
            return { matches: one.media };
        };
    }
    try {
        var target = api[one.fn];
        return { value: typeof target === 'function' ? target.apply(null, one.args || []) : target };
    } catch (err) {
        return { error: String(err && err.stack ? err.stack : err) };
    }
});
fs.writeFileSync(process.argv[4], JSON.stringify({ results: results }));
