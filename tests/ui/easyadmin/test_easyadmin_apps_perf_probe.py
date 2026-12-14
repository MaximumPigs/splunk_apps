"""Opt-in timing probe for the App management filters on a large model.

Not an assertion test: it measures. Skipped unless EASYADMIN_PERF_PROBE=1:

    EASYADMIN_PERF_PROBE=1 PYTEST_ADDOPTS="-k perf_probe" splk test --ui easyadmin

It stubs the apps endpoint's list response with a few hundred apps and several
thousand objects built from the real response (nothing on the target changes),
times each filter keystroke to the next frame, times eight characters typed
30 ms apart until the page settles, and profiles which page functions the time
goes to. Results: build/reports/ui/easyadmin/probe-filter-perf.json.
"""

import collections
import json
import os
import urllib.parse

import pytest

APP = "easyadmin"
VIEW = "app_management"
ROOT = "#easyadmin-apps"
N_APPS = 300
N_OBJECTS = 5000


def _big(model):
    common = {t["id"] for t in model["types"] if t.get("common")}
    templates = [o for o in model["objects"] if o["type"] in common] or model["objects"]
    app_tmpl = next(a for a in model["apps"] if a.get("target") and not a.get("builtin"))
    apps = []
    for i in range(N_APPS):
        app = dict(app_tmpl)
        app.update(name="perfapp_%03d" % i, label="Perf app %03d" % i, builtin=False, target=True)
        apps.append(app)
    objects = []
    for i in range(N_OBJECTS):
        obj = json.loads(json.dumps(templates[i % len(templates)]))
        app = "perfapp_%03d" % (i % N_APPS)
        obj["name"] = "perf_obj_%05d" % i
        obj["owner"] = "perfuser_%02d" % (i % 50)   # 50 owners, for the Owner menu (item 185)
        obj["app"] = app
        obj["key"] = "%s|perf|%s|%s" % (obj["type"], app, obj["name"])
        if isinstance(obj.get("acl"), dict):
            obj["acl"]["app"] = app
        objects.append(obj)
    model = dict(model)
    model["apps"] = model["apps"] + apps
    model["objects"] = model["objects"] + objects
    return model


