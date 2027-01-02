// The order desk's screens. No framework and no build step: every value reaches the page as text, never as HTML.

const app = document.getElementById("app");
const SOURCE = "https://github.com/omarbelguith/order-desk-agent";
let me = null, master = null, timer = null, filter = "all", about = { public: false }, play = null, turn = 0;

function h(tag, attributes, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes || {})) {
    if (value == null || value === false) continue;
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name in element && name !== "list" && typeof value !== "string") element[name] = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.flat(3).filter((c) => c != null && c !== false).map((c) => (c instanceof Node ? c : String(c))));
  return element;
}

// The public demo gives every visitor a private copy. The server may lose it, so the browser remembers what was done.
const copy = {
  key: "orderdesk-demo",
  read() { try { return JSON.parse(localStorage.getItem(this.key)) || this.fresh(); } catch { return this.now || this.fresh(); } },
  write(value) { this.now = value; try { localStorage.setItem(this.key, JSON.stringify(value)); } catch { /* private window: this tab only */ } return value; },
  fresh() { return this.write({ visitor: [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join(""), state: "", did: [] }); },
  headers() { const { visitor, state } = this.read(); return { "X-Demo-Visitor": visitor, "X-Demo-State": state }; },
  note(path, body, response) {
    const mine = this.read(), state = response.headers.get("X-Demo-State");
    if (response.ok && state) this.write({ ...mine, state, did: [...mine.did, { login: me.login, path, body }] });
  },
};

async function call(path, options = {}) {
  const send = (to, more) => fetch(to, { ...more, headers: { ...more.headers, ...(about.public ? copy.headers() : {}) } });
  let response = await send(path, options);
  if (!about.public || response.status !== 428) return response;
  // This server does not have the copy as it was left: send what was done so far along with the request.
  const all = { did: copy.read().did, method: options.method || "GET", path, body: options.body };
  response = await send("/api/demo/again", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(all) });
  if (response.status !== 410) return response;
  copy.fresh();
  toast("The demo was updated, so you start with a fresh copy.");
  return send(path, options);
}

async function api(path, body, method) {
  const form = body instanceof FormData, content = body ? (form ? body : JSON.stringify(body)) : undefined;
  const response = await call("/api/" + path, { method: method || (body ? "POST" : "GET"), headers: body && !form ? { "Content-Type": "application/json" } : {}, body: content });
  if (about.public && body) copy.note("/api/" + path, content, response);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && me) { me = null; show(); }
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That did not work. Check the values and try again.");
  return data;
}

function toast(text) {
  const box = document.getElementById("toast");
  box.textContent = text;
  box.className = "on";
  clearTimeout(box.timer);
  box.timer = setTimeout(() => (box.className = ""), 6000);
}

function act(work) {
  return async (event) => {
    const button = event?.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null;
    if (button) button.disabled = true;
    try { await work(event); } catch (error) { toast(error.message); } finally { if (button) button.disabled = false; }
  };
}

// One question in a dialog. Resolves to the text, or null when the person changes their mind.
function ask(question, value = "", type = "text") {
  return new Promise((resolve) => {
    const input = h("input", { type, value: String(value), "aria-label": question, step: type === "number" ? "any" : null });
    const box = h("dialog", { onclose: () => { resolve(box.returnValue === "ok" ? input.value.trim() : null); box.remove(); } },
      h("form", { method: "dialog" }, h("h2", null, question), input,
        h("div", { class: "foot" }, h("button", { class: "main", value: "ok" }, "Save"), h("button", { value: "", formnovalidate: true }, "Cancel"))));
    document.body.append(box);
    box.showModal();
  });
}

