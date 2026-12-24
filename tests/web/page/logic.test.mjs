// The part of the phone page that needs no screen. test_page_logic.py copies this file, the
// module and the strings into one folder and runs it with node.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import * as page from "./logic.mjs";

const strings = JSON.parse(readFileSync(new URL("./strings.json", import.meta.url), "utf8"));

const member = (id, decision = null) => ({ id, name: `${id}.jpg`, decision });
const answer = (id, count, from, members, undo = false) => ({
  id,
  kind: "exact",
  reclaimable: 10,
  count,
  from,
  undo,
  members,
});
const files = (from, to, decision) =>
  Array.from({ length: to - from }, (_, at) => member(from + at + 1, decision));

test("a code is read from the address however it is written", () => {
  assert.equal(page.codeFromHash("#K7MP-4XQ2"), "K7MP4XQ2");
  assert.equal(page.codeFromHash("#k7mp4xq2"), "K7MP4XQ2");
  for (const hash of ["", "#", "#short", "#K7MP-4XQ2X", "#K7MP/4XQ", "#<img src=x>"]) {
    assert.equal(page.codeFromHash(hash), null, hash);
  }
});

test("sizes are written as the window writes them", () => {
  const sizes = [0, 1, 1023, 1024, 1536, 1048575, 1048576, 5 * 1024 ** 3, 2048 * 1024 ** 4];
  assert.deepEqual(sizes.map(page.formatSize), [
    "0 B",
    "1 B",
    "1023 B",
    "1.0 KiB",
    "1.5 KiB",
    "1024.0 KiB",
    "1.0 MiB",
    "5.0 GiB",
    "2048.0 TiB",
  ]);
});

test("times, dates, rates", () => {
  assert.deepEqual([0, 7.9, 65, 3600, 3725].map(page.formatTime), [
    "0:00",
    "0:07",
    "1:05",
    "1:00:00",
    "1:02:05",
  ]);
  const local = new Date(2026, 0, 5, 9, 7).toISOString();
  assert.equal(page.formatDate(local), "2026-01-05 09:07");
  assert.equal(page.formatDate("never"), "");
  assert.equal(page.formatBitrate(159600), "160 kbps");
  assert.equal(page.formatRate(30000 / 1001), "29.97");
});

test("sentences in both languages fill every name and keep it apart", () => {
  for (const language of ["en", "ar"]) {
    for (const [key, text] of Object.entries(strings[language])) {
      const names = [...text.matchAll(/\{([a-z_]+)\}/g)].map((found) => found[1]);
      const values = Object.fromEntries(names.map((name) => [name, "<b>"]));
      const filled = page.pieces(text, values).filter((piece) => piece.filled);
      assert.equal(filled.length, names.length, `${language} ${key}`);
      assert.doesNotMatch(page.sentence(text, values), /\{[a-z_]+\}/, `${language} ${key}`);
    }
  }
  assert.equal(
    page.sentence(strings.en["start.decided"], { done: 2, count: 5 }),
    "Decided: 2 of 5",
  );
  // What is filled in is not read for further names.
  assert.equal(page.sentence("{name}!", { name: "{name}" }), "{name}!");
  assert.equal(page.sentence("{other}", { name: "x" }), "{other}");
});

test("a mark is a word and a sign, and no decision is undecided", () => {
  assert.equal(page.markOf(member(1)), "undecided");
  assert.equal(page.markOf(member(1, "undecided")), "undecided");
  assert.equal(page.markOf(member(1, "remove")), "remove");
  for (const mark of Object.values(page.MARKS)) {
    assert.ok(mark.sign);
    assert.ok(strings.en[mark.key] && strings.ar[mark.key]);
  }
  assert.equal(new Set(Object.values(page.MARKS).map((mark) => mark.sign)).size, 3);
});

