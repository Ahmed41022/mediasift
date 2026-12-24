// The page on the phone. It asks the PC and shows the answers; a mark is shown only when the
// PC has said that it is saved. Nothing is stored on the phone. Names, folders and tags come
// from files and may hold anything: they are only ever set as text.

import {
  CODE_LENGTH,
  FIT,
  KIND_KEYS,
  MARKS,
  PictureStore,
  appendGroups,
  applyDecision,
  applyPage,
  clampView,
  codeFromHash,
  doubleTap,
  forgetFar,
  formatBitrate,
  formatDate,
  formatRate,
  formatSize,
  formatTime,
  isDone,
  keyStep,
  markOf,
  missingPages,
  nameOfFile,
  pageStart,
  pictureTimes,
  picturePath,
  pieces,
  plainCode,
  retryDelay,
  sentence,
  stripRange,
  swipeStep,
  zoomAt,
} from "./logic.js";

const byId = (id) => document.getElementById(id);
const root = document.documentElement;
const rtl = root.dir === "rtl";
let strings = {};

const ERRORS = {
  wrong_code: "error.wrong_code",
  bad_request: "error.wrong_code",
  code_void: "error.code_void",
  too_many: "error.too_many",
  forbidden: "error.forbidden",
  failed: "error.failed",
  lost: "error.lost",
  busy: "error.busy",
};

const state = {
  view: "loading",
  counts: {}, // kind -> number of groups
  kind: null,
  groups: [],
  next: null, // the cursor of the next page of groups
  more: null, // the request for it, while it runs
  at: 0, // the group on the screen
  index: 0, // the file on the screen
  frame: null, // the time of the video picture, or null for its poster
  saving: false,
  pending: null, // a choice that could not be saved
  visit: 0, // counts changes of screen, to drop answers that come too late
};
const trouble = { lost: false, busy: false };

// --- words ---

const t = (key) => strings[key] || key;

function isolated(value, dir = "auto") {
  const element = document.createElement("bdi");
  element.dir = dir;
  element.textContent = value;
  return element;
}

// Set a sentence with what is filled into it kept apart from the direction around it.
function put(element, key, values) {
  element.replaceChildren(
    ...pieces(t(key), values).map((piece) =>
      piece.filled ? isolated(piece.text) : document.createTextNode(piece.text),
    ),
  );
}

function applyTexts() {
  for (const element of document.querySelectorAll("[data-text]")) {
    element.textContent = t(element.dataset.text);
  }
  for (const element of document.querySelectorAll("[data-label]")) {
    element.setAttribute("aria-label", t(element.dataset.label));
  }
}

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

// A button that is off stays in reach of the keyboard and the screen reader.
function disable(element, off) {
  element.setAttribute("aria-disabled", off ? "true" : "false");
}

const isOff = (element) => element.getAttribute("aria-disabled") === "true";

// --- the PC ---

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

// One request. Gives {data} or {error}: a code of the server, or "lost".
async function api(method, path, body) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), method === "GET" ? 30000 : 60000);
  try {
    const options = { method, signal: stop.signal, cache: "no-store" };
    if (body !== undefined) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const answer = await fetch(path, options);
    const data = await answer.json().catch(() => null);
    if (answer.ok && data) return { data };
    return { error: (data && data.error) || "failed" };
  } catch {
    return { error: "lost" };
  } finally {
    clearTimeout(timer);
  }
}

// A GET that waits while the PC is busy and deals with a lost or ended connection.
async function ask(path, wanted = () => true) {
  for (let attempt = 0; ; attempt += 1) {
    const result = await api("GET", path);
    if (result.error === "busy" && wanted()) {
      showTrouble("busy", true);
      await wait(retryDelay(attempt));
      if (wanted()) continue;
    }
    showTrouble("busy", false);
    handle(result.error);
    return result;
  }
}

function handle(error) {
  if (error === "not_paired") toPair("pair.ended");
  if (error === "lost") reconnect();
}

