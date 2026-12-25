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
// app.js touches, recording innerHTML and appended <option>s so assertions can
// read what rendered. querySelectorAll returns no nodes, so the listeners the
// page attaches for later interaction are skipped (this test boots, it does
// not click).
function page() {
  const els = new Map();
  const el = (id) => {
    let e = els.get(id);
    if (!e) {
      e = { id, hidden: false, innerHTML: "", textContent: "", value: "", checked: false, dataset: {}, children: [],
        appendChild(c) { this.children.push(c); }, addEventListener() {}, removeEventListener() {},
        querySelectorAll: () => [], querySelector: () => null, scrollIntoView() {} };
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
// the .catch path runs. Returns the rendered elements and any console.error.
async function boot(search = "", { fail = false } = {}) {
  const idx = index();
  const { document } = page();
  const errors = [];
  const sandbox = {
    document,
    console: { error: (...a) => errors.push(a), log: () => {}, warn: () => {} },
    fetch: () => Promise.resolve(fail ? { ok: false } : { ok: true, json: () => Promise.resolve(idx) }),
    location: { search, href: `https://hivecommons.dev/benchmarks/${search}` },
    history: { replaceState: () => {} },
    localStorage: { getItem: () => null, setItem: () => {} },
    URL, URLSearchParams,
  };
  document.getElementById("f-role").value = "author";   // index.html's default selection
  // Absolute filename, so the code run in the vm realm resolves to the real
  // site/app.js and Node's test coverage counts it (a bare "app.js" is
  // reported as a separate file and left out of the floor in CI, #142).
  vm.runInNewContext(APP, sandbox, { filename: path.join(__dirname, "app.js") });
  await new Promise((r) => setImmediate(r));
  return { el: (id) => document.getElementById(id), errors };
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
    const g = models.get(label(c)) || { n: 0, opened: 0 };
    g.n += c.n; g.opened += c.opened; models.set(label(c), g);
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
