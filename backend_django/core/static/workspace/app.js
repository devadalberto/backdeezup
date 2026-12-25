// Small conveniences. Every page also works without this file.
document.documentElement.classList.add("js");

// Filters apply as soon as they change.
document.addEventListener("change", (e) => {
  const form = e.target.closest("form[data-auto]");
  if (form && e.target.type !== "search") form.requestSubmit();
});

// Leave empty filters out of the address.
document.addEventListener("submit", (e) => {
  if (e.target.method !== "get") return;
  for (const el of e.target.elements) if (el.name && !el.value) { el.disabled = true; el.dataset.empty = ""; }
});
addEventListener("pageshow", () => document.querySelectorAll("form [data-empty]").forEach((el) => { el.disabled = false; delete el.dataset.empty; }));

// Open a message or file next to the list, so the list keeps its place.
const pane = document.getElementById("pane");
let loading;

async function open(link) {
  loading?.abort();
  loading = new AbortController();
  const signal = loading.signal;
  try {
    const response = await fetch(link.href, { headers: { "X-Pane": "1" }, signal });
    if (!response.ok || response.redirected) throw new Error(response.status);
    pane.innerHTML = await response.text();
  } catch (error) {
    if (error.name !== "AbortError") location.assign(link.href);
    return;
  }
  pane.scrollTop = 0;
  document.querySelectorAll(".list [data-pane][aria-current]").forEach((a) => a.removeAttribute("aria-current"));
  const id = new URL(link.href).pathname;
  document.querySelectorAll(".list [data-pane]").forEach((a) => {
    if (new URL(a.href).pathname === id) a.setAttribute("aria-current", "true");
  });
}

