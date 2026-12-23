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

// Free up space: pick all senders on the page, and say how much is picked.
const picks = document.querySelector("form[data-pick]");
picks?.addEventListener("change", (e) => {
  const boxes = [...picks.querySelectorAll("[name=sender]")];
  const all = picks.querySelector("[data-all]");
  if (e.target === all) boxes.forEach((box) => (box.checked = all.checked));
  const on = boxes.filter((box) => box.checked);
  all.checked = on.length === boxes.length;
  all.indeterminate = on.length > 0 && !all.checked;
  const emails = on.reduce((n, box) => n + Number(box.closest("tr").cells[1].textContent.replace(/\D/g, "")), 0);
  picks.querySelector("[data-picked]").textContent = on.length
    ? `${on.length} sender${on.length === 1 ? "" : "s"}, ${emails.toLocaleString("en-US")} email${emails === 1 ? "" : "s"}. Nothing moves yet.`
    : "Pick one or more senders. You see the full list before anything moves.";
});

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