test("a group of thousands is filled answer by answer", () => {
  const group = page.newGroup(answer(1, 5000, 0, files(0, 9)));
  assert.deepEqual(page.missingPages(group, 0, 9), []);
  assert.deepEqual(page.missingPages(group, 5, 14), [0]);
  assert.deepEqual(page.missingPages(group, 4995, 5004), [4980]);
  page.applyPage(group, answer(1, 5000, 60, files(60, 120)));
  assert.equal(group.slots[60].id, 61);
  assert.deepEqual(page.missingPages(group, 55, 64), [0]);
  page.forgetFar(group);
  assert.equal(group.slots.length, page.LIST_SIZE);
});

test("after a decision only what the PC answered is believed", () => {
  const group = page.newGroup(answer(1, 70, 0, files(0, 60, "keep")));
  page.applyPage(group, answer(1, 70, 60, files(60, 70, "keep")));
  page.applyDecision(group, answer(1, 70, 0, files(0, 60, "remove"), true));
  assert.equal(group.undo, true);
  assert.equal(group.slots[0].decision, "remove");
  assert.equal(group.slots[65], undefined);
  assert.deepEqual(page.missingPages(group, 62, 70), [60]);
});

test("a changed number of files forgets the old ones", () => {
  const group = page.newGroup(answer(1, 3, 0, files(0, 3)));
  page.applyPage(group, answer(1, 2, 0, files(0, 2)));
  assert.equal(group.slots.length, 2);
});

test("groups stay in the order of the PC, none twice", () => {
  const data = (id) => answer(id, 2, 0, files(0, 2));
  let list = page.appendGroups([], [data(7), data(3)]);
  list = page.appendGroups(list, [data(3), data(9), data(1)]);
  assert.deepEqual(
    list.map((group) => group.id),
    [7, 3, 9, 1],
  );
});

test("the small pictures are a window that stays inside the group", () => {
  assert.deepEqual(page.stripRange(0, 3), [0, 3]);
  assert.deepEqual(page.stripRange(0, 5000), [0, 9]);
  assert.deepEqual(page.stripRange(100, 5000), [96, 105]);
  assert.deepEqual(page.stripRange(4999, 5000), [4991, 5000]);
});

test("a choice counts as saved only when every file shows it", () => {
  const group = page.newGroup(answer(1, 2, 0, [member(1, "keep"), member(2, "remove")]));
  assert.equal(page.isDone(group, { keep: 1 }), true);
  assert.equal(page.isDone(group, { keep: 2 }), false);
  assert.equal(page.isDone(group, { choices: { 2: "remove" } }), true);
  assert.equal(page.isDone(group, { choices: { 2: "keep" } }), false);
  const half = page.newGroup(answer(1, 70, 0, files(0, 60, "keep")));
  assert.equal(page.isDone(half, { choices: { 1: "keep" } }), false);
});

test("a swipe and the arrows follow the direction of reading", () => {
  assert.equal(page.swipeStep(-80, 5, false), 1);
  assert.equal(page.swipeStep(80, 5, false), -1);
  assert.equal(page.swipeStep(-80, 5, true), -1);
  assert.equal(page.swipeStep(80, 5, true), 1);
  assert.equal(page.swipeStep(-20, 0, false), 0);
  assert.equal(page.swipeStep(-80, 70, false), 0, "a scroll is no swipe");
  assert.equal(page.keyStep("ArrowRight", false), 1);
  assert.equal(page.keyStep("ArrowRight", true), -1);
  assert.equal(page.keyStep("ArrowLeft", true), 1);
  assert.equal(page.keyStep("a", false), 0);
});

test("zoom stays between fit and the most, and the picture stays in the box", () => {
  const picture = { width: 300, height: 200 };
  const box = { width: 300, height: 600 };
  const far = page.clampView({ scale: 50, x: 1e6, y: -1e6 }, picture, box);
  assert.deepEqual(far, { scale: page.MOST_ZOOM, x: 750, y: -300 });
  const small = page.clampView({ scale: 0.1, x: 40, y: 40 }, picture, box);
  assert.deepEqual(small, { scale: 1, x: 0, y: 0 });
  // The point under the finger stays where it is.
  const zoomed = page.zoomAt({ ...page.FIT }, 4, 50, 20, picture, box);
  assert.equal(zoomed.x, -150);
  assert.equal(zoomed.y, -60);
  const twice = page.doubleTap(page.FIT, 0, 0, picture, box);
  assert.equal(twice.scale, 2.5);
  assert.deepEqual(page.doubleTap(twice, 0, 0, picture, box), { scale: 1, x: 0, y: 0 });
});

