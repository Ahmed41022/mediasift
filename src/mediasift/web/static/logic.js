// What the page decides without a screen, so that it can be tested without one.

export const PAGE_SIZE = 60; // files in one answer about a group
export const LIST_SIZE = 9; // files of each group in a list of groups
export const CODE_LENGTH = 8;
export const MOST_ZOOM = 6;

export const KIND_KEYS = {
  exact: "kind.exact",
  similar_image: "kind.similar_image",
  burst: "kind.burst",
  similar_video: "kind.similar_video",
  video_clip: "kind.video_clip",
  similar_audio: "kind.similar_audio",
  voice_note: "kind.voice_note",
  audio_tags: "kind.audio_tags",
};

export const MARKS = {
  keep: { sign: "✓", key: "mark.keep" },
  remove: { sign: "✗", key: "mark.remove" },
  undecided: { sign: "?", key: "mark.undecided" },
};

// --- pairing ---

export function plainCode(text) {
  return String(text).toUpperCase().replace(/[\s-]+/g, "");
}

// The code in "#K7MP-4XQ2", or null when the address holds none.
export function codeFromHash(hash) {
  const code = plainCode(String(hash).replace(/^#/, ""));
  return code.length === CODE_LENGTH && /^[0-9A-Z]+$/.test(code) ? code : null;
}

// --- words and numbers ---

// The pieces of a sentence with {names}; what is filled in is marked, to be isolated.
export function pieces(template, values = {}) {
  return String(template)
    .split(/(\{[a-z_]+\})/)
    .filter((part) => part !== "")
    .map((part) => {
      const name = /^\{([a-z_]+)\}$/.exec(part);
      return name && name[1] in values
        ? { text: String(values[name[1]]), filled: true }
        : { text: part, filled: false };
    });
}

export function sentence(template, values) {
  return pieces(template, values)
    .map((piece) => piece.text)
    .join("");
}

// Sizes as the window writes them, so that the phone and the PC show the same.
export function formatSize(bytes) {
  let value = Number(bytes);
  if (value < 1024) return `${Math.trunc(value)} B`;
  for (const unit of ["KiB", "MiB", "GiB"]) {
    value /= 1024;
    if (value < 1024) return `${value.toFixed(1)} ${unit}`;
  }
  return `${(value / 1024).toFixed(1)} TiB`;
}

export function formatTime(seconds) {
  const whole = Math.max(0, Math.floor(seconds));
  const two = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor(whole / 60) % 60;
  return hours
    ? `${hours}:${two(minutes)}:${two(whole % 60)}`
    : `${minutes}:${two(whole % 60)}`;
}

// Year first, in the phone's own time: read the same way in every language.
export function formatDate(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const two = (n) => String(n).padStart(2, "0");
  const day = `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
  return `${day} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

export function formatBitrate(bits) {
  return `${Math.round(bits / 1000)} kbps`;
}

export function formatRate(fps) {
  return String(Math.round(fps * 100) / 100);
}

export function markOf(member) {
  return member.decision === "keep" || member.decision === "remove"
    ? member.decision
    : "undecided";
}

// --- groups and their files ---

// A group as the page keeps it: a place for every file, filled as answers arrive.
export function newGroup(data) {
  const group = { id: data.id, kind: data.kind, count: data.count, slots: [] };
  applyPage(group, data);
  return group;
}

export function applyPage(group, data) {
  if (data.count !== group.count) group.slots = [];
  group.count = data.count;
  group.kind = data.kind;
  group.reclaimable = data.reclaimable;
  group.undo = data.undo;
  data.members.forEach((member, at) => {
    group.slots[data.from + at] = member;
  });
}

// A decision can change any file of the group: what is not in the answer is asked for again.
export function applyDecision(group, data) {
  group.slots = [];
  applyPage(group, data);
}

export function forgetFar(group) {
  if (group.slots.length > LIST_SIZE) group.slots.length = LIST_SIZE;
}

export function pageStart(index) {
  return index - (index % PAGE_SIZE);
}

// The starts of the answers to ask for so that the files from..to (not included) are there.
export function missingPages(group, from, to) {
  const starts = new Set();
  for (let at = Math.max(0, from); at < Math.min(to, group.count); at += 1) {
    if (!group.slots[at]) starts.add(pageStart(at));
  }
  return [...starts];
}

// Which small pictures to show: `size` of them around the current one, however many there are.
export function stripRange(index, count, size = 9) {
  const from = Math.max(0, Math.min(index - Math.floor(size / 2), count - size));
  return [from, Math.min(count, from + size)];
}

// The new groups of an answer behind the ones that are there; none twice.
export function appendGroups(list, groups) {
  const known = new Set(list.map((group) => group.id));
  return list.concat(groups.filter((data) => !known.has(data.id)).map(newGroup));
}

export function nameOfFile(group, id) {
  const found = group.slots.find((member) => member && member.id === id);
  return found ? found.name : null;
}

// True when every file is known and marked as the wish asks: nothing left to send.
export function isDone(group, wish) {
  const members = [];
  for (let at = 0; at < group.count; at += 1) {
    if (!group.slots[at]) return false;
    members.push(group.slots[at]);
  }
  if ("keep" in wish) {
    return members.every((m) => m.decision === (m.id === wish.keep ? "keep" : "remove"));
  }
  return Object.entries(wish.choices).every(([id, choice]) =>
    members.some((m) => String(m.id) === id && m.decision === choice),
  );
}

// Times spread over a video, none at its very start or end.
export function pictureTimes(duration, many = 5) {
  if (!(duration > 0)) return [];
  return Array.from({ length: many }, (_, at) =>
    Number(((duration * (at + 0.5)) / many).toFixed(3)),
  );
}

export function picturePath(group, file, size, at = null) {
  const time = at === null ? "" : `&at=${at.toFixed(3)}`;
  return `/api/groups/${group}/files/${file}/picture?size=${size}${time}`;
}

// --- hands and keys ---

// 1 to the next file, -1 to the one before, 0 when it was no swipe. "Next" lies where
// reading goes, so the finger moves against it.
export function swipeStep(dx, dy, rtl) {
  if (Math.abs(dx) < 50 || Math.abs(dx) < 1.5 * Math.abs(dy)) return 0;
  return dx < 0 !== rtl ? 1 : -1;
}

export function keyStep(key, rtl) {
  if (key !== "ArrowLeft" && key !== "ArrowRight") return 0;
  return (key === "ArrowRight") !== rtl ? 1 : -1;
}

// --- zoom: `view` is {scale, x, y} about the middle of the box ---

export const FIT = Object.freeze({ scale: 1, x: 0, y: 0 });

export function clampView(view, picture, box) {
  const scale = Math.min(Math.max(view.scale, 1), MOST_ZOOM);
  const within = (value, shown, room) => {
    const most = Math.max(0, (shown * scale - room) / 2);
    return Math.min(Math.max(value, -most), most) || 0;
  };
  return {
    scale,
    x: within(view.x, picture.width, box.width),
    y: within(view.y, picture.height, box.height),
  };
}

// Zoom to `scale` and leave the point (px, py), from the middle of the box, where it is.
export function zoomAt(view, scale, px, py, picture, box) {
  const next = Math.min(Math.max(scale, 1), MOST_ZOOM);
  const factor = next / view.scale;
  const moved = { scale: next, x: px - (px - view.x) * factor, y: py - (py - view.y) * factor };
  return clampView(moved, picture, box);
}

export function doubleTap(view, px, py, picture, box) {
  return view.scale > 1 ? { ...FIT } : zoomAt(view, 2.5, px, py, picture, box);
}

// --- trying again ---

export function retryDelay(attempt) {
  return Math.min(1000 * 2 ** attempt, 10000);
}

// --- pictures in memory ---

const PASSING = new Set(["busy", "lost"]);

// Fetches the pictures the screen wants, a few at a time, and keeps only a few in memory.
export class PictureStore {
  constructor({ load, revoke, changed, atOnce = 4, room = 72, later = setTimeout }) {
    Object.assign(this, { load, revoke, changed, atOnce, room, later });
    this.entries = new Map(); // by path, the least lately wanted first
    this.wanted = new Map(); // path -> weight, the most urgent first
  }

  get(path) {
    return this.entries.get(path) || null;
  }

  // What the screen shows now, as [path, weight]. What is no longer wanted is not fetched.
  want(list) {
    this.wanted = new Map(list);
    for (const [path, entry] of this.entries) {
      if (entry.state === "loading" && !this.wanted.has(path)) {
        entry.abort.abort();
        this.entries.delete(path);
      }
    }
    for (const path of this.wanted.keys()) {
      const entry = this.entries.get(path);
      if (entry) {
        this.entries.delete(path);
        this.entries.set(path, entry);
      }
    }
    this.trim();
    this.fill();
  }

  // After the connection is back: what failed for a passing reason is fetched again.
  retry() {
    for (const [path, entry] of this.entries) {
      if (entry.state === "failed" && PASSING.has(entry.error)) this.entries.delete(path);
    }
    this.fill();
  }

  clear() {
    for (const entry of this.entries.values()) this.drop(entry);
    this.entries.clear();
    this.wanted.clear();
  }

  drop(entry) {
    if (entry.abort) entry.abort.abort();
    if (entry.url) this.revoke(entry.url);
  }

  fill() {
    let busy = 0;
    for (const entry of this.entries.values()) busy += entry.state === "loading" ? 1 : 0;
    for (const path of this.wanted.keys()) {
      if (busy >= this.atOnce) return;
      if (!this.entries.has(path)) {
        this.fetch(path, 0);
        busy += 1;
      }
    }
  }

  fetch(path, attempt) {
    const entry = { state: "loading", abort: new AbortController() };
    this.entries.set(path, entry);
    this.load(path, entry.abort.signal).then((result) => {
      if (this.entries.get(path) !== entry) {
        if (result.url) this.revoke(result.url);
        return;
      }
      if (result.url) {
        Object.assign(entry, { state: "ready", url: result.url, abort: null });
      } else {
        Object.assign(entry, { state: "failed", error: result.error, abort: null });
        if (result.error === "busy") this.again(path, entry, attempt);
      }
      this.trim();
      this.fill();
      this.changed(path, entry);
    });
  }

  again(path, entry, attempt) {
    this.later(() => {
      if (this.entries.get(path) !== entry) return;
      this.entries.delete(path);
      if (this.wanted.has(path)) this.fetch(path, attempt + 1);
    }, retryDelay(attempt));
  }

  trim() {
    const weight = (path) => this.wanted.get(path) || (path.includes("size=1600") ? 12 : 1);
    let total = 0;
    for (const path of this.entries.keys()) total += weight(path);
    for (const [path, entry] of this.entries) {
      if (total <= this.room) return;
      if (this.wanted.has(path)) continue;
      total -= weight(path);
      this.drop(entry);
      this.entries.delete(path);
    }
  }
}
