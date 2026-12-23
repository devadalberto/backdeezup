// The rule builder: condition lines, the Gmail search they make, and saving. Uses ops.js.
const FIELDS = JSON.parse(document.getElementById("fields").textContent);
const JOINS = [{ value: "AND", label: "and" }, { value: "OR", label: "or" }];
const any = (field, ...values) => values.map((v, i) => [field, "contains", v, i < values.length - 1 ? "OR" : "AND"]);
const none = (field, ...values) => values.map((v) => [field, "not_contains", v, "AND"]);
const EXAMPLES = [
  ["LinkedIn, about jobs", "label", "work/jobs", 0, [["sender", "contains", "linkedin.com", "AND"], ...any("subject", "job", "recruiter", "applied", "hiring", "interview", "offer")]],
  ["LinkedIn, everything else", "trash", "", 30, [["sender", "contains", "linkedin.com", "AND"], ...none("subject", "job", "recruiter", "applied", "interview")]],
  ["Job boards", "label", "work/jobs", 0, any("sender", "monster.com", "indeed.com", "glassdoor.com", "ziprecruiter.com", "dice.com")],
  ["Recruiters", "label", "work/recruiters", 0, any("subject", "opportunity", "recruiter", "I came across", "your background", "your profile")],
  ["Marketing platforms", "trash", "", 30, any("sender", "mailchimp.com", "hubspot.com", "salesforce.com", "constantcontact.com", "marketo.com")],
  ["Newsletters", "trash", "", 30, [["body", "contains", "unsubscribe", "AND"], ...none("subject", "receipt", "order")]],
  ["No-reply senders", "trash", "", 60, any("sender", "no-reply", "noreply", "donotreply")],
  ["Social notifications", "trash", "", 30, [["category", "equals", "social", "AND"]]],
  ["Promotions", "trash", "", 30, [["category", "equals", "promotions", "AND"]]],
];

const rule = document.getElementById("rule"), lines = document.getElementById("conditions"), query = document.getElementById("query");
const { name: title, description, action: does, label_name: label, min_age_days: age, enabled } = rule.elements;
let asked = 0;

function fill(select, options, value) {
  select.replaceChildren(...options.map((o) => new Option(o.label, o.value, false, o.value === value)));
}

function choice(options, value, name) {
  const select = make("select");
  fill(select, options, value);
  select.setAttribute("aria-label", name);
  return select;
}

function add(field = "sender", test = "contains", value = "", join = "AND") {
  const line = make("div", "", "cond"), input = make("input"), remove = make("button", "×", "btn sq");
  const look = choice(FIELDS, field, "Look at"), how = choice([], "", "Test");
  const match = (wanted) => {
    fill(how, FIELDS.find((f) => f.value === look.value).tests, wanted);
    input.disabled = look.value === "has_attachment"; // yes or no says it all
    if (input.disabled) input.value = "";
  };
  input.value = value;
  input.setAttribute("aria-label", "Value");
  look.onchange = () => { match(how.value); preview(); };
  match(test);
  remove.type = "button";
  remove.setAttribute("aria-label", "Remove this condition");
  remove.onclick = () => { line.remove(); preview(); };
  line.append(look, how, input, choice(JOINS, join, "Join to the next line with"), remove);
  lines.append(line);
}

const conditions = () => [...lines.children].map((line, i) => {
  const [field, operator, value, logic] = [...line.children].map((el) => el.value.trim());
  return { order: i + 1, field, operator, value, logic };
});

async function preview() {
  const mine = ++asked, list = conditions();
  let text = "Add a condition to see it.";
  if (list.length) {
    try {
      const { data } = await api("/api/gmail/rule-builder/preview", { conditions: list });
      text = data.error || data.query;
    } catch { text = "No answer from the server."; }
  }
  if (mine === asked) query.textContent = text;
}

const showLabel = () => (label.parentElement.hidden = does.value !== "label");

for (const [name, action, tag, days, list] of EXAMPLES) {
  const button = make("button", name), what = action === "trash" ? `Trash after ${days} days` : `Label ${tag}`;
  button.type = "button";
  button.append(make("span", what));
  button.onclick = () => {
    title.value = name;
    does.value = action;
    label.value = tag;
    age.value = days;
    showLabel();
    lines.replaceChildren();
    list.forEach((line) => add(...line));
    preview();
  };
  document.getElementById("examples").append(button);
}

does.addEventListener("change", showLabel);
lines.addEventListener("input", preview);
document.getElementById("add").onclick = () => { add(); preview(); };
document.getElementById("clear").onclick = () => { lines.replaceChildren(); preview(); };
rule.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const { ok, data } = await api("/api/gmail/rule-builder/save", {
      name: title.value.trim(), description: description.value, action: does.value, label_name: label.value,
      min_age_days: Number(age.value) || 0, enabled: enabled.checked, conditions: conditions(),
    });
    report(ok ? "Rule saved" : "Not saved", ok ? `${data.name} is in the list below. Use Count matches there to see how much mail it finds.` : data, ok);
    if (ok) await refresh("rules");
  } catch (error) { report("Not saved", `No answer from the server. ${error.message}`, false); }
});
add();