function showTrouble(kind, on) {
  trouble[kind] = on;
  const notice = byId("notice");
  notice.hidden = !(trouble.lost || trouble.busy);
  notice.textContent = notice.hidden ? "" : t(trouble.lost ? "error.lost" : "error.busy");
}

// Keep trying until the PC answers again, then show what it has now.
async function reconnect() {
  if (trouble.lost) return;
  showTrouble("lost", true);
  let error = "lost";
  for (let attempt = 0; error === "lost"; attempt += 1) {
    await wait(retryDelay(attempt));
    ({ error } = await api("GET", "/api/state"));
  }
  showTrouble("lost", false);
  if (state.view === "pair") {
    byId("pair-error").hidden = true;
  } else if (error === "not_paired") {
    toPair(state.view === "loading" ? "" : "pair.ended");
  } else {
    pictures.retry();
    refresh();
  }
}

function refresh() {
  if (state.view === "review") refreshGroup();
  else if (state.view !== "pair") showStart();
}

// --- screens ---

function show(view) {
  state.view = view;
  state.visit += 1;
  for (const id of ["loading", "pair", "start", "review"]) byId(id).hidden = id !== view;
  window.scrollTo(0, 0);
}

function toPair(messageKey) {
  hideViewer();
  pictures.clear();
  Object.assign(state, { groups: [], pending: null, more: null });
  showTrouble("busy", false);
  show("pair");
  const error = byId("pair-error");
  error.hidden = !messageKey;
  error.textContent = messageKey ? t(messageKey) : "";
}

async function pair(code) {
  const button = byId("connect");
  if (isOff(button)) return;
  disable(button, true);
  const { error } = await api("POST", "/api/pair", { code });
  disable(button, false);
  if (!error) {
    byId("code").value = "";
    await showStart();
    return;
  }
  // A phone that is paired already may open a link with an old code.
  if (error !== "lost" && !(await api("GET", "/api/state")).error) {
    await showStart();
    return;
  }
  toPair(ERRORS[error] || "error.failed");
  if (error === "lost") reconnect();
}

async function showStart() {
  const visit = state.visit;
  const { data } = await ask("/api/state", () => visit === state.visit);
  if (!data || visit !== state.visit) return;
  const found = data.kinds.filter((kind) => kind.groups > 0 && KIND_KEYS[kind.kind]);
  state.counts = Object.fromEntries(found.map((kind) => [kind.kind, kind.groups]));
  byId("kinds").replaceChildren(...found.map(kindCard));
  const done = data.kinds.some((kind) => kind.gone > 0);
  byId("empty").textContent = t(done ? "start.done" : "start.empty");
  byId("empty").hidden = found.length > 0;
  if (state.view !== "start") show("start");
}

function kindCard(kind) {
  const button = make("button");
  button.type = "button";
  button.appendChild(make("strong", "", t(KIND_KEYS[kind.kind])));
  const line = (key, values) => put(button.appendChild(make("span")), key, values);
  line("start.groups", { count: kind.groups });
  line("start.space", { size: formatSize(kind.reclaimable) });
  line("start.decided", { done: kind.decided, count: kind.groups });
  if (kind.remove_files) {
    line("start.marked", { count: kind.remove_files, size: formatSize(kind.remove_bytes) });
  }
  button.addEventListener("click", () => openKind(kind.kind));
  const item = make("li");
  item.appendChild(button);
  return item;
}

// --- groups ---

const current = () => state.groups[state.at] || null;
const onScreen = (group) => () => current() === group && state.view === "review";

async function openKind(kind) {
  Object.assign(state, { kind, groups: [], next: null, more: null, at: 0, pending: null });
  history.pushState({ screen: "review" }, "");
  show("review");
  clearGroup();
  const visit = state.visit;
  await loadMore();
  if (visit !== state.visit) return;
  if (state.groups.length) showGroup(0);
  else if (!trouble.lost) showStart();
}

