// Unit tests of the folder picker rules in app.js (spec/03-screens.md, Source).
// Usage: node tests/ui/picker.test.js
const fs = require("fs");
const path = require("path");
const assert = require("assert");

const source = fs.readFileSync(path.join(__dirname, "../../src/ingest_studio/web/static/app.js"), "utf8");
const start = source.indexOf("const MAX_COLUMNS");
const end = source.indexOf("async function renderSource");
if (start < 0 || end < 0) throw new Error("The picker code is not found in app.js.");
const toasts = [];
const S = {};
function toast(message, kind) { toasts.push([message, kind]); }
// eslint-disable-next-line no-eval
eval(source.slice(start, end));

const listing = {
  "": { folders: ["a", "x2"], files: [{ name: "x", size: 1 }] },
  "a/": { folders: [], files: [{ name: "f.csv", size: 1 }, { name: "f.csv.bak", size: 1 }, { name: "g.csv", size: 1 }] },
};
let n = 0;
function picker(cache) { const pk = pickState("/Volumes/c/s/v" + n++); pk.cache = cache || listing; return pk; }

// A file is never the parent of another name.
let pk = picker();
toggle(pk, "a/"); toggle(pk, "a/f.csv.bak"); toggle(pk, "a/f.csv");
assert.deepStrictEqual(expand(pk, ""), ["a/g.csv"]);
assert.strictEqual(mixed(pk, "a/f.csv"), false);
pk = picker();
toggle(pk, "x2/"); toggle(pk, "x");
assert.deepStrictEqual(expand(pk, "").sort(), ["x", "x2/"]);

// A click on a dash ticks all of it, whether the folder above is ticked or not.
pk = picker();
toggle(pk, "a/"); toggle(pk, "a/g.csv"); toggle(pk, "a/");
assert.deepStrictEqual(expand(pk, ""), ["a/"]);
pk = picker();
toggle(pk, "a/g.csv"); toggle(pk, "a/");
assert.deepStrictEqual(expand(pk, ""), ["a/"]);

// The selection: common folder and items below it.
pk = picker();
toggle(pk, "a/f.csv"); toggle(pk, "a/g.csv");
assert.deepStrictEqual(selectionOf(pk), { folder: pk.root + "/a/", items: ["a/f.csv", "a/g.csv"], selection: ["f.csv", "g.csv"] });
pk = picker();
toggle(pk, "a/");
assert.deepStrictEqual(selectionOf(pk).selection, []);
pk = picker();
toggle(pk, "");
assert.deepStrictEqual(selectionOf(pk), { folder: pk.root + "/", items: [""], selection: [] });

// A ticked folder whose listing is cut at 500 items: no untick inside it.
const cut = { "": { folders: ["big"], files: [] }, "big/": { folders: [], files: [{ name: "1", size: 1 }], more: true } };
pk = picker(cut);
toggle(pk, "big/"); toggle(pk, "big/1");
assert.deepStrictEqual(expand(pk, ""), ["big/"]);
assert.strictEqual(toasts.length, 1);
assert.strictEqual(toasts[0][1], "wait");
// A tick inside such a folder when it is not ticked is fine.
pk = picker(cut);
toggle(pk, "big/1");
assert.deepStrictEqual(expand(pk, ""), ["big/1"]);

console.log("Picker OK");
