// Photo review: one item at a time, by button or key. Uses ops.js.
const kind = document.getElementById("review").dataset.kind, stage = document.getElementById("stage"), heading = document.getElementById("name");
const buttons = [...document.querySelectorAll("[data-choice]")], undo = document.getElementById("undo");
const past = [], tally = { keep: 0, delete: 0, skip: 0 };
let item, left = 0, busy = true;

function state(working) {
  busy = working;
  buttons.forEach((b) => (b.disabled = working || !item));
  undo.disabled = working || !past.length;
  document.getElementById("tally").textContent = past.length ? `This visit: ${tally.keep} to keep, ${tally.delete} not to keep, ${tally.skip} skipped.` : "";
}

async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`The server answered ${response.status}.`);
  return response.json();
}

function render() {
  document.getElementById("left").textContent = `${left.toLocaleString("en-US")} undecided`;
  heading.textContent = item ? item.title || "Untitled" : "That was the last one";
  const src = item?.url || item?.sources?.[0]?.src;
  if (!src) return stage.replaceChildren(make("p", item ? "No preview" : "Items you skipped stay undecided. Reload the page to see them again.", "dim"));
  const media = make(kind === "image" ? "img" : "video");
  media.src = src;
  if (kind === "image") { media.alt = item.title; media.onerror = () => media.replaceWith(make("p", "This picture can't be shown here.", "dim")); }
  else media.controls = true;
  stage.replaceChildren(media);
}

async function next() {
  state(true);
  try {
    // Skipped items stay undecided, so ask for the one after the last skipped.
    const skipped = past.filter((p) => p.choice === "skip").map((p) => p.item.id);
    const found = await get(`/api/vault/next-undecided?item_type=${kind}&after=${Math.max(0, ...skipped)}`);
    item = found.done ? null : found;
    left = found.left;
    render();
  } catch (error) { report("Couldn't load the next one", error.message, false); }
  state(false);
}

async function save(target, action) {
  const { ok, data } = await api("/api/vault/decide", { item_type: kind, item_id: target.id, action });
  if (!ok) throw new Error(data.error || data.detail);
}

async function choose(choice) {
  if (busy || !item) return;
  state(true);
  try {
    if (choice !== "skip") await save(item, choice);
    past.push({ item, choice });
    tally[choice]++;
    await next();
  } catch (error) { report("Not saved", error.message, false); state(false); }
}

async function back() {
  if (busy || !past.length) return;
  state(true);
  const last = past.at(-1);
  try {
    if (last.choice !== "skip") {
      await save(last.item, "undecided");
      left++;
    }
    past.pop();
    tally[last.choice]--;
    item = last.item;
    render();
  } catch (error) { report("Not undone", error.message, false); }
  state(false);
}

buttons.forEach((b) => (b.onclick = () => choose(b.dataset.choice)));
undo.onclick = back;
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.target.matches("input, textarea, select, video")) return;
  const choice = { k: "keep", d: "delete", s: "skip", ArrowRight: "skip", " ": e.target.matches("button, a, summary") ? "" : "skip" }[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (choice) { e.preventDefault(); choose(choice); }
  else if (e.key.toLowerCase() === "z") back();
});
next();