// The next page of groups; one request at a time.
function loadMore() {
  if (state.more) return state.more;
  const kind = state.kind;
  const after = state.next ? `&after=${state.next}` : "";
  const wanted = () => state.kind === kind && state.view === "review";
  const request = ask(`/api/groups?kind=${kind}${after}`, wanted).then(({ data }) => {
    if (state.more !== request) return;
    state.more = null;
    if (!data) return;
    state.groups = appendGroups(state.groups, data.groups);
    state.next = data.next;
  });
  state.more = request;
  return request;
}

function clearGroup() {
  for (const id of ["group-count", "file-count", "mark", "stage-text", "toast"]) {
    byId(id).textContent = "";
  }
  for (const id of ["strip", "frames", "details"]) byId(id).replaceChildren();
  byId("strip").dataset.key = "";
  byId("frames").dataset.key = "";
  byId("large").hidden = true;
  byId("pending").hidden = true;
  byId("kind-title").textContent = t(KIND_KEYS[state.kind]);
}

function showGroup(at) {
  state.at = at;
  state.index = 0;
  state.frame = null;
  state.groups.forEach((group, place) => {
    if (Math.abs(place - at) > 2) forgetFar(group);
  });
  render();
  refreshGroup();
  if (at >= state.groups.length - 3 && state.next) loadMore();
}

// The group on the screen as the PC has it now.
async function refreshGroup() {
  const group = current();
  if (!group) {
    showStart();
    return;
  }
  const stamp = group.stamp;
  const wanted = onScreen(group);
  const from = pageStart(state.index);
  const { data, error } = await ask(`/api/groups/${group.id}?from=${from}`, wanted);
  if (error === "not_found") {
    dropGroup(group);
    return;
  }
  if (!data || group.stamp !== stamp) return;
  applyPage(group, data);
  const pending = state.pending;
  if (pending && pending.group === group && pending.action === "decisions") {
    if (isDone(group, pending.body)) state.pending = null;
  }
  if (wanted()) {
    state.index = Math.min(state.index, group.count - 1);
    render();
    fillGroup();
  }
}

// The files of the group were moved, or a new search replaced it: go on to the one after it.
async function dropGroup(group) {
  const place = state.groups.indexOf(group);
  if (place < 0 || state.view !== "review") return;
  hideViewer();
  state.groups.splice(place, 1);
  if (place >= state.groups.length && state.next) await loadMore();
  if (state.view !== "review") return;
  if (!state.groups.length) {
    showStart();
  } else {
    showGroup(Math.min(place, state.groups.length - 1));
  }
  toast("review.gone");
}

// Ask for the files that the screen needs and the page does not have yet.
function fillGroup() {
  const group = current();
  if (!group) return;
  const [from, to] = stripRange(state.index, group.count);
  const stamp = group.stamp;
  const wanted = onScreen(group);
  group.asking = group.asking || new Set();
  for (const start of missingPages(group, from, to)) {
    if (group.asking.has(start)) continue;
    group.asking.add(start);
    ask(`/api/groups/${group.id}?from=${start}`, wanted).then(({ data, error }) => {
      group.asking.delete(start);
      if (error === "not_found") dropGroup(group);
      if (!data) return;
      const late = group.stamp !== stamp;
      if (!late) applyPage(group, data);
      if (wanted()) {
        render();
        if (late) fillGroup();
      }
    });
  }
}

async function nextGroup() {
  const visit = state.visit;
  if (state.at + 1 >= state.groups.length && state.next) await loadMore();
  if (visit !== state.visit) return;
  if (state.at + 1 < state.groups.length) showGroup(state.at + 1);
  else toast("review.last");
}

function previousGroup() {
  if (state.at > 0) showGroup(state.at - 1);
  else toast("review.first");
}

function setFile(index) {
  const group = current();
  if (!group || index < 0 || index >= group.count || index === state.index) return;
  state.index = index;
  state.frame = null;
  view = { ...FIT };
  render();
  fillGroup();
}

// --- pictures ---

async function loadPicture(path, signal) {
  try {
    const answer = await fetch(path, { signal, cache: "no-store" });
    if (answer.ok) return { url: URL.createObjectURL(await answer.blob()) };
    const data = await answer.json().catch(() => null);
    return { error: (data && data.error) || "failed" };
  } catch {
    return { error: "lost" };
  }
}

