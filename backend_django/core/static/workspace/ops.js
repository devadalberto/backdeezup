// The operations pages: buttons that call the API, ask first when something can be removed, and say what happened.
const make = (tag, text = "", css = "") => Object.assign(document.createElement(tag), { textContent: text, className: css });
const words = (key) => key.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());

async function api(url, body) {
  const headers = { "X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value };
  if (body) headers["Content-Type"] = "application/json";
  const response = await fetch(url, { method: "POST", headers, body: body && JSON.stringify(body) });
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { detail: response.ok ? text : `The server answered ${response.status}.` }; }
  return { ok: response.ok && !data.error && !data.blocked, data };
}

function report(title, data, ok = true) {
  let box = document.getElementById("result");
  if (!box) {
    box = make("section", "", "panel result");
    box.id = "result";
    box.setAttribute("role", "status");
    document.getElementById("main").append(box);
  }
  const head = make("div", "", "ph"), close = make("button", "Close", "btn");
  close.onclick = () => box.remove();
  head.append(make("h2", title, ok ? "" : "bad"), close);
  const body = make("div", "", "pad");
  const said = typeof data === "string" ? data : data?.error || data?.reason || data?.message || data?.detail;
  if (typeof said === "string") body.append(make("p", said));
  if (data && typeof data === "object") {
    const rows = Array.isArray(data) ? [] : Object.entries(data).filter(([, v]) => v !== said && ["string", "number", "boolean"].includes(typeof v));
    if (rows.length) {
      const list = make("dl", "", "facts");
      for (const [key, value] of rows) {
        const row = make("div");
        row.append(make("dt", words(key)), make("dd", value === true ? "Yes" : value === false ? "No" : value.toLocaleString("en-US")));
        list.append(row);
      }
      body.append(list);
    }
    if (Array.isArray(data) && !data.length) body.append(make("p", "Nothing to do."));
    const more = make("details", "", "raw");
    more.append(make("summary", "Full answer"), make("pre", JSON.stringify(data, null, 2)));
    more.open = Array.isArray(data) && data.length > 0;
    body.append(more);
  }
  box.replaceChildren(head, body);
}

// Resolves to true only when the person confirms, and has typed the word or number asked for.
function ask({ title, text, yes, type }) {
  return new Promise((done) => {
    const dialog = make("dialog", "", "ask"), form = make("form"), acts = make("div", "", "acts");
    const go = make("button", yes, "btn danger"), stop = make("button", "Cancel", "btn");
    stop.type = "button";
    stop.onclick = () => dialog.close();
    form.append(make("h2", title), make("p", text));
    dialog.setAttribute("aria-label", title);
    if (type) {
      const label = make("label", `Type ${type} to confirm`, "field"), input = make("input");
      input.autocomplete = "off";
      input.oninput = () => (go.disabled = input.value.trim() !== type);
      go.disabled = true;
      label.append(input);
      form.append(label);
    }
    let sure = false;
    form.onsubmit = (e) => { e.preventDefault(); sure = true; dialog.close(); };
    dialog.addEventListener("close", () => { dialog.remove(); done(sure); });
    acts.append(stop, go);
    form.append(acts);
    dialog.append(form);
    document.body.append(dialog);
    dialog.showModal();
    (type ? form.querySelector("input") : stop).focus();
  });
}

// Bring parts of this page up to date without losing what is typed elsewhere on it.
async function refresh(ids) {
  const response = await fetch(location.href);
  if (!response.ok || response.redirected) return;
  const page = new DOMParser().parseFromString(await response.text(), "text/html");
  for (const id of ids.split(" ")) {
    const part = page.getElementById(id);
    if (part) document.getElementById(id)?.replaceChildren(...part.childNodes);
  }
}

document.addEventListener("click", async (e) => {
  const button = e.target.closest("button[data-call]");
  if (!button) return;
  const { call, fields, title, text, yes, type, after } = button.dataset, name = button.textContent.trim();
  const url = new URL(call, location.href);
  for (const id of fields?.split(" ") || []) {
    const field = document.getElementById(id), value = field.value || field.defaultValue; // emptied means the usual amount
    if (value) url.searchParams.set(field.name, value);
  }
  if (title && !(await ask({ title, text, yes, type }))) return;
  button.disabled = true;
  report(`${name}: working`, "This can take a while. You can leave this page open.");
  try {
    const { ok, data } = await api(url);
    report(ok ? `${name}: done` : `${name}: didn't work`, data, ok);
    if (after) await refresh(after);
  } catch (error) {
    report(`${name}: didn't work`, `No answer from the server. ${error.message}`, false);
  } finally {
    button.disabled = false;
  }
});

// Forms that ask first.
document.addEventListener("submit", async (e) => {
  const { title, text, yes } = e.target.dataset;
  if (!title) return;
  e.preventDefault();
  if (await ask({ title, text, yes })) e.target.submit();
});

// Parts that keep themselves up to date.
for (const el of document.querySelectorAll("[data-poll]")) {
  const load = async () => {
    if (document.hidden) return;
    try {
      const response = await fetch(el.dataset.poll);
      if (response.ok && !response.redirected) el.innerHTML = await response.text();
    } catch { /* the server is restarting; try again next time */ }
  };
  load();
  setInterval(load, el.dataset.every * 1000);
}
