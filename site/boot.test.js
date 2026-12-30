// Boot-path smoke test for site/app.js (#120). The unit tests in app.test.js
// cover individual helpers, but under Node app.js exports them and returns
// instead of booting the page — so the load() → readUrl() → render() chain
// that the browser runs was executed by no check at all, and a client-side
// regression could leave the public leaderboard blank while CI stayed green.
//
// This file runs app.js the way a browser does (fresh realm, no `module`) in a
// stub DOM just real enough for the boot path, against the index built by the
// repo's own scripts/build-index.py — the same command CI runs — so both a
// render regression and a data-shape change that breaks rendering fail here.
//
//   node --test site/*.test.js
//
// Needs python3 in addition to Node (CONTRIBUTING.md; build-index.sh already
// requires it). No other dependencies.
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.join(__dirname, "..");
const APP = fs.readFileSync(path.join(__dirname, "app.js"), "utf8");

let cached;
function index() {
  if (cached) return cached;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "benchmarks-boot-"));
  const out = path.join(dir, "index.json");
  try {
    const run = spawnSync("python3", [path.join(ROOT, "scripts", "build-index.py"), path.join(ROOT, "data"), out], { encoding: "utf8" });
    if (run.error) throw new Error(`python3 is required to build the test index (see CONTRIBUTING.md): ${run.error.message}`);
    if (run.status !== 0) throw new Error(`scripts/build-index.py failed:\n${run.stderr}`);
    cached = JSON.parse(fs.readFileSync(out, "utf8"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  return cached;
}

// A DOM just real enough for the boot path: every getElementById/#id target
// app.js touches, recording innerHTML, appended <option>s and event listeners,
// so tests can read what rendered and fire what a visitor would.
// querySelectorAll builds its nodes from the opening tags in innerHTML.
function nodes(html, selector) {
  const [tag, cls] = selector.split(".");
  return [...html.matchAll(new RegExp(`<${tag}\\b([^>]*)>`, "g"))]
    .filter(([, attrs]) => !cls || new RegExp(`class="(?:[^"]* )?${cls}[ "]`).test(attrs))
    .map(([, attrs]) => {
      const dataset = Object.fromEntries([...attrs.matchAll(/data-([a-z]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
      return { dataset, listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; } };
    });
}

function page() {
  const els = new Map();
  const el = (id) => {
    let e = els.get(id);
    if (!e) {
      e = { id, hidden: false, innerHTML: "", textContent: "", value: "", checked: false, dataset: {}, children: [],
        appendChild(c) { this.children.push(c); }, listeners: {}, found: {},
        addEventListener(type, fn) { this.listeners[type] = fn; }, removeEventListener() {},
        querySelectorAll(selector) { return (this.found[selector] = nodes(this.innerHTML, selector)); },
        querySelector: () => null, scrollIntoView() {} };
      els.set(id, e);
    }
    return e;
  };
  el("banner").hidden = true;   // <div id="banner" hidden> in index.html
  return {
    els,
    document: {
      getElementById: (id) => el(id),
      querySelector: (sel) => el(sel.replace(/^#/, "")),
      createElement: () => ({ value: "", textContent: "" }),
    },
  };
}

// Run app.js the way a browser does and let the boot promise chain drain.
// `search` is the page's query string; { fail: true } makes every fetch 404 so
// the .catch path runs and { data } serves another index in place of the built
// one. Returns the rendered elements and any console.error.
async function boot(search = "", { fail = false, data } = {}) {
  const idx = data || index();
  const { document } = page();
  const errors = [];
  const state = { url: "", stored: {} };
  const sandbox = {
    document,
    console: { error: (...a) => errors.push(a), log: () => {}, warn: () => {} },
    fetch: () => Promise.resolve(fail ? { ok: false } : { ok: true, json: () => Promise.resolve(idx) }),
    location: { search, href: `https://hivecommons.dev/benchmarks/${search}` },
    history: { replaceState: (_s, _t, url) => { state.url = String(url); } },
    localStorage: { getItem: () => null, setItem: (k, v) => { state.stored[k] = v; } },
    URL, URLSearchParams,
  };
  document.getElementById("f-role").value = "author";   // index.html's default selection
  // Absolute filename, so the code run in the vm realm resolves to the real
  // site/app.js and Node's test coverage counts it (a bare "app.js" is
  // reported as a separate file and left out of the floor in CI, #142).
  vm.runInNewContext(APP, sandbox, { filename: path.join(__dirname, "app.js") });
  await new Promise((r) => setImmediate(r));
  const param = (name) => new URL(state.url).searchParams.get(name);
  return { el: (id) => document.getElementById(id), errors, state, param };
}

// What the default view (author role, synthetic excluded) holds, derived from
// the index itself so the test stays true whatever the data does.
// METHODOLOGY.md §1 (#144): the leaderboard ranks only the four canonical
// task kinds — issue-fix, ci-repair, pr-review, dependency-update — and
// issue-fix only with a size bucket (index cells carry task.size.bucket for
// issue-fix records). Everything else is stored but not ranked, so this
// mirrors the rule app.js applies and counts what it keeps out.
const RANKED_KINDS = new Set(["issue-fix", "ci-repair", "pr-review", "dependency-update"]);
const rankable = (c) => RANKED_KINDS.has(c.kind) && (c.kind !== "issue-fix" || c.size);

function defaultView(idx) {
  const label = (c) => `${c.vendor || "?"} / ${c.canonical === "auto" ? "runtime auto-select" : c.canonical}`;
  const models = new Map();       // label -> {n, opened} over rankable cells
  const authored = new Map();     // label -> n over every authored cell with a model
  let unrankedN = 0;
  for (const c of idx.cells) {
    if (c.synthetic || c.role !== "author") continue;
    if (!rankable(c)) unrankedN += c.n || 0;
    if (!c.canonical) continue;
    const a = authored.get(label(c)) || { n: 0 };
    a.n += c.n; authored.set(label(c), a);
    if (!rankable(c)) continue;
    const g = models.get(label(c)) || { n: 0, opened: 0, retries: 0 };
    g.n += c.n; g.opened += c.opened; g.retries += c.retries || 0; models.set(label(c), g);
  }
  // Models whose authored records are all stored-but-not-ranked: none of
  // them may reach the default leaderboard.
  const unrankedOnly = [...authored.entries()].filter(([l]) => !models.has(l)).sort((a, b) => b[1].n - a[1].n);
  return { models, unrankedOnly, unrankedN };
}

test("boot: the page renders from the index the pipeline builds", async () => {
  const idx = index();
  const { el, errors } = await boot();
  assert.deepEqual(errors, [], "the boot path logged console.error output");
  assert.match(el("meta").textContent, /^last updated /);
  assert.equal(el("banner").hidden, true, "no banner with real records present");

  for (const id of ["stats", "charts", "by-model", "by-harness", "by-runtime", "by-hive", "compare"]) {
    assert.ok(el(id).innerHTML.length > 0, `#${id} rendered nothing`);
    assert.ok(!el(id).innerHTML.includes("no records match"), `#${id} found no records`);
  }

  // The leaderboard row the visitor looks for: the biggest model by records.
  const { models, unrankedOnly, unrankedN } = defaultView(idx);
  const top = [...models.entries()].sort((a, b) => b[1].n - a[1].n)[0];
  assert.ok(top, "the index has author cells with a model");
  assert.ok(el("by-model").innerHTML.includes(top[0]), `by-model is missing its biggest row (${top[0]})`);
  if (top[1].opened >= 10) assert.ok(el("charts").innerHTML.includes("<svg"), "charts rendered no SVG");

  // #134: retries is a decided secondary metric (decision 2 in #3), so the
  // leaderboard must show it, not only aggregate it.
  assert.ok(el("by-model").innerHTML.includes(">retries / rec</th>"), "by-model has no retries column");
  assert.ok(el("by-model").innerHTML.includes(`<td class="num">${(top[1].retries / top[1].n).toFixed(2)}</td>`),
    "the biggest model's retries per record is not shown");

  // #144: records METHODOLOGY.md §1 keeps stored but not ranked never reach
  // the default leaderboard, and the page says how many there are so the
  // thinner table is explained.
  const ghost = unrankedOnly[0];
  if (ghost) assert.ok(!el("by-model").innerHTML.includes(`${ghost[0]}</button>`),
    `by-model ranked ${ghost[0]}, whose authored records are all stored but not ranked`);
  if (unrankedN > 0) {
    assert.ok(el("stats").innerHTML.includes("stored but not ranked"), "the stats strip does not say how many records are stored but not ranked");
    assert.ok(el("stats").innerHTML.includes(unrankedN.toLocaleString()), "the stored-but-not-ranked count is wrong");
  }

  // #187: the stats strip applies the same minimum-n gates as the table cells.
  // Pin the gate itself: the tile value must follow the aggregate, not just carry the label.
  const app = require("./app.js");
  const total = app.aggregate(app.rankedView(app.applyFilter(idx.cells, { role: "author" })), () => "all")[0];
  const statTile = (label) => {
    const m = el("stats").innerHTML.match(new RegExp(`<b>([^<]*)</b><span>(?:(?!</span>).)*?${label}`));
    assert.ok(m, `no stats tile labelled ${label}`);
    return m[1];
  };
  const costTile = statTile("cost per merged PR");
  if (total.cost_merged >= app.MIN_N_COST && total.costPerMerged != null) assert.match(costTile, /^\$\d/, "cost per merged PR is hidden above its minimum n");
  else assert.equal(costTile, "insufficient data", `cost per merged PR is shown with only ${total.cost_merged} merged PRs with cost`);
  const mergeTile = statTile("merged \\(");
  if (total.opened >= app.MIN_N) assert.match(mergeTile, /^\d+%$/, "merge rate is hidden above its minimum n");
  else assert.equal(mergeTile, "insufficient data", `merge rate is shown with only ${total.opened} opened PRs`);
  const ciTile = statTile("CI green first try");
  if (total.ci_n >= app.MIN_N) assert.match(ciTile, /^\d+%$/, "CI green first try is hidden above its minimum n");
  else assert.equal(ciTile, "insufficient data", `CI green first try is shown with only ${total.ci_n} records with CI`);

  // Filters were filled and the meta line carries the index's own numbers.
  assert.ok(el("f-harness").children.length > 0, "the harness filter has no options");
  assert.ok(el("cost-basis").innerHTML.includes("Records by basis"), "the cost-basis section is empty");

  // A hive row: renderHives drops synthetic hives, so require a real one.
  const realHive = idx.hives.find((h) => !h.synthetic);
  if (realHive) assert.ok(el("by-hive").innerHTML.includes(realHive.hive_id), "by-hive is missing a real hive");
});

test("boot: drill-down, split-by-runtime and compare render from the URL", async () => {
  const idx = index();
  const { models } = defaultView(idx);
  const ranked = [...models.entries()].sort((a, b) => b[1].n - a[1].n);
  const ids = ranked.slice(0, 2).map(([label]) => label);   // "vendor / canonical" → id is "vendor/canonical"
  assert.ok(ids.length === 2, "the index has two models to compare");
  const [a, b] = ids.map((label) => label.replace(" / ", "/"));

  const { el, errors } = await boot(`?model=${encodeURIComponent(a)}&a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}&split=runtime`);
  assert.deepEqual(errors, [], "the boot path logged console.error output");

  assert.equal(el("drill").hidden, false, "the drill-down section stayed hidden");
  assert.match(el("drill").innerHTML, /drill-down/);
  assert.match(el("drill").innerHTML, /Merge rate by month/);
  assert.match(el("drill").innerHTML, /id="dd-kind"/, "no by-task-kind breakdown");

  assert.match(el("by-model").innerHTML, /class="sub"/, "split=runtime rendered no per-runtime sub-rows");
  assert.match(el("compare").innerHTML, /B − A/, "the compare table did not render");
});

// The by-model rows' last cell (retries / rec), top to bottom.
const retriesColumn = (html) => [...html.matchAll(/<td class="num">([^<]*)<\/td><\/tr>/g)].map((m) => Number(m[1]));

test("boot: sorting, drill-down, compare, filters and split update the page and the URL", async () => {
  const { el, param, state, errors } = await boot();
  const click = (id, selector, match) => {
    const node = el(id).found[selector].find(match);
    assert.ok(node, `no ${selector} to click in #${id}`);
    node.listeners.click();
    return node;
  };

  const before = retriesColumn(el("by-model").innerHTML);
  const ascending = [...before].sort((a, b) => a - b);
  click("by-model", "th", (th) => th.dataset.col === "retries");
  assert.deepEqual(retriesColumn(el("by-model").innerHTML), ascending, "rows are not sorted by retries");
  assert.equal(param("sort_model"), "retries");

  // A chart row opens its drill-down, by mouse or keyboard, and toggles it shut.
  const row = click("charts", "g.row", () => true);
  const { id } = row.dataset;
  assert.equal(param("model"), id);
  assert.equal(el("drill").hidden, false);
  let prevented = false;
  el("charts").found["g.row"].find((g) => g.dataset.id === id).listeners.keydown({ key: "Enter", preventDefault: () => { prevented = true; } });
  assert.ok(prevented, "Enter on a chart row must not also scroll the page");
  assert.equal(el("drill").hidden, true);
  assert.equal(param("model"), null);

  // A leaderboard name button does the same, and the close button closes it.
  const pick = click("by-model", "button.pick", () => true);
  assert.equal(param("model"), pick.dataset.id);
  el("drill-close").listeners.click();
  assert.equal(el("drill").hidden, true);
  assert.equal(param("model"), null);

  el("cmp-a").listeners.change({ target: { value: id } });
  assert.equal(param("a"), id);

  el("f-role").value = "";
  el("filters").listeners.input();
  assert.equal(param("role"), "both", "an empty role must be spelled out, or reload falls back to the default");
  el("f-role").value = "author";
  el("filters").listeners.input();
  assert.equal(param("role"), null, "the default role stays out of the URL");

  el("f-split").checked = true;
  el("f-split").listeners.change();
  assert.equal(param("split"), "runtime");
  assert.deepEqual(Object.values(state.stored), ["runtime"], "the split choice was not remembered");
  assert.match(el("by-model").innerHTML, /class="sub"/);

  assert.deepEqual(errors, []);
});

test("boot: a shared link to a model with no records says so and can be closed", async () => {
  const { el, param, errors } = await boot("?model=nobody%2Fno-such-model");
  assert.deepEqual(errors, []);
  assert.equal(el("drill").hidden, false);
  assert.match(el("drill").innerHTML, /no records for this model under the current filters/);

  el("drill-close").listeners.click();
  assert.equal(el("drill").hidden, true);
  assert.equal(param("model"), null);
});

test("boot: the harness filter and the harness drill-down keep separate URL parameters", async () => {
  const harness = index().cells.find((c) => !c.synthetic && c.role === "author" && c.harness).harness;

  const filtered = await boot(`?harness=${encodeURIComponent(harness)}`);
  filtered.el("filters").listeners.input();
  assert.equal(filtered.param("harness"), harness, "the harness filter was dropped from the URL");
  assert.equal(filtered.el("drill").hidden, true, "a filter must not open the drill-down");

  const drilled = await boot(`?drill_harness=${encodeURIComponent(harness)}`);
  assert.equal(drilled.el("drill").hidden, false, "the shared harness drill-down did not open");
  assert.equal(drilled.el("f-harness").value, "", "the drill-down must not set the filter");
  drilled.el("filters").listeners.input();
  assert.equal(drilled.param("drill_harness"), harness);
  assert.equal(drilled.param("harness"), null);
  assert.deepEqual([...filtered.errors, ...drilled.errors], []);
});

// #187: below the minimums the stats strip shows "insufficient data" rather than
// a rate or cost built from a handful of PRs; at the minimums it shows the figure.
test("boot: the stats strip gates merge rate and cost per merged PR on minimum n", async () => {
  const tile = (el, label) => el("stats").innerHTML.match(new RegExp(`<b>([^<]*)</b><span>(?:(?!</span>).)*?${label}`))[1];
  const cell = (opened, costMerged) => ({
    ...index().cells.find((c) => c.role === "author" && !c.synthetic && c.canonical && rankable(c)),
    n: opened, opened, merged: opened, cost_merged: costMerged, cost_merged_usd: costMerged * 2,
    ci_n: opened, ci_green: Math.floor(opened / 2),
  });
  const base = index();
  const thin = await boot("", { data: { ...base, cells: [cell(3, 5)] } });
  assert.equal(tile(thin.el, "cost per merged PR"), "insufficient data", "cost per merged PR shown below the minimum n");
  assert.equal(tile(thin.el, "merged \\("), "insufficient data", "merge rate shown below the minimum n");
  // The boundary itself: at exactly the minimums (10 opened PRs, 30 merged PRs
  // with cost — METHODOLOGY.md §4) the figures render, because the gates are
  // inclusive (>=). A gate tightened to a strict > would hide them.
  const atMin = await boot("", { data: { ...base, cells: [cell(10, 30)] } });
  assert.equal(tile(atMin.el, "cost per merged PR"), "$2.00", "cost per merged PR hidden at exactly its minimum n");
  assert.equal(tile(atMin.el, "merged \\("), "100%", "merge rate hidden at exactly its minimum n");
  // CI green first try: the same boundary, with a 50% rate so it cannot pass for the merge tile's 100%.
  assert.equal(tile(thin.el, "CI green first try"), "insufficient data", "CI green first try shown below the minimum n");
  assert.equal(tile(atMin.el, "CI green first try"), "50%", "CI green first try hidden at exactly its minimum n");
  const full = await boot("", { data: { ...base, cells: [cell(40, 40)] } });
  assert.equal(tile(full.el, "cost per merged PR"), "$2.00");
  assert.equal(tile(full.el, "merged \\("), "100%");
  assert.equal(tile(full.el, "CI green first try"), "50%");
});

test("boot: an index with only synthetic records explains how to see them", async () => {
  const idx = index();
  const { el, errors } = await boot("", { data: { ...idx, synthetic_count: idx.count } });
  assert.deepEqual(errors, []);
  assert.equal(el("banner").hidden, false, "the banner stayed hidden");
  assert.match(el("banner").textContent, /Only synthetic sample records/);
});

test("boot: a failed load shows the error banner and logs to the console", async () => {
  const { el, errors } = await boot("", { fail: true });
  assert.equal(errors.length, 1, "the failure was not logged with console.error");
  assert.match(el("meta").textContent, /failed to render/);
  assert.equal(el("banner").hidden, false, "the error stayed invisible");
  assert.match(el("banner").textContent, /data\/index\.json not found/);
  for (const id of ["by-model", "by-harness", "by-runtime"]) {
    assert.equal(el(id).innerHTML, "", `#${id} rendered despite the failed load`);
  }
});