const pictures = new PictureStore({
  load: loadPicture,
  revoke: (url) => URL.revokeObjectURL(url),
  changed: (path, entry) => {
    handle(entry.error);
    if (state.view === "review") renderPictures();
  },
});

function largePath(group, index, frame = null) {
  const member = group.slots[index];
  return member ? picturePath(group.id, member.id, 1600, frame) : null;
}

// Tell the store what the screen shows, the most urgent first.
function wantPictures(group) {
  const list = [];
  const add = (path, weight) => path && list.push([path, weight]);
  add(largePath(group, state.index, state.frame), 12);
  const [from, to] = stripRange(state.index, group.count);
  for (let at = from; at < to && group.count > 1; at += 1) {
    const member = group.slots[at];
    if (member) add(picturePath(group.id, member.id, 320), 1);
  }
  const member = group.slots[state.index];
  if (member && member.type === "video") {
    for (const time of pictureTimes(member.duration)) {
      add(picturePath(group.id, member.id, 320, time), 1);
    }
  }
  add(largePath(group, state.index + 1), 12);
  add(largePath(group, state.index - 1), 12);
  pictures.want(list);
}

// Put a picture into an <img>, or say why there is none.
function fillPicture(image, text, path, member) {
  const entry = path ? pictures.get(path) : null;
  const ready = Boolean(entry) && entry.state === "ready";
  image.hidden = !ready;
  if (!ready) image.removeAttribute("src");
  else if (image.getAttribute("src") !== entry.url) image.src = entry.url;
  image.alt = member ? member.name : "";
  if (ready) text.textContent = "";
  else if (entry && entry.error === "no_picture") {
    text.textContent = t(member.type === "audio" ? "picture.cover" : "picture.none");
  } else if (entry && entry.state === "failed" && entry.error !== "busy") {
    text.textContent = t(ERRORS[entry.error] || "error.failed");
  } else text.textContent = t("picture.loading");
}

function thumbnail(path) {
  const entry = pictures.get(path);
  if (entry && entry.state === "ready") {
    const image = make("img");
    image.alt = "";
    image.src = entry.url;
    return image;
  }
  return document.createTextNode(entry && entry.error === "no_picture" ? "—" : "…");
}

// --- drawing the group ---

function render() {
  const group = current();
  if (!group || state.view !== "review") return;
  const member = group.slots[state.index];
  const total = Math.max(state.counts[state.kind] || 0, state.groups.length);
  put(byId("group-count"), "review.group", { number: state.at + 1, count: total });
  put(byId("file-count"), "review.file", { number: state.index + 1, count: group.count });
  disable(byId("file-previous"), state.index === 0);
  disable(byId("file-next"), state.index >= group.count - 1);
  renderMark(byId("mark"), member);
  byId("listen").hidden = !member || member.type !== "audio";
  byId("details").replaceChildren(...(member ? details(group, member) : []));
  renderActions(group, member);
  renderPictures();
}

function renderPictures() {
  const group = current();
  if (!group || state.view !== "review") return;
  wantPictures(group);
  const member = group.slots[state.index];
  const path = largePath(group, state.index, state.frame);
  fillPicture(byId("large"), byId("stage-text"), path, member);
  // A sound without a cover leaves the room to what is known about it.
  const bare = Boolean(member) && member.type === "audio";
  byId("stage").classList.toggle("bare", bare && pictures.get(path)?.error === "no_picture");
  if (member) {
    byId("stage").setAttribute("aria-label", sentence(t("review.open"), { name: member.name }));
  }
  renderStrip(group);
  renderFrames(group, member);
  if (!byId("viewer").hidden) renderViewer();
}

// The buttons of a row of small pictures are made anew only when the row holds others, so
// that the one with the focus keeps it.
function rowOf(list, key, many) {
  if (list.dataset.key !== key) {
    list.dataset.focus = list.contains(document.activeElement) ? "yes" : "";
    list.dataset.key = key;
    list.replaceChildren(
      ...Array.from({ length: many }, () => {
        const item = make("li");
        const button = item.appendChild(make("button"));
        button.type = "button";
        button.append(make("span", "small"), make("span"));
        return item;
      }),
    );
  }
  return [...list.querySelectorAll("button")];
}