def _install_stub(page):
    def handle(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        response = route.fetch()
        route.fulfill(response=response, body=json.dumps(_big(response.json())),
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/apps?**", handle)


# The page under test may delay a filter's render (a pause in typing). The
# grid then names the filter it was drawn with in data-filter / data-app-filter;
# "settled" waits for that. Code without the attribute settles at once.
SETTLED = """
  const frame = () => new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)));
  const settled = async (attr, text) => {
    for (;;) {
      await frame();
      const wrap = document.querySelector('#easyadmin-apps .ea-grid-wrap');
      if (!wrap || !wrap.hasAttribute(attr) || wrap.getAttribute(attr) === text) { return; }
    }
  };
"""

SEQ = """async ([selector, attr, texts]) => {
  const out = [];""" + SETTLED + """
  for (const text of texts) {
    const input = document.querySelector(selector);
    input.focus();
    const t0 = performance.now();
    input.value = text;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    const handler = performance.now() - t0;
    await settled(attr, text);
    out.push({text, handler_ms: Math.round(handler), to_settled_ms: Math.round(performance.now() - t0),
      rows: document.querySelectorAll('#easyadmin-apps .ea-object').length,
      boxes: document.querySelectorAll('#easyadmin-apps .ea-app').length,
      nodes: document.querySelectorAll('#easyadmin-apps *').length});
  }
  return out;
}"""

# A menu changed (Owner or Sharing): to the next frame after the grid names the choice it was drawn with.
CHOOSE = """async ([selector, attr, values]) => {
  const out = [];""" + SETTLED + """
  for (const value of values) {
    const menu = document.querySelector(selector);
    menu.focus();
    const t0 = performance.now();
    menu.value = value;
    menu.dispatchEvent(new Event('change', {bubbles: true}));
    const handler = performance.now() - t0;
    await settled(attr, value);
    out.push({value, handler_ms: Math.round(handler), to_settled_ms: Math.round(performance.now() - t0),
      rows: document.querySelectorAll('#easyadmin-apps .ea-object').length,
      boxes: document.querySelectorAll('#easyadmin-apps .ea-app').length});
  }
  return out;
}"""

TYPE = """async ([selector, attr, word, gap]) => {""" + SETTLED + """
  document.querySelector(selector).focus();
  const t0 = performance.now();
  for (let i = 1; i <= word.length; i++) {
    // Re-query: a render replaces the field, as real typing finds the new one focused.
    const input = document.activeElement;
    input.value = word.slice(0, i);
    input.dispatchEvent(new Event('input', {bubbles: true}));
    await new Promise(r => setTimeout(r, gap));
  }
  await settled(attr, word);
  return Math.round(performance.now() - t0);
}"""

NAMES = ["render", "renderGrid", "renderApp", "renderObject", "renderMovingOut", "renderGhost", "icon", "objectsByApp",
         "hiddenStagedByApp", "visibleApps", "snapshot", "restore", "renderFilterResults", "buildIcon", "flushFilters",
         "renderToolbar", "renderTypeMenu", "renderLegend",
         "renderSelectionBar", "buildPanel", "announce", "el", "matches", "appList", "splunkIsDark", "renderMessages",
         "renderTabs", "plural", "aclOf", "changeParts", "appMatches", "focus", "empty", "cleanData"]


def _profile(cdp, action):
    cdp.send("Profiler.enable")
    cdp.send("Profiler.setSamplingInterval", {"interval": 100})
    cdp.send("Profiler.start")
    action()
    profile = cdp.send("Profiler.stop")["profile"]
    nodes = {n["id"]: n for n in profile["nodes"]}
    parents = {}
    for n in profile["nodes"]:
        for c in n.get("children", []):
            parents[c] = n["id"]
    incl = collections.Counter()
    selfc = collections.Counter()
    for sample, delta in zip(profile["samples"], profile["timeDeltas"]):
        f = nodes[sample]["callFrame"]
        selfc[f["functionName"] or "(anon)"] += delta
        seen = set()
        nid = sample
        while nid is not None:
            name = nodes[nid]["callFrame"]["functionName"]
            if name in NAMES and name not in seen:
                incl[name] += delta
                seen.add(name)
            nid = parents.get(nid)
    return {"inclusive_ms": [(k, round(v / 1000)) for k, v in incl.most_common()],
            "self_top_ms": [(k, round(v / 1000)) for k, v in selfc.most_common(12)]}


@pytest.mark.skipif(os.environ.get("EASYADMIN_PERF_PROBE") != "1",
                    reason="timing probe; set EASYADMIN_PERF_PROBE=1 to run it")
def test_filter_perf_probe(open_view, page, artifacts):
    _install_stub(page)
    page.set_default_timeout(120000)
    t = open_view(APP, VIEW, ready=ROOT + " .ea-grid")
    out = {"apps": N_APPS, "objects": N_OBJECTS}
    obj_seq = ["p", "pe", "perf", "perf_obj_0", "perf_obj_00", "perf_obj_001", "perf_obj_0012", ""]
    app_seq = ["p", "perf", "perfapp_0", "perfapp_00", "perfapp_001", ""]
    out["object_filter"] = t.evaluate(SEQ, [ROOT + " .ea-filter", "data-filter", obj_seq])
    out["app_filter"] = t.evaluate(SEQ, [ROOT + " .ea-app-filter", "data-app-filter", app_seq])
    out["owner_filter"] = t.evaluate(CHOOSE, [ROOT + " .ea-owner-filter", "data-owner-filter",
                                              ["user:perfuser_07", "user:perfuser_08", "missing", "any"]])
    out["sharing_filter"] = t.evaluate(CHOOSE, [ROOT + " .ea-sharing-filter", "data-sharing-filter",
                                                ["user", "app", "global", "any"]])
    out["typed_perf_obj_gap30_ms"] = t.evaluate(TYPE, [ROOT + " .ea-filter", "data-filter", "perf_obj", 30])
    t.evaluate(SEQ, [ROOT + " .ea-filter", "data-filter", [""]])
    cdp = t.context.new_cdp_session(t)
    out["profile_one_char"] = _profile(cdp, lambda: t.evaluate(SEQ, [ROOT + " .ea-filter", "data-filter", ["p"]]))
    out["profile_clear"] = _profile(cdp, lambda: t.evaluate(SEQ, [ROOT + " .ea-filter", "data-filter", [""]]))
    path = os.path.join(artifacts, "probe-filter-perf.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=1)


N_APPS_LOAD = 300
N_OBJECTS_LOAD = 20000

LOAD_HOOKS = """
  window.__t = {};
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    if (String(url).indexOf('easyadmin/apps') >= 0 && method === 'GET') {
      window.__t.request = performance.now();
      this.addEventListener('load', () => { window.__t.response = performance.now(); });
    }
    return open.apply(this, arguments);
  };
  new MutationObserver(() => {
    if (!window.__t.grid && document.querySelector('#easyadmin-apps .ea-grid')) {
      window.__t.grid = performance.now();
      requestAnimationFrame(() => setTimeout(() => { window.__t.painted = performance.now(); }, 0));
    }
  }).observe(document, {subtree: true, childList: true});
  try {
    new PerformanceObserver(list => {
      for (const e of list.getEntries()) {
        (window.__t.long = window.__t.long || []).push([Math.round(e.startTime), Math.round(e.duration)]);
      }
    }).observe({type: 'longtask', buffered: true});
  } catch (e) {}
"""


def _stub_to(page, apps, objects, seen):
    """Stub the model up to ``apps`` and ``objects``: real objects are spread over the stub apps,
    and copies of them make up the rest. ``seen`` gets the real request's time and size."""
    import time

    def handle(route):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        if route.request.method != "GET" or "name" in query:
            route.continue_()
            return
        started = time.time()
        response = route.fetch()
        document = response.json()
        seen["server_s"] = round(time.time() - started, 2)
        seen["real_objects"] = len(document["objects"])
        seen["server_ms_field"] = document.get("server_ms")
        body = json.dumps(_to_scale(document, apps, objects))
        seen["bytes"] = len(body)
        route.fulfill(response=response, body=body,
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/apps?**", handle)


def _to_scale(model, n_apps, n_objects):
    global N_APPS, N_OBJECTS
    saved = (N_APPS, N_OBJECTS)
    N_APPS, N_OBJECTS = n_apps, max(n_objects - len(model["objects"]), 0)
    try:
        return _big(model)
    finally:
        N_APPS, N_OBJECTS = saved


@pytest.mark.skipif(os.environ.get("EASYADMIN_PERF_PROBE") != "1",
                    reason="timing probe; set EASYADMIN_PERF_PROBE=1 to run it")
def test_load_perf_probe(open_view, page, artifacts):
    """Times the first load at 300 apps and 20,000 objects, from navigation start to the first paint.

    The apps are stubbed (creating one needs a restart); the objects are the target's own plus
    copies up to the total. Results: build/reports/ui/easyadmin/probe-load-perf.json.
    """
    seen = {}
    _stub_to(page, N_APPS_LOAD, N_OBJECTS_LOAD, seen)
    page.add_init_script(LOAD_HOOKS)
    cdp = page.context.new_cdp_session(page)
    out = {"apps": N_APPS_LOAD, "objects": N_OBJECTS_LOAD}
    out["profile"] = _profile(cdp, lambda: open_view(APP, VIEW, ready=READY))
    page.wait_for_timeout(500)
    out["timing_ms"] = page.evaluate("""() => { const t = window.__t; const r = {};
        for (const k of ['request', 'response', 'grid', 'painted']) { r[k] = Math.round(t[k]); }
        r.long_tasks = (t.long || []).filter(x => x[1] > 200); return r; }""")
    out["server"] = seen
    out["rows"] = page.locator(ROOT + " .ea-object").count()
    path = os.path.join(os.environ.get("EASYADMIN_PERF_OUT", artifacts), "probe-load-perf.json")
    with open(path, "w") as handle:
        json.dump(out, handle, indent=2)
    print(json.dumps({k: v for k, v in out.items() if k != "profile"}))


TICKS = """async (indexes) => {
  const frame = () => new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)));
  const out = [];
  for (const i of indexes) {
    const tick = document.querySelectorAll('#easyadmin-apps .ea-select')[i];
    const t0 = performance.now();
    tick.click();
    const handler = performance.now() - t0;
    await frame();
    const bar = document.querySelector('#easyadmin-apps .ea-selection strong');
    out.push({tick: i, handler_ms: Math.round(handler), to_paint_ms: Math.round(performance.now() - t0),
      bar: bar ? bar.textContent : null});
  }
  return out;
}"""

SELECT_ALL = """async () => {
  const frame = () => new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)));
  const box = document.querySelector('#easyadmin-apps .ea-select-app');
  const t0 = performance.now();
  box.click();
  const handler = performance.now() - t0;
  await frame();
  const bar = document.querySelector('#easyadmin-apps .ea-selection strong');
  return {handler_ms: Math.round(handler), to_paint_ms: Math.round(performance.now() - t0),
    bar: bar ? bar.textContent : null};
}"""


@pytest.mark.skipif(os.environ.get("EASYADMIN_PERF_PROBE") != "1",
                    reason="timing probe; set EASYADMIN_PERF_PROBE=1 to run it")
@pytest.mark.parametrize("objects", [5000, 20000])
def test_tick_perf_probe(open_view, page, artifacts, objects):
    """Times four ticks and one app's select-all on a large model, each to the next frame.

    Same stub as the other probes (300 apps, the target's own objects plus copies up to
    ``objects``). Results: build/reports/ui/easyadmin/probe-tick-perf-<objects>.json.
    """
    seen = {}
    _stub_to(page, N_APPS_LOAD, objects, seen)
    page.set_default_timeout(120000)
    t = open_view(APP, VIEW, ready=ROOT + " .ea-grid")
    out = {"apps": N_APPS_LOAD, "objects": objects, "rows": t.locator(ROOT + " .ea-object").count()}
    out["ticks"] = t.evaluate(TICKS, [i * 7 for i in range(4)])
    out["select_all"] = t.evaluate(SELECT_ALL)
    path = os.path.join(artifacts, "probe-tick-perf-%d.json" % objects)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=1)
    print(json.dumps(out))