test("pictures of a video are inside it", () => {
  assert.deepEqual(page.pictureTimes(10), [1, 3, 5, 7, 9]);
  assert.deepEqual(page.pictureTimes(null), []);
  assert.deepEqual(page.pictureTimes(0), []);
  assert.equal(page.picturePath(3, 4, 320), "/api/groups/3/files/4/picture?size=320");
  assert.equal(
    page.picturePath(3, 4, 1600, 1 / 3),
    "/api/groups/3/files/4/picture?size=1600&at=0.333",
  );
});

test("trying again waits longer, but not for ever", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 40].map(page.retryDelay), [
    1000, 2000, 4000, 8000, 10000, 10000,
  ]);
});

// --- pictures in memory ---

function store(options = {}) {
  const made = { loads: [], revoked: [], waiting: [] };
  made.pictures = new page.PictureStore({
    load: (path, signal) =>
      new Promise((done) => made.loads.push({ path, signal, done })),
    revoke: (url) => made.revoked.push(url),
    changed: () => {},
    later: (work) => made.waiting.push(work),
    ...options,
  });
  made.finish = async (path, result) => {
    made.loads.findLast((load) => load.path === path).done(result || { url: `blob:${path}` });
    await new Promise(setImmediate);
  };
  made.asked = () => made.loads.map((load) => load.path);
  return made;
}

const want = (...paths) => paths.map((path) => [path, 1]);

test("only a few pictures are fetched at a time, the most urgent first", async () => {
  const made = store({ atOnce: 2 });
  made.pictures.want(want("a", "b", "c", "d"));
  assert.deepEqual(made.asked(), ["a", "b"]);
  await made.finish("a");
  assert.deepEqual(made.asked(), ["a", "b", "c"]);
  assert.equal(made.pictures.get("a").url, "blob:a");
});

test("what is no longer wanted is given up", async () => {
  const made = store();
  made.pictures.want(want("a", "b"));
  made.pictures.want(want("b"));
  assert.equal(made.loads[0].signal.aborted, true);
  assert.equal(made.loads[1].signal.aborted, false);
  await made.finish("a");
  assert.deepEqual(made.revoked, ["blob:a"], "an answer that came anyway is let go");
  assert.equal(made.pictures.get("a"), null);
});

test("few pictures are kept, and the dropped ones are revoked", async () => {
  const made = store({ room: 3 });
  for (const path of ["a", "b", "c", "d", "e"]) {
    made.pictures.want(want(path));
    await made.finish(path);
  }
  assert.deepEqual(made.revoked, ["blob:a", "blob:b"]);
  made.pictures.clear();
  assert.deepEqual(made.revoked, ["blob:a", "blob:b", "blob:c", "blob:d", "blob:e"]);
});

test("a wanted picture is never revoked, however little room there is", async () => {
  const made = store({ room: 1 });
  made.pictures.want(want("a", "b", "c"));
  for (const path of ["a", "b", "c"]) await made.finish(path);
  assert.deepEqual(made.revoked, []);
});

test("a busy PC is asked again, a missing picture is not", async () => {
  const made = store();
  made.pictures.want(want("a", "b"));
  await made.finish("a", { error: "busy" });
  await made.finish("b", { error: "no_picture" });
  assert.equal(made.loads.length, 2);
  assert.equal(made.waiting.length, 1);
  made.waiting[0]();
  assert.deepEqual(made.asked(), ["a", "b", "a"]);
  made.pictures.want(want("a", "b"));
  assert.equal(made.loads.length, 3);
});

test("after a lost connection the pictures come back", async () => {
  const made = store();
  made.pictures.want(want("a", "b"));
  await made.finish("a", { error: "lost" });
  await made.finish("b", { error: "no_picture" });
  made.pictures.retry();
  assert.deepEqual(made.asked(), ["a", "b", "a"]);
});