function renderStrip(group) {
  const list = byId("strip");
  const [from, to] = stripRange(state.index, group.count);
  const many = group.count > 1 ? to - from : 0;
  list.hidden = many === 0;
  rowOf(list, `${group.id}:${from}:${to}`, many).forEach((button, place) => {
    const at = from + place;
    const member = group.slots[at];
    const [small, word] = button.children;
    button.onclick = () => setFile(at);
    button.setAttribute("aria-current", String(at === state.index));
    if (member) {
      const mark = MARKS[markOf(member)];
      small.replaceChildren(thumbnail(picturePath(group.id, member.id, 320)));
      word.textContent = `${mark.sign} ${t(mark.key)}`;
      const values = { number: at + 1, name: member.name, mark: t(mark.key) };
      button.setAttribute("aria-label", sentence(t("file.small"), values));
    } else {
      small.textContent = "…";
      word.textContent = "";
    }
    if (at === state.index) {
      if (list.dataset.focus) button.focus({ preventScroll: true });
      list.dataset.focus = "";
      centre(list, button);
    }
  });
}

// Scroll the row, and only the row, so that the button is in its middle.
function centre(list, button) {
  const row = list.getBoundingClientRect();
  const one = button.getBoundingClientRect();
  list.scrollLeft += one.left + one.width / 2 - (row.left + row.width / 2);
}

function renderFrames(group, member) {
  const list = byId("frames");
  const times = member && member.type === "video" ? pictureTimes(member.duration) : [];
  list.hidden = times.length === 0;
  const key = times.length ? `${group.id}:${member.id}` : "";
  rowOf(list, key, times.length).forEach((button, place) => {
    const time = times[place];
    const [small, word] = button.children;
    small.replaceChildren(thumbnail(picturePath(group.id, member.id, 320, time)));
    const label = formatTime(Math.round(time));
    word.textContent = label;
    word.dir = "ltr";
    button.setAttribute("aria-label", sentence(t("frames.at"), { time: label }));
    button.setAttribute("aria-current", String(state.frame === time));
    button.onclick = () => {
      state.frame = state.frame === time ? null : time;
      renderPictures();
    };
  });
}

function markText(member) {
  const mark = MARKS[markOf(member)];
  const suggested = member.by === "auto" && markOf(member) !== "undecided";
  const word = suggested ? sentence(t("mark.suggested"), { mark: t(mark.key) }) : t(mark.key);
  return `${mark.sign} ${word}`;
}

function renderMark(element, member) {
  element.textContent = member ? markText(member) : "";
  element.dataset.mark = member ? markOf(member) : "";
}

function details(group, member) {
  const rows = [];
  const row = (key, value, dir) => {
    if (value === null || value === "") return;
    const text = make("dd");
    text.appendChild(isolated(value, dir));
    rows.push(make("dt", "", t(key)), text);
  };
  row("detail.reason", member.reason);
  row("detail.name", member.name);
  row("detail.folder", member.folder);
  row("detail.size", formatSize(member.size), "ltr");
  if (member.width && member.height) {
    row("detail.dimensions", `${member.width} × ${member.height}`, "ltr");
  }
  row("detail.modified", formatDate(member.modified), "ltr");
  if (member.duration !== null) row("detail.length", formatTime(member.duration), "ltr");
  if (member.type === "video" && member.fps) row("detail.fps", formatRate(member.fps), "ltr");
  if (member.type !== "image") {
    const quality = [
      member.codec,
      member.bitrate ? formatBitrate(member.bitrate) : null,
      member.lossless ? t("detail.lossless") : null,
    ];
    row("detail.quality", quality.filter(Boolean).join(", "));
  }
  row("detail.artist", member.artist);
  row("detail.album", member.album);
  row("detail.title", member.title);
  row("detail.track", member.track);
  row("detail.note", member.note);
  if (member.same_as !== null) {
    const name = nameOfFile(group, member.same_as);
    const line = make("dd", "wide");
    put(line, name === null ? "detail.same_other" : "detail.same", { name });
    rows.push(line);
  }
  return rows;
}

