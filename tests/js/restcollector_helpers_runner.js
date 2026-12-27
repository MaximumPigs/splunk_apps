/*
 * Calls the pure helpers in restcollector_common.js and reports what they return: dev tooling,
 * never packaged. restcollector_page_harness.js loads whole pages; this loads only the shared
 * script, with the least stand-in that lets its factory run.
 *
 * Usage: node restcollector_helpers_runner.js <common.js> <config.json> <result.json>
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

var location = { search: '', href: 'http://h/en-US/app/restcollector/inputs?theme=dark' };
var factory = null;
var sandbox = {
    window: { location: location },
    URL: URL,
    define: function (name, deps, body) { factory = { name: name, deps: deps, body: body }; }
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(common, 'utf8'), sandbox, { filename: common });
if (!factory || factory.name !== 'restcollector_common') {
    throw new Error('restcollector_common.js did not define the module "restcollector_common"');
}

// jQuery is only touched by the helpers the cases do not call (the DOM ones); splunk.util also
// builds the preference URL and the app's own path, once at load.
var stubs = {
    jquery: function () { throw new Error('this runner has no jQuery'); },
    'splunk.util': {
        make_url: function (path) { return '/en-US' + path; },
        getConfigValue: function () { return 'admin'; }
    }
};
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