document.addEventListener("click", (e) => {
  const link = e.target.closest("a[data-pane]");
  if (!link || !pane?.offsetParent || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  // A result opened from the search page stays a search page when reloaded.
  if (!document.body.classList.contains("search")) history.replaceState(null, "", link.href);
  open(link);
});

// Up and down move through the list.
document.addEventListener("keydown", (e) => {
  if (!["ArrowDown", "ArrowUp"].includes(e.key) || !e.target.matches?.(".list [data-pane]")) return;
  const links = [...document.querySelectorAll(".list [data-pane]")];
  const next = links[links.indexOf(e.target) + (e.key === "ArrowDown" ? 1 : -1)];
  if (next) { e.preventDefault(); next.focus(); }
});

// Look at photos and videos without leaving the page.
let viewer, shown;

function show(tile) {
  if (!tile) return;
  shown = tile;
  if (!viewer) {
    viewer = document.createElement("dialog");
    viewer.className = "viewer";
    viewer.setAttribute("aria-label", "Photo viewer");
    viewer.innerHTML = '<p></p><button class="close" aria-label="Close">&times;</button><button class="prev" aria-label="Previous">&lsaquo;</button><div></div><button class="next" aria-label="Next">&rsaquo;</button>';
    document.body.append(viewer);
    viewer.querySelector(".close").onclick = () => viewer.close();
    viewer.querySelector(".prev").onclick = () => step(-1);
    viewer.querySelector(".next").onclick = () => step(1);
    viewer.addEventListener("close", () => { viewer.querySelector("div").replaceChildren(); shown.focus(); });
    viewer.addEventListener("keydown", (e) => {
      if (e.target.tagName === "VIDEO") return;
      if (e.key === "ArrowLeft") step(-1);
      if (e.key === "ArrowRight") step(1);
    });
  }
  const media = document.createElement(tile.dataset.photo === "video" ? "video" : "img");
  media.src = tile.href;
  if (media.tagName === "VIDEO") media.controls = media.autoplay = true;
  else media.alt = tile.title;
  viewer.querySelector("p").textContent = tile.title;
  viewer.querySelector("div").replaceChildren(media);
  if (!viewer.open) viewer.showModal();
}

function step(by) {
  const tiles = [...document.querySelectorAll("[data-photo]")];
  show(tiles[tiles.indexOf(shown) + by]);
}

document.addEventListener("click", (e) => {
  const tile = e.target.closest("[data-photo]");
  if (!tile || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.preventDefault();
  show(tile);
});

// Every table sorts by any column. One split over pages has links in its headings, because the server has to
// sort the whole list. All others are sorted here, also when they are loaded or refreshed later.
const sorted = new Map(); // by the table's name, so the order survives a refresh: { column, down }
const byText = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

// What a cell sorts by: data-sort where the text reads differently, like "Yesterday" or "2 MB".
function sortValue(row, column) {
  const cell = row.cells[column], text = (cell?.dataset.sort ?? cell?.textContent ?? "").trim();
  const plain = text.replace(/,(?=\d{3})/g, "").replace(/%$/, "");
  return text && !isNaN(plain) ? Number(plain) : text;
}

function compare(a, b, down) {
  if (a === "" || b === "") return (a === "") - (b === ""); // nothing to sort by: last in both directions
  const order = typeof a === "number" && typeof b === "number" ? a - b : byText.compare(a, b);
  return down ? -order : order;
}

const tableName = (table) => table.closest("[aria-label]")?.getAttribute("aria-label");

function sortTable(table) {
  const by = sorted.get(tableName(table));
  if (!by) return;
  [...table.tHead.rows[0].cells].forEach((th, i) => {
    if (i === by.column) th.setAttribute("aria-sort", by.down ? "descending" : "ascending");
    else th.removeAttribute("aria-sort");
  });
  const body = table.tBodies[0], rows = [...body.rows];
  const values = new Map(rows.map((row) => [row, sortValue(row, by.column)]));
  const next = [...rows].sort((a, b) => compare(values.get(a), values.get(b), by.down));
  if (next.some((row, i) => row !== rows[i])) body.append(...next);
}

function makeSortable() {
  for (const table of document.querySelectorAll("table.t")) {
    if (table.tHead.querySelector("a")) continue;
    if (!table.tHead.querySelector("button")) for (const th of table.tHead.rows[0].cells) {
      if (th.querySelector(".sr")) continue; // a column of buttons
      const button = document.createElement("button");
      button.type = "button";
      button.append(...th.childNodes);
      th.append(button);
    }
    sortTable(table);
  }
}

document.addEventListener("click", (e) => {
  const th = e.target.closest("table.t thead button")?.closest("th");
  if (!th) return;
  const table = th.closest("table"), column = th.cellIndex, now = sorted.get(tableName(table));
  const numbers = [...table.tBodies[0].rows].some((row) => typeof sortValue(row, column) === "number");
  sorted.set(tableName(table), { column, down: now?.column === column ? !now.down : numbers });
  sortTable(table);
});

makeSortable();
new MutationObserver(makeSortable).observe(document.getElementById("main"), { childList: true, subtree: true });

// Lists with boxes: pick all senders on the page or on every page, and say how much is picked. Picks stay when the list is sorted,
// filtered or turned to another page. They are handed over only by those clicks, so an old pick never comes back.
// With data-pick="keep" they are also there again when the next page didn't open. When it did, it drops them.
if (/^\/space\/\d+\/$/.test(location.pathname)) sessionStorage.removeItem("backdeezup-picks");
const picks = document.querySelector("form[data-pick]");
if (picks) {
  const HANDOVER = "backdeezup-picks", all = picks.querySelector("[data-all]"), elsewhere = new Map();
  const every = picks.querySelector("[data-every]"); // the box for all pages
  const boxes = [...picks.querySelectorAll("[name=sender]")];
  const here = new Map(boxes.map((box) => [box.value, box]));
  const filters = new URLSearchParams(location.search); // which senders "every" means
  ["page", "order", "rows"].forEach((name) => filters.delete(name));
  let whole = false; // every sender these filters let through is picked
  const what = ["group", "important"].map((name) => picks.elements[name]?.value ?? "").join(); // other mail, other picks
  const count = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;
  const emails = (box) => Number(box.closest("tr").cells[1].textContent.replace(/\D/g, ""));
  const picked = () => [...elsewhere, ...boxes.filter((box) => box.checked).map((box) => [box.value, emails(box)])];

  const show = () => {
    const on = picked(), ticked = on.length - elsewhere.size;
    if (all) {
      all.checked = ticked > 0 && ticked === boxes.length;
      all.indeterminate = ticked > 0 && !all.checked;
    }
    if (every) every.checked = whole &&= ticked === boxes.length;
    picks.querySelectorAll("[type=hidden][name=sender]").forEach((field) => field.remove());
    for (const sender of elsewhere.keys()) picks.append(Object.assign(document.createElement("input"), { type: "hidden", name: "sender", value: sender }));
    const status = picks.querySelector("[data-picked]");
    if (!status) return;
    status.dataset.none ??= status.textContent;
    status.textContent = on.length
      ? `${count(on.length, "sender")}, ${count(on.reduce((n, [, mail]) => n + mail, 0), "email")}. ${elsewhere.size ? `${elsewhere.size.toLocaleString("en-US")} of these senders ${elsewhere.size === 1 ? "is" : "are"} on another page. ` : ""}${status.dataset.picked}`
      : status.dataset.none;
    picks.querySelector("[data-clear]").hidden = !on.length;
  };

  const handOver = () => sessionStorage.setItem(HANDOVER, JSON.stringify({ what, picked: picked(), whole: whole && filters.toString() }));
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[href]");
    if (picks.contains(link) && link.pathname === location.pathname && !e.button && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) handOver();
  });
  document.addEventListener("submit", (e) => { if (e.target.matches("[data-auto], [data-pick=keep]")) handOver(); });

  // Asked for when needed: the exact senders are listed, so what is counted here is what gets sent.
  async function pickEvery(on) {
    every.disabled = true;
    try {
      const response = await fetch(`?${new URLSearchParams([...filters, ["picks", "1"]])}`);
      if (!response.ok || response.redirected) throw new Error(response.status);
      for (const [sender, mail] of (await response.json()).picks) {
        if (here.has(sender)) here.get(sender).checked = on;
        else if (on) elsewhere.set(sender, mail);
        else elsewhere.delete(sender);
      }
      whole = on;
      show();
    } catch {
      show();
      picks.querySelector("[data-picked]").textContent = "Couldn't get the full list, so nothing changed. Try again.";
    }
    every.disabled = false;
  }
  if (every) every.closest("label").hidden = false;

  picks.addEventListener("change", (e) => {
    if (e.target === every) return pickEvery(every.checked);
    if (e.target === all) boxes.forEach((box) => (box.checked = all.checked));
    show();
  });
  picks.querySelector("[data-clear]")?.addEventListener("click", () => {
    elsewhere.clear();
    whole = false;
    boxes.forEach((box) => (box.checked = false));
    show();
  });

  const handed = JSON.parse(sessionStorage.getItem(HANDOVER) || "null");
  sessionStorage.removeItem(HANDOVER);
  if (handed?.what === what) {
    whole = handed.whole === filters.toString();
    for (const [sender, mail] of handed.picked) {
      if (here.has(sender)) here.get(sender).checked = true;
      else elsewhere.set(sender, mail);
    }
  }
  addEventListener("pageshow", show); // after the browser has put back what was ticked
}

// Work in progress: update the numbers, and load the page again when it ends.
const live = document.querySelector("[data-live]");
if (live) setInterval(async () => {
  try {
    const response = await fetch(location.href);
    const next = new DOMParser().parseFromString(await response.text(), "text/html").querySelector("[data-live]");
    if (!next) return location.reload();
    const parts = next.querySelectorAll("[data-part]");
    live.querySelectorAll("[data-part]").forEach((el, i) => el.replaceWith(parts[i]));
  } catch { /* the server is restarting; try again next time */ }
}, 3000);