function renderActions(group, member) {
  const off = !member || state.saving;
  for (const choice of ["keep", "remove", "undecided"]) {
    const button = byId(choice);
    disable(button, off);
    const pressed = Boolean(member) && member.decision === choice;
    button.setAttribute("aria-pressed", String(pressed));
  }
  disable(byId("keep-only"), off || group.count < 2);
  disable(byId("undo"), state.saving || !group.undo);
  const pending = state.pending && state.pending.group === group ? state.pending : null;
  byId("pending").hidden = !pending;
  byId("pending-text").textContent = pending ? t(pending.key) : "";
}

let toastTimer = 0;

function toast(key, lasting = false) {
  clearTimeout(toastTimer);
  byId("toast").textContent = key ? t(key) : "";
  if (key && !lasting) toastTimer = setTimeout(() => toast(""), 4000);
}

// --- marking ---

function markCurrent(body) {
  const group = current();
  const member = group && group.slots[state.index];
  if (member) save(group, "decisions", body(member.id));
}

function undo() {
  const group = current();
  if (group && group.undo) save(group, "undo", {});
}

// Send a change. The screen shows it only once the PC has answered with the group.
async function save(group, action, body) {
  if (state.saving) return;
  state.saving = true;
  state.pending = null;
  toast("save.saving", true);
  render();
  const { data, error } = await api("POST", `/api/groups/${group.id}/${action}`, body);
  state.saving = false;
  if (data) {
    group.stamp = (group.stamp || 0) + 1;
    applyDecision(group, data);
    toast("save.saved");
    render();
    fillGroup();
    return;
  }
  if (state.view !== "review") {
    handle(error);
    return;
  }
  notSaved(group, action, body, error);
  render();
  handle(error);
}

function notSaved(group, action, body, error) {
  toast("");
  const keepIt = (key) => {
    state.pending = { group, action, body, key };
  };
  if (error === "busy") keepIt("save.busy");
  else if (error === "lost") {
    // An undo that did arrive would take back one step more when it is sent again.
    if (action === "undo") toast("save.lost");
    else keepIt("save.lost");
  } else if (error === "bad_request") toast("save.nothing");
  else if (error === "not_found") {
    if (action === "undo") {
      group.undo = false;
      toast("save.no_undo");
    }
    refreshGroup();
  } else if (error !== "not_paired") keepIt("save.failed");
}

// --- the full picture ---

let view = { ...FIT };
const fingers = new Map();
let lastTap = { time: 0, x: 0, y: 0 };
let gesture = { moved: false, pinched: false, dx: 0, dy: 0 };

function openViewer() {
  const group = current();
  if (!group || !group.slots[state.index]) return;
  view = { ...FIT };
  history.pushState({ screen: "viewer" }, "");
  byId("viewer").hidden = false;
  byId("app").setAttribute("aria-hidden", "true");
  renderViewer();
  byId("viewer-close").focus();
}

function hideViewer() {
  if (byId("viewer").hidden) return;
  byId("viewer").hidden = true;
  byId("app").removeAttribute("aria-hidden");
  fingers.clear();
  byId("viewer-picture").removeAttribute("src");
  if (state.view === "review") byId("stage").focus({ preventScroll: true });
}

function renderViewer() {
  const group = current();
  if (!group) return;
  const member = group.slots[state.index];
  const path = largePath(group, state.index, state.frame);
  fillPicture(byId("viewer-picture"), byId("viewer-text"), path, member);
  renderMark(byId("viewer-mark"), member);
  disable(byId("viewer-previous"), state.index === 0);
  disable(byId("viewer-next"), state.index >= group.count - 1);
  drawZoom();
}