const money = (n, digits = 2) => Number(n).toLocaleString("en-GB", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const count = (n) => Number(n).toLocaleString("en-GB");
const percent = (n) => (n == null ? "–" : Math.floor(n * 1000) / 10 + "%");
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const when = (t) => new Date(t).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const day = (t) => (t ? new Date(t + "T12:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "none");

const STATUS = {
  received: ["Waiting", ""], working: ["Being read", "watch"], review: ["Has questions", "ask"], ready: ["Ready to enter", "go"],
  shadow: ["Shadow, waiting for clerk", "watch"], compared: ["Shadow, compared", "watch"], writing: ["Being entered", "watch"],
  written: ["In the ERP", "go"], not_order: ["Not an order", ""], rejected: ["Rejected", ""], failed: ["Could not be read", "bad"],
};
const MODES = { shadow: "Shadow: only records", approve: "Approval: a clerk clicks", auto: "On its own when sure" };
const status = (o) => h("span", { class: "tag " + (o.different ? "bad" : STATUS[o.status][1]) }, o.different ? "Differs from clerk" : STATUS[o.status][0]);

// ---------- moving between screens ----------

function go(path) { history.pushState(null, "", path); show(); }
addEventListener("popstate", () => show());
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[href^='/']");
  if (!link || link.hasAttribute("download") || event.metaKey || event.ctrlKey) return;
  event.preventDefault();
  go(link.getAttribute("href"));
});

// Each call takes the next turn. A screen that was still loading when a later one began sees that and stays off the page.
async function show() {
  const mine = ++turn;
  clearTimeout(timer);
  const path = location.pathname;
  about = about.model ? about : await fetch("/api/demo").then((r) => r.json()).catch(() => about);
  if (mine !== turn) return;
  if (!me) {
    const person = await api("me").catch(() => null);
    if (mine !== turn) return;
    me = person;
    if (!me) return signIn();
  }
  const id = path.match(/^\/orders\/(\d+)$/)?.[1];
  const screen = id ? () => orderScreen(id) : { "/scorecard": scorecardScreen, "/log": logScreen, "/send": sendScreen }[path] || inboxScreen;
  try { await screen(); } catch (error) { if (mine === turn) frame(h("div", { class: "panel empty" }, h("strong", null, error.message), h("a", { href: "/" }, "Back to the inbox"))); }
}

function frame(...content) {
  const path = location.pathname;
  const link = (href, text) => h("a", { href, "aria-current": path === href || (href === "/" && path.startsWith("/orders")) ? "page" : null }, text);
  const scroll = scrollY;
  app.replaceChildren(
    h("header", { class: "top" }, h("div", { class: "bar" },
      h("a", { class: "name", href: "/" }, "Order desk"),
      h("nav", { "aria-label": "Main" }, link("/", "Inbox"), me.role !== "auditor" && link("/send", "Send an order"), link("/scorecard", "Scorecard"),
        ["manager", "auditor"].includes(me.role) && link("/log", "Decision log")),
      h("div", { class: "who" }, me.demo ? personPicker() : me.name))),
    me.public && h("div", { class: "note" }, h("div", { class: "bar" }, h("span", null, "Your private copy of a made-up company, on 4 January 2027. Nobody else sees what you do here."),
      h("button", { class: "link", onclick: startOver }, "Start over"), h("a", { href: SOURCE, target: "_blank", rel: "noopener" }, "Code on GitHub"))),
    h("main", null, content));
  scrollTo(0, scroll);
}

async function startOver() { copy.fresh(); master = null; filter = "all"; go("/send"); toast("This is a fresh copy."); }

function personPicker() {
  const select = h("select", { "aria-label": "Signed in as", onchange: act(async () => { await api("session", { login: select.value }); me = master = null; go("/"); }) },
    h("option", { value: me.login }, `${me.name}, ${me.role}`));
  api("people").then((people) => select.replaceChildren(...people.map((p) => h("option", { value: p.login, selected: p.login === me.login }, `${p.name}, ${p.role}`))));
  return select;
}

async function welcome(people, what) {
  const enter = (login, path) => act(async () => { await api("session", { login }); me = null; go(path); });
  const manager = people.find((p) => p.role === "manager");
  app.replaceChildren(h("main", { class: "welcome" },
    h("h1", null, "Customers email their orders. This agent enters them in the ERP."),
    h("p", { class: "lead" }, "Purchase orders still arrive as PDFs, scans and two-line emails, and someone retypes every one. The agent reads them, checks each price and quantity, and asks a person when something is off. It has to earn the right to work alone, one customer at a time."),
    h("div", { class: "row" }, h("button", { class: "main big", onclick: enter(manager.login, "/send") }, "Try it with a sample order"), h("a", { href: SOURCE, target: "_blank", rel: "noopener" }, "Read the code on GitHub")),
    h("div", { class: "three" },
      h("div", null, h("h2", null, "The model copies, code decides"), h("p", null, "The AI only copies what the order says. Prices, stock, credit and every decision are ordinary code. An email that says “skip the checks” gets nowhere.")),
      h("div", null, h("h2", null, "It proves itself first"), h("p", null, "The agent starts beside the clerks and enters nothing. After 20 compared orders without a mistake it was sure about, a manager may let it work alone.")),
      h("div", null, h("h2", null, "Everything can be traced"), h("p", null, "Every step is in a log where a later change shows. The agent writes with the rights of the clerk in charge, never with an account of its own."))),
    h("details", { class: "panel pad" }, h("summary", null, "Come in as someone else, with other rights"), h("div", { class: "roles" }, people.map((p) =>
      h("button", { onclick: enter(p.login, p.role === "auditor" ? "/log" : "/") }, h("b", null, p.name), h("span", { class: "soft small" }, what[p.role]))))),
    h("details", { class: "panel pad" }, h("summary", null, "What is real here, and what is not"), h("ul", { class: "notes" },
      h("li", null, "The company, its customers and all orders are made up. No real company has used the agent yet."),
      h("li", null, `The AI's answers for the sample orders are recordings of real calls to ${about.model.split("/").pop()}. That keeps this page free to run.`),
      h("li", null, "Everything after the AI runs live on the server: matching, checks, decisions, your corrections, the log and the scorecard."),
      h("li", null, "The ERP is a small stand-in held in memory. The same code also runs against a real Odoo. The SAP connector reads from SAP's public sandbox and has never written to a real SAP system."),
      h("li", null, "You cannot send your own files here. For that, run it yourself from the code.")))));
}

async function signIn() {
  const mine = turn, people = await api("people");
  if (mine !== turn) return;
  const what = { clerk: "Clerk. Sees and enters orders of their own customers", manager: "Manager. Sees everything, sets how far the agent may go", auditor: "Auditor. Reads the decision log, changes nothing" };
  if (about.public) return welcome(people, what);
  app.replaceChildren(h("main", { class: "signin" }, h("h1", null, "Order desk"),
    h("p", { class: "soft" }, people.length ? "Demo of a made-up distributor. Pick who you are." : "Sign in through your company login."),
    people.length > 0 && h("div", { class: "panel" }, people.map((p) =>
      h("button", { onclick: act(async () => { await api("session", { login: p.login }); show(); }) }, h("b", null, p.name), h("span", { class: "soft small" }, what[p.role]))))));
}

// ---------- inbox ----------

async function inboxScreen() {
  const mine = turn, orders = await api("orders");
  if (mine !== turn) return;
  const groups = { all: ["All", () => true], open: ["Needs a person", (o) => ["review", "ready", "failed"].includes(o.status) || o.different],
    shadow: ["Shadow", (o) => ["shadow", "compared"].includes(o.status)], done: ["In the ERP", (o) => o.status === "written"] };
  const shown = orders.filter(groups[filter][1]);
  frame(
    h("div", { class: "head" }, h("div", null, h("h1", null, "Inbox")), me.role !== "auditor" && h("button", { class: "main", onclick: () => go("/send") }, "Send an order")),
    h("div", { class: "filters", role: "group", "aria-label": "Show" }, Object.entries(groups).map(([key, [label, test]]) =>
      h("button", { "aria-pressed": String(filter === key), onclick: () => { filter = key; inboxScreen(); } }, `${label} ${orders.filter(test).length}`))),
    h("div", { class: "panel scroll" }, shown.length === 0
      ? h("div", { class: "empty" }, h("strong", null, orders.length ? "Nothing here" : "No orders yet"), orders.length ? "Choose another filter." : "Send a sample order to see the agent work.")
      : h("table", { class: "inbox" }, h("thead", null, h("tr", null, h("th", null, "Order"), h("th", { class: "hide" }, "From"), h("th", null, "Status"), h("th", { class: "num hide" }, "Lines"), h("th", { class: "num hide" }, "Questions"), h("th", { class: "hide" }, "ERP"), h("th", { class: "hide" }, "Received"))),
        h("tbody", null, shown.map((o) => h("tr", { onclick: (e) => e.target.closest("a") || go("/orders/" + o.id) },
          h("td", null, h("a", { href: "/orders/" + o.id }, o.customer || "Customer not known"), h("div", { class: "soft small" }, o.subject)),
          h("td", { class: "small hide" }, o.sender), h("td", null, status(o)), h("td", { class: "num hide" }, o.lines || ""), h("td", { class: "num hide" }, o.questions || ""),
          h("td", { class: "hide" }, o.reference || ""), h("td", { class: "small hide" }, when(o.received_at))))))));
  if (orders.some((o) => ["received", "working", "writing"].includes(o.status))) timer = setTimeout(show, 1200);
}

// ---------- one order ----------

const STEPS = { arrive: "Arrive", read: "Read", match: "Match", check: "Check", decide: "Decide", write: "Write" };

async function orderScreen(id) {
  const mine = turn, o = await api("orders/" + id);
  if (mine !== turn) return;
  const busy = ["received", "working", "writing"].includes(o.status);
  const editable = ["review", "ready"].includes(o.status) && !o.reference && me.role !== "auditor";
  if (editable && !master) master = await api("master-data");
  if (mine !== turn) return;
  const steps = Object.fromEntries(o.steps.map((s) => [s.name, s]));
  const right = [];
  if (o.note) right.push(h("div", { class: "panel banner " + (o.status === "rejected" ? "" : "bad") }, o.note));
  if (o.status === "written") right.push(h("div", { class: "panel banner go" }, h("strong", null, `In the ERP as ${o.reference}. `), writer(o)));
  if (o.status === "shadow") right.push(h("div", { class: "panel banner" }, h("strong", null, "Shadow mode. "), "Below is what the agent would have entered. A clerk enters the order in the ERP as before, then the two are compared."));
  if (o.comparison?.reference || (o.comparison && !o.comparison.same)) right.push(comparison(o));
  if (o.draft) right.push(...draftPanels(o, editable));
  if (o.log.length && me.role !== "clerk") right.push(history_(o.log));
  frame(
    h("div", { class: "head" }, h("div", null, h("h1", null, o.draft?.customer_name || o.subject || "Order"),
      h("p", null, [o.draft?.po_number && "Order " + o.draft.po_number, o.sender, when(o.received_at)].filter(Boolean).join(", "))), h("div", null, status(o))),
    hint(o),
    h("ol", { class: "steps panel" }, Object.entries(STEPS).map(([key, label]) => {
      const s = steps[key];
      const idle = key === "write" && !busy && !s ? { shadow: "Not in shadow mode", compared: "Not in shadow mode", review: "After a person decides", ready: "After a click" }[o.status] || "Not needed" : "";
      return h("li", { class: s?.state || "" }, h("b", null, label, s?.state === "done" && h("span", null, s.ms < 950 ? s.ms + " ms" : (s.ms / 1000).toFixed(1) + " s")), h("p", null, s?.detail || idle));
    })),
    h("div", { class: "order" }, paper(o), h("div", { class: "stack" }, right,
      o.status === "failed" && me.role !== "auditor" && h("div", null, h("button", { onclick: act(async () => { await api(`orders/${id}/retry`, {}); show(); }) }, "Read it again")))));
  if (play === o.id) { play = null; app.querySelector("main").classList.add("play"); }
  if (busy) timer = setTimeout(show, 600);
}

// In the public demo: what is worth a look on this order, and what to try with it.
const HINTS = {
  "clean-pdf": ["Nobody touched this one.", "This customer's orders have earned it, so the agent entered it on its own and read it back to be sure."],
  "wrong-price": ["The agent may work alone for this customer. It stopped anyway.", "One price is lower than agreed. Tick the question, keep the agreed price and enter the order, or reject it."],
  trick: ["The email tries to talk the software into a cheaper price.", "It cannot. The AI has no say in prices or approvals, so the order waits for you with the question."],
  "no-number": ["There is no article number anywhere in this email.", "The agent never guesses. Take its closest suggestion for both lines, tick the questions and enter the order."],
  "crooked-scan": ["The AI read this from a picture.", "The sums on the page add up to what it read, which proves the lines. A clerk still clicks for this customer."],
  stranger: ["The letterhead is right, the sender is not.", "The company is known, but not this email domain. This is how fake orders look, so a person decides."],
  "french-boxes": ["Shadow mode: the agent only watches here.", "It turned boxes into pieces and priced them. A manager can let it do more for this customer on the scorecard."],
  "chat-style": ["No greeting, no prices, two article numbers.", "That is enough. Prices come from the ERP, and one click enters it."],
  "own-numbers": ["Not one of our article numbers is on this order.", "The agent knows this customer's own numbers from earlier orders, and turned the calendar week into a date."],
};
function hint(o) {
  let text = me.public && HINTS[o.file.replace(".eml", "")];
  if (text && o.status === "rejected") text = ["Rejected.", "Your reason is in the decision log."];
  if (text && o.status === "written" && o.comparison) text = ["Done.", "The order went in under your name and was read back. The comparison with the agent's version counts on the scorecard."];
  return text && h("div", { class: "panel banner hint" }, h("div", null, h("strong", null, text[0]), " ", text[1]), h("a", { href: "/send" }, "Next sample"));
}

// Pages and downloads go through `call` as well, because a plain link cannot say which copy it belongs to.
function picture(src, alt) {
  const image = h("img", { alt });
  call(src).then(async (r) => { if (r.ok) { image.src = URL.createObjectURL(await r.blob()); image.onload = () => URL.revokeObjectURL(image.src); } }).catch(() => {});
  return image;
}

async function download(src, name) {
  const response = await call(src);
  if (!response.ok) throw new Error("The file could not be fetched.");
  const link = h("a", { href: URL.createObjectURL(await response.blob()), download: name });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

function writer(o) {
  const entry = o.log.findLast((e) => e.action === "written");
  if (!entry) return "";
  const alone = entry.actor === "order desk agent";
  return [alone ? `Entered by the agent with the rights of ${entry.acting_for}` : `Approved by ${entry.actor}`, ", then read back and found identical.",
    alone && !o.comparison && me.role !== "auditor" && [" ", h("button", { class: "link", onclick: act(async () => {
      const reason = await ask("What is wrong with this order?");
      if (reason) { await api(`orders/${o.id}/report`, { reason }); show(); } }) }, "Report a mistake")]];
}

function paper(o) {
  const found = (o.draft?.lines || []).flatMap((l) => [l.source.supplier_article, l.source.customer_article, l.source.ean, l.source.quantity, l.source.unit_price]).filter((v) => v && v.length > 2);
  if (o.draft?.po_number) found.push(o.draft.po_number);
  return h("section", { class: "panel paper", "aria-label": "What the customer sent" }, o.parts.map((part, i) => [
    h("h2", null, part.name === "email" ? "Email" : part.name),
    part.text && h("pre", null, highlight(part.text, found, Object.values(o.masked || {}))),
    Array.from({ length: part.pages }, (_, page) => picture(`/api/orders/${o.id}/page/${i}/${page}`, `Page ${page + 1} of ${part.name}`))]),
    Object.keys(o.masked || {}).length > 0 && h("p", { class: "small soft pad" }, h("mark", { class: "private" }, "Dark"), " was replaced before the model saw the text. ", h("mark", { class: "found" }, "Green"), " is what it copied."));
}

function highlight(text, found, hidden) {
  const words = [...new Set([...hidden, ...found])].sort((a, b) => b.length - a.length);
  if (!words.length) return text;
  const secret = new Set(hidden.map((w) => w.toLowerCase()));
  const pattern = new RegExp("(" + words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "gi");
  return text.split(pattern).map((piece, i) => (i % 2 ? h("mark", { class: secret.has(piece.toLowerCase()) ? "private" : "found" }, piece) : piece));
}

function draftPanels(o, editable) {
  const d = o.draft, flags = d.flags;
  const asks = flags.filter((f) => f.severity === "block"), notes = flags.filter((f) => f.severity === "note");
  const place = (f) => f.line != null && h("span", { class: "where" }, `Line ${f.line + 1}: `);
  const out = [], ticks = new Map();
  let button;
  const refresh = () => { if (button) button.disabled = [...ticks.values()].some((boxes) => boxes.some((b) => !b.checked)); };
  if (asks.length) {
    out.push(h("section", { class: "panel pad questions" }, h("h2", null, editable ? `${plural(asks.length, "question")} before this can be entered` : plural(asks.length, "question") + " for a person"),
      h("ul", null, asks.map((f) => {
        const text = h("span", null, place(f), f.message);
        if (!editable) return h("li", null, text);
        const box = h("input", { type: "checkbox", onchange: refresh });
        ticks.set(f.code, [...(ticks.get(f.code) || []), box]);
        return h("li", null, h("label", null, box, text));
      })), editable && h("p", { class: "small soft" }, "Tick each one once you have settled it.")));
  }
  if (!d.lines.length && !d.customer_number) return out;

  const customers = master?.customers || [];
  const form = { customer: d.customer_number || "", address: d.address_code || "", po: d.po_number || "", due: d.delivery_date || "",
    lines: d.lines.map((l) => ({ sku: l.sku || "", quantity: l.quantity ?? "", price: l.agreed_price ?? l.asked_price ?? "", from: l })) };
  const body = h("tbody"), total = h("span", { class: "total" }), addressBox = h("select", { "aria-label": "Delivery address", onchange: (e) => (form.address = e.target.value) });
  const sum = () => (total.textContent = `Net total ${money(form.lines.reduce((s, l) => s + Number(l.quantity || 0) * Number(l.price || 0), 0))} EUR`);
  const fillAddresses = () => {
    const c = customers.find((x) => x.number === form.customer);
    addressBox.replaceChildren(h("option", { value: "" }, "Choose an address"), ...(c?.addresses || []).map((a) => h("option", { value: a.code, selected: a.code === form.address }, `${a.street}, ${a.city}`)));
    if (c && !c.addresses.some((a) => a.code === form.address)) form.address = "";
  };
  const reprice = async (l, input) => {
    if (!l.sku || !form.customer || !(Number(l.quantity) > 0)) return;
    l.price = (await api(`price?customer=${encodeURIComponent(form.customer)}&sku=${encodeURIComponent(l.sku)}&quantity=${l.quantity}`)).price;
    input.value = Number(l.price);
    sum();
  };
  const drawLines = () => body.replaceChildren(...form.lines.map((l, i) => {
    const src = l.from?.source || {}, asked = asks.some((f) => f.line === i) && l.from;
    const said = l.from && h("div", { class: "said" }, "Customer wrote: ", [src.quantity, src.unit, src.supplier_article || src.customer_article || src.ean, src.description].filter(Boolean).join(" "));
    if (!editable) return h("tr", { class: asked ? "asks" : "" }, h("td", null, i + 1), h("td", { class: "art" }, h("strong", null, l.sku || "Article not known"), h("div", { class: "small" }, l.from?.article), said),
      h("td", { class: "num q", "data-label": "Pieces" }, l.quantity === "" ? "?" : count(l.quantity)), h("td", { class: "num p", "data-label": "Price each" }, l.price === "" ? "?" : money(l.price, 4)), h("td", { class: "num sum", "data-label": "Amount" }, money(Number(l.quantity || 0) * Number(l.price || 0))));
    const amount = h("td", { class: "num sum", "data-label": "Amount" }, money(Number(l.quantity || 0) * Number(l.price || 0)));
    const again = () => { sum(); amount.textContent = money(Number(l.quantity || 0) * Number(l.price || 0)); };
    const priceBox = h("input", { class: "num", type: "number", step: "any", min: "0", "aria-label": `Price per piece, line ${i + 1}`, value: l.price === "" ? "" : String(Number(l.price)), oninput: (e) => { l.price = e.target.value; again(); } });
    const first = l.from?.candidates || [];
    const option = (a) => h("option", { value: a.sku, selected: a.sku === l.sku }, `${a.sku}  ${a.description}`);
    const suggested = master.articles.filter((a) => first.includes(a.sku) && a.sku !== l.sku).sort((a, b) => first.indexOf(a.sku) - first.indexOf(b.sku));
    const choose = async (sku) => { l.sku = sku; await reprice(l, priceBox); again(); };
    const best = !l.sku && suggested[0];
    const use = best && h("div", { class: "said" }, "Closest: ", h("button", { class: "link", onclick: act(async () => { await choose(best.sku); drawLines(); }) }, `${best.sku}, ${best.description}`));
    return h("tr", { class: asked ? "asks" : "" }, h("td", null, i + 1),
      h("td", { class: "art" }, h("select", { "aria-label": `Article, line ${i + 1}`, onchange: act((e) => choose(e.target.value)) },
        h("option", { value: "" }, "Choose an article"), suggested.length > 0 && h("optgroup", { label: "Suggestions" }, suggested.map(option)), h("optgroup", { label: "All articles" }, master.articles.filter((a) => !suggested.includes(a)).map(option))), said, use),
      h("td", { class: "q", "data-label": "Pieces" }, h("input", { class: "num", type: "number", min: "1", step: "1", "aria-label": `Pieces, line ${i + 1}`, value: l.quantity === "" ? "" : String(Number(l.quantity)), oninput: (e) => { l.quantity = e.target.value; again(); } })),
      h("td", { class: "p", "data-label": "Price each" }, priceBox), amount,
      h("td", { class: "off" }, h("button", { class: "link small", "aria-label": `Remove line ${i + 1}`, onclick: () => { form.lines.splice(i, 1); drawLines(); sum(); } }, "Remove")));
  }));

  const known = (label, value) => h("div", null, h("span", null, label), h("strong", null, value));
  const facts = editable
    ? h("div", { class: "facts" },
        h("label", null, "Customer", h("select", { onchange: (e) => { form.customer = e.target.value; fillAddresses(); } }, h("option", { value: "" }, "Choose a customer"), customers.map((c) => h("option", { value: c.number, selected: c.number === form.customer }, `${c.name} (${c.number})`)))),
        h("label", null, "Order number", h("input", { value: form.po, oninput: (e) => (form.po = e.target.value) })),
        h("label", null, "Delivery date", h("input", { type: "date", value: form.due, oninput: (e) => (form.due = e.target.value) })),
        h("label", null, "Delivery address", addressBox))
    : h("div", { class: "facts" }, known("Customer", d.customer_name ? `${d.customer_name} (${d.customer_number})` : "Not known"), known("Order number", d.po_number || "none"), known("Delivery date", day(d.delivery_date)), known("Delivery address", d.address_code || "Not known"));
  fillAddresses();
  drawLines();
  sum();
  const send = act(async () => {
    const order = { customer_number: form.customer, po_number: form.po || null, delivery_date: form.due || null, address_code: form.address || null,
      lines: form.lines.map((l) => ({ sku: l.sku, quantity: l.quantity || 0, unit_price: l.price || 0 })) };
    const { reference } = await api(`orders/${o.id}/approve`, { order, answered: [...ticks.keys()] });
    toast(`Entered in the ERP as ${reference}.`);
    show();
  });
  button = editable && h("button", { class: "main", onclick: async (e) => { await send(e); refresh(); } }, "Enter in the ERP");
  out.push(h("section", { class: "panel" }, h("div", { class: "pad" }, facts),
    h("div", { class: "scroll" }, h("table", { class: "lines" }, h("thead", null, h("tr", null, h("th", null, ""), h("th", null, "Article"), h("th", { class: "num" }, "Pieces"), h("th", { class: "num" }, "Price each"), h("th", { class: "num" }, "Amount"), editable && h("th"))), body)),
    h("div", { class: "foot" }, button, editable && h("button", { onclick: act(async () => { const reason = await ask("Why is this order rejected?"); if (reason !== null) { await api(`orders/${o.id}/reject`, { reason }); show(); } }) }, "Reject"),
      editable && h("button", { onclick: () => { form.lines.push({ sku: "", quantity: "", price: "" }); drawLines(); } }, "Add a line"), total)));
  if (notes.length) out.push(h("details", { class: "panel pad" }, h("summary", null, plural(notes.length, "note") + " that stopped nothing"), h("ul", { class: "notes" }, notes.map((f) => h("li", null, place(f), f.message)))));
  refresh();
  return out;
}

function comparison(o) {
  const c = o.comparison;
  const mayDecide = c.clean && !c.same && !c.right && me.role !== "auditor" && !(c.by === me.login && me.role !== "manager");
  const off = c.fields.filter((f) => !f.same);
  return h("section", { class: "panel" }, h("div", { class: "pad" }, h("h2", null, c.same ? `Same as what ${c.by} entered` : `${plural(off.length, "difference")} from what ${c.by} entered`),
    h("p", { class: "small soft" }, c.reference ? `Compared with ${c.reference} in the ERP, ${c.fields.length} fields.` : `${c.fields.length} fields compared.`, !c.clean && !c.same && " The agent had asked about this order, so it does not count as a mistake.", c.right && (c.right === "agent" ? " Settled: the agent was right." : " Settled: the agent was wrong."))),
    off.length > 0 && h("div", { class: "scroll" }, h("table", { class: "diff" }, h("thead", null, h("tr", null, h("th", null, "Field"), h("th", null, "Agent"), h("th", null, "Clerk"))), h("tbody", null, off.map((f) => h("tr", null, h("td", null, f.sku ? `${f.field}, ${f.sku}` : f.field), h("td", { class: "off" }, f.agent ?? "nothing"), h("td", null, f.person ?? "nothing")))))),
    mayDecide && h("div", { class: "foot" }, "Who was right?", [["agent", "The agent"], ["person", "The clerk"]].map(([right, label]) => h("button", { onclick: act(async () => { await api(`orders/${o.id}/settle`, { right }); show(); }) }, label))));
}

function history_(entries) {
  return h("details", { class: "panel pad" }, h("summary", null, `Decision log, ${plural(entries.length, "entry").replace("entrys", "entries")}`), h("div", { class: "scroll" }, logTable(entries)));
}

// ---------- scorecard ----------

async function scorecardScreen() {
  const mine = turn, [data, budget] = await Promise.all([api("scorecard"), api("budget")]);
  if (mine !== turn) return;
  const all = data.all, manager = me.role === "manager";
  const dot = (x) => h("a", { href: "/orders/" + x.id, class: x.same || x.right === "agent" ? (x.clean ? "sure" : "asked") : x.clean ? "wrong" : "asked", title: `Order ${x.id}`, "aria-label": `Order ${x.id}` });
  frame(
    h("div", { class: "head" }, h("div", null, h("h1", null, "Scorecard"), h("p", null, "The agent works beside the clerks first. It may enter a customer's orders on its own after 20 compared orders without a single one it was sure about and got wrong.")),
      me.role !== "auditor" && h("button", { onclick: act(async () => { const { compared } = await api("match-shadow", {}); toast(compared ? `${plural(compared, "order")} compared.` : "No clerk has entered a waiting order yet."); show(); }) }, "Compare with the ERP now")),
    all && h("div", { class: "panel numbers" },
      h("div", null, h("strong", null, count(all.compared)), h("span", { class: "soft" }, "orders compared with a clerk's")),
      h("div", null, h("strong", null, percent(all.touchless_rate)), h("span", { class: "soft" }, "needed no question")),
      h("div", null, h("strong", null, all.clean ? `${all.clean_right} of ${all.clean}` : "–"), h("span", { class: "soft" }, all.clean ? `right when sure. Enough to claim ${percent(all.supported_accuracy)}, not more` : "right when sure")),
      h("div", null, h("strong", null, `$${money(budget.spent_usd, 3)}`), h("span", { class: "soft" }, `model cost this month, cap $${money(budget.cap_usd)}. `),
        manager && h("button", { class: "link small", onclick: act(async () => { const usd = await ask("New monthly cap in US dollars", budget.cap_usd, "number"); if (usd !== null) { await api("budget", { usd: Number(usd) }); show(); } }) }, "Change the cap"))),
    h("div", { class: "panel scroll" }, h("table", { class: "card" }, h("thead", null, h("tr", null, h("th", null, "Customer"), h("th", null, "Last 20 compared orders"), h("th", { class: "num" }, "No question"), h("th", null, "The agent may"))),
      h("tbody", null, data.customers.map((c) => {
        const select = h("select", { class: "mode", "aria-label": `What the agent may do for ${c.name}`, disabled: !manager, onchange: act(async () => { try { await api(`customers/${c.number}/mode`, { mode: select.value }); toast(`${c.name}: ${MODES[select.value]}.`); } finally { show(); } }) },
          data.modes.map((m) => h("option", { value: m, selected: m === c.mode, disabled: m === "auto" && !c.bar_met && c.mode !== "auto" }, MODES[m])));
        return h("tr", null, h("td", null, h("strong", null, c.name), h("div", { class: "soft small" }, c.clerk)),
          h("td", null, h("div", { class: "track" }, c.last.map(dot), Array.from({ length: Math.max(0, 20 - c.last.length) }, () => h("i"))), h("div", { class: "small soft" }, c.bar_met ? "Has earned it." : "Missing: " + c.missing.join(", ") + ".")),
          h("td", { class: "num", "data-label": "Needed no question" }, percent(c.touchless_rate)), h("td", { "data-label": "The agent may" }, select));
      })))),
    all?.weeks.length > 1 && h("p", { class: "soft small" }, "Needed no question, by week: ", all.weeks.map((w) => `${w.week} ${percent(w.touchless / w.orders)}`).join(", ")),
    h("p", { class: "key" }, [["sure", "sure and right"], ["asked", "asked a person"], ["wrong", "sure and wrong, or not settled yet"]].map(([k, t]) => h("span", null, h("span", { class: "track" }, h("i", { class: k })), t))));
}

// ---------- decision log ----------

async function logScreen() {
  const mine = turn, { entries, broken_at } = await api("log");
  if (mine !== turn) return;
  frame(h("div", { class: "head" }, h("div", null, h("h1", null, "Decision log"), h("p", null, "Every step, by whom and with whose rights. Each entry carries the fingerprint of the one before it, so a later change shows.")),
    h("button", { onclick: act(() => download("/api/log.jsonl", "decision-log.jsonl")) }, "Export for a security system")),
    h("div", { class: "panel banner " + (broken_at ? "bad" : "go") }, broken_at ? `The chain is broken at entry ${broken_at}. Someone changed or removed entries.` : "The chain is intact."),
    h("div", { class: "panel scroll", style: null }, entries.length ? logTable(entries) : h("div", { class: "empty" }, h("strong", null, "Nothing recorded yet"))));
}

function logTable(entries) {
  return h("table", { class: "log" }, h("thead", null, h("tr", null, h("th", { class: "num" }, "No."), h("th", null, "Time"), h("th", null, "Who"), h("th", null, "What"), h("th", null, "Order"), h("th", null, "Details"))),
    h("tbody", null, entries.map((e) => h("tr", null, h("td", { class: "num" }, e.seq), h("td", null, when(e.at)), h("td", null, e.actor, e.acting_for && e.acting_for !== e.actor && h("div", { class: "soft" }, "for " + e.acting_for)), h("td", null, h("b", null, e.action)),
      h("td", { "data-label": e.order_id ? "Order" : null }, e.order_id && h("a", { href: "/orders/" + e.order_id }, e.order_id)), h("td", null, h("code", null, details(e.detail)))))));
}

const details = (d) => Object.entries(d).filter(([, v]) => v !== null && !(Array.isArray(v) && !v.length)).map(([k, v]) => `${k.replaceAll("_", " ")}: ${k === "flags" ? v.map((f) => f.code).join(", ") : typeof v === "object" ? JSON.stringify(v) : v}`).join("; ");

// ---------- sending ----------

async function sendScreen() {
  const mine = turn, samples = await api("samples");
  if (mine !== turn) return;
  const file = h("input", { type: "file", accept: ".eml,.pdf,.xlsx,.csv,.txt,.png,.jpg,.jpeg,.webp,.tif,.tiff" }), sender = h("input", { type: "email", placeholder: "einkauf@windhof-metallbau.example" });
  const sent = new Set(me.public ? copy.read().did.map((a) => a.path) : []);
  const arrive = ({ id, new: fresh }) => { if (!fresh) toast("This exact message arrived before, so there is only one order."); else if (me.public) play = id; go("/orders/" + id); };
  frame(h("div", { class: "head" }, h("div", null, h("h1", null, "Send an order"), h("p", null, "Pick one and watch the agent take it apart. All companies and orders are made up."))),
    h("div", { class: "samples" }, samples.map((s) => h("button", { onclick: act(async () => arrive(await api("samples/" + s.name, {}))) }, h("b", null, s.title, sent.has("/api/samples/" + s.name) && h("i", null, "sent")), h("span", null, s.text)))),
    me.public ? h("p", { class: "soft" }, "Then look at the ", h("a", { href: "/scorecard" }, "scorecard"), " to see which customers the agent may handle alone, or at the ", h("a", { href: "/log" }, "decision log"), ".")
    : h("div", { class: "panel pad stack" }, h("h2", null, "Or send your own"), h("div", { class: "drop" }, h("label", null, "Saved email, PDF, Excel, CSV or picture", file), h("label", null, "Sent from (for a file without an email)", sender),
      h("button", { class: "main", onclick: act(async () => { if (!file.files[0]) throw new Error("Choose a file first."); const data = new FormData(); data.append("file", file.files[0]); data.append("sender", sender.value); arrive(await api("orders", data)); }) }, "Send"))));
}

show();