// The size of the picture as it fits, and of the room it is in.
function sizes() {
  const image = byId("viewer-picture");
  const box = byId("viewer-stage").getBoundingClientRect();
  const fit = Math.min(box.width / image.naturalWidth, box.height / image.naturalHeight) || 0;
  const picture = { width: image.naturalWidth * fit, height: image.naturalHeight * fit };
  return { picture, box };
}

// Set through the object model, which the policy of the page allows; a style attribute it
// would not.
function drawZoom(settle = false) {
  const image = byId("viewer-picture");
  image.classList.toggle("settling", settle);
  image.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
}

function zoomBy(factor) {
  const { picture, box } = sizes();
  view = zoomAt(view, view.scale * factor, 0, 0, picture, box);
  drawZoom(true);
}

function fromMiddle(x, y, box) {
  return [x - box.left - box.width / 2, y - box.top - box.height / 2];
}

function fingerDown(event) {
  event.currentTarget.setPointerCapture(event.pointerId);
  if (!fingers.size) gesture = { moved: false, pinched: false, dx: 0, dy: 0 };
  fingers.set(event.pointerId, { x: event.clientX, y: event.clientY });
  if (fingers.size > 1) gesture.pinched = true;
}

function spread([a, b]) {
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, apart: Math.hypot(a.x - b.x, a.y - b.y) };
}

function fingerMove(event) {
  const finger = fingers.get(event.pointerId);
  if (!finger) return;
  const before = fingers.size === 2 ? spread([...fingers.values()]) : null;
  const dx = event.clientX - finger.x;
  const dy = event.clientY - finger.y;
  finger.x = event.clientX;
  finger.y = event.clientY;
  gesture.dx += dx;
  gesture.dy += dy;
  if (Math.hypot(gesture.dx, gesture.dy) > 10) gesture.moved = true;
  const { picture, box } = sizes();
  if (before) {
    const now = spread([...fingers.values()]);
    const moved = { ...view, x: view.x + now.x - before.x, y: view.y + now.y - before.y };
    const factor = before.apart ? now.apart / before.apart : 1;
    const middle = fromMiddle(now.x, now.y, box);
    view = zoomAt(moved, view.scale * factor, ...middle, picture, box);
  } else if (view.scale > 1) {
    view = clampView({ ...view, x: view.x + dx, y: view.y + dy }, picture, box);
  }
  drawZoom();
}

// The last finger left: a swipe over a picture that fits, or a tap, twice to zoom.
function fingerUp(event) {
  if (!fingers.delete(event.pointerId) || fingers.size || gesture.pinched) return;
  if (event.type === "pointercancel") return;
  if (gesture.moved) {
    const step = view.scale === 1 ? swipeStep(gesture.dx, gesture.dy, rtl) : 0;
    if (step) setFile(state.index + step);
    return;
  }
  const again =
    event.timeStamp - lastTap.time < 350 &&
    Math.hypot(event.clientX - lastTap.x, event.clientY - lastTap.y) < 40;
  lastTap = { time: again ? 0 : event.timeStamp, x: event.clientX, y: event.clientY };
  if (!again) return;
  const { picture, box } = sizes();
  view = doubleTap(view, ...fromMiddle(event.clientX, event.clientY, box), picture, box);
  drawZoom(true);
}

// A swipe over the picture goes to another file; a tap opens the full size.
function watchStage() {
  const stage = byId("stage");
  let start = null;
  let swiped = false;
  stage.addEventListener("pointerdown", (event) => {
    start = event.isPrimary ? { x: event.clientX, y: event.clientY } : null;
    swiped = !event.isPrimary;
  });
  stage.addEventListener("pointercancel", () => {
    start = null;
  });
  stage.addEventListener("pointerup", (event) => {
    if (!start) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    swiped = Math.hypot(dx, dy) > 10;
    const step = swipeStep(dx, dy, rtl);
    if (step) setFile(state.index + step);
    start = null;
  });
  stage.addEventListener("click", (event) => {
    // A click by the keyboard has no count; it opens whatever the finger did before.
    if (!swiped || event.detail === 0) openViewer();
    swiped = false;
  });
}

// --- keys and buttons ---

function onKey(event) {
  if (state.view !== "review") return;
  const open = !byId("viewer").hidden;
  const step = keyStep(event.key, rtl);
  if (step) {
    setFile(state.index + step);
    event.preventDefault();
  } else if (open && event.key === "Escape") history.back();
  else if (open && (event.key === "+" || event.key === "=")) zoomBy(1.5);
  else if (open && event.key === "-") zoomBy(1 / 1.5);
  else if (open && event.key === "Tab") keepFocusInViewer(event);
}

function keepFocusInViewer(event) {
  const buttons = [...byId("viewer").querySelectorAll("button")];
  const place = buttons.indexOf(document.activeElement);
  const next = (place + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length;
  buttons[next].focus();
  event.preventDefault();
}

function press(id, action) {
  const button = byId(id);
  button.addEventListener("click", () => {
    if (!isOff(button)) action();
  });
}

function submitCode(event) {
  event.preventDefault();
  const code = plainCode(byId("code").value);
  if (code.length === CODE_LENGTH) {
    pair(code);
    return;
  }
  const error = byId("pair-error");
  error.hidden = false;
  put(error, "pair.short", { count: CODE_LENGTH });
}

async function leave() {
  const { error } = await api("POST", "/api/leave", {});
  if (!error) toPair("pair.left");
  else handle(error);
}

function listenToButtons() {
  press("refresh", showStart);
  press("leave", leave);
  press("back", () => history.back());
  press("file-previous", () => setFile(state.index - 1));
  press("file-next", () => setFile(state.index + 1));
  for (const choice of ["keep", "remove", "undecided"]) {
    press(choice, () => markCurrent((id) => ({ choices: { [id]: choice } })));
  }
  press("keep-only", () => markCurrent((id) => ({ keep: id })));
  press("undo", undo);
  press("group-previous", previousGroup);
  press("group-next", nextGroup);
  press("again", () => {
    const { group, action, body } = state.pending;
    save(group, action, body);
  });
  press("forget", () => {
    state.pending = null;
    render();
  });
  press("viewer-close", () => history.back());
  press("viewer-previous", () => setFile(state.index - 1));
  press("viewer-next", () => setFile(state.index + 1));
  press("zoom-in", () => zoomBy(1.5));
  press("zoom-out", () => zoomBy(1 / 1.5));
}

function listen() {
  byId("pair-form").addEventListener("submit", submitCode);
  listenToButtons();
  watchStage();
  const stage = byId("viewer-stage");
  stage.addEventListener("pointerdown", fingerDown);
  stage.addEventListener("pointermove", fingerMove);
  stage.addEventListener("pointerup", fingerUp);
  stage.addEventListener("pointercancel", fingerUp);
  byId("viewer-picture").addEventListener("load", () => drawZoom());
  document.addEventListener("keydown", onKey);
  window.addEventListener("resize", () => {
    view = { ...FIT };
    drawZoom();
  });
  window.addEventListener("popstate", () => {
    if (!byId("viewer").hidden) hideViewer();
    else if (state.view === "review") showStart();
  });
  window.addEventListener("hashchange", pairFromAddress);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.view !== "loading") refresh();
  });
}

// --- the beginning ---

// The code of the QR picture is used once and taken out of the address and the history.
function takeCode() {
  const code = codeFromHash(location.hash);
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  return code;
}

function pairFromAddress() {
  const code = takeCode();
  if (code) pair(code);
}

async function loadStrings() {
  for (let attempt = 0; ; attempt += 1) {
    try {
      const answer = await fetch("/strings.json", { cache: "no-store" });
      const all = await answer.json();
      return all[root.lang.split("-")[0]] || all.en;
    } catch {
      await wait(retryDelay(attempt));
    }
  }
}

async function begin() {
  const code = takeCode();
  strings = await loadStrings();
  applyTexts();
  listen();
  if (code) {
    await pair(code);
    return;
  }
  const { error } = await api("GET", "/api/state");
  if (error === "not_paired") toPair("");
  else if (error === "lost") reconnect();
  else await showStart();
}

begin();
