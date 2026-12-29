// Opens every page of a running MVD once at phone and at desktop width and fails when a page is
// broken. Start tools/pages/serve.py first; it fills MVD with made-up data.
//
//   node tools/pages/walk.mjs https://localhost:PORT STATE.json
//
// A page fails on: a script error, a message on the console's error channel, an answer of 400 or
// higher, a text key or a placeholder instead of text, "undefined" and the like, an empty page,
// a page that says it could not load, or one
// wider than the screen, and on what axe finds against WCAG 2.2 AA (interface rule 29).
// Nothing is recorded: no screenshots, no video.
import axe from "axe-core";
import { TRUST, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const MOST = 360; // A page that links to itself in ever new ways must not keep this running.
const ALL_VIEWS = [
  { name: "phone", viewport: { width: 390, height: 844 }, locale: "nl-NL", colorScheme: "light" },
  { name: "desktop", viewport: { width: 1280, height: 900 }, locale: "en-GB", colorScheme: "dark" },
];
// WebKit is there for what only goes wrong in that engine, so once is enough: as a phone. What
// axe finds is in the page itself and the same in both.
const VIEWS = name === "webkit" ? ALL_VIEWS.slice(0, 1) : ALL_VIEWS;

/** What is wrong with the page as it stands, and where it links to. Runs in the browser. */
function look({ keys, failed }) {
  const main = document.querySelector("main");
  const known = new Set(keys);
  const text = `${main?.innerText ?? ""}\n${document.querySelector("nav")?.innerText ?? ""}`;
  const labels = [...document.querySelectorAll("[aria-label], [title], [placeholder]")].flatMap((e) =>
    ["aria-label", "title", "placeholder"].map((a) => e.getAttribute(a) ?? ""));
  const all = [text, ...labels].join("\n");
  const wrong = [];
  // A key without a text is shown as it is: a dotted word that starts like our keys do. An
  // action may be shown by its name on purpose (the log, rights), and so may an id of the data.
  const starts = new Set(keys.map((key) => key.split(".")[0]));
  const raw = [...new Set(all.match(/(?<![\w./@-])[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+(?![\w./@*-])/g) ?? [])]
    .filter((w) => known.has(w) || (starts.has(w.split(".")[0]) && !known.has(`action.${w}`)));
  if (raw.length) wrong.push(`text keys: ${raw.slice(0, 5).join(", ")}`);
  // "{{name}}" is how a page of the wiki names a register value.
  const holes = all.match(/(?<!\{)\{[a-z_]+\}(?!\})|\bundefined\b|\[object |\bNaN\b|Invalid Date/g);
  if (holes) wrong.push(`unfilled text: ${[...new Set(holes)].slice(0, 5).join(", ")}`);
  if (!main?.innerText.trim()) wrong.push("the page is empty");
  // The app catches an error in a page and says so instead; that is still a broken page.
  if (failed.some((sentence) => all.includes(sentence))) wrong.push("the page says that it failed to load");
  const wider = document.documentElement.scrollWidth - window.innerWidth;
  if (wider > 0) wrong.push(`${wider}px wider than the screen`);
  return { wrong, links: [...document.querySelectorAll('a[href^="#/"]')].map((a) => a.getAttribute("href")) };
}

/** What axe finds on the page as it stands. Runs in the browser, after axe itself. */
async function accessible() {
  const { violations } = await globalThis.axe.run(document, {
    runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
    resultTypes: ["violations"],
  });
  return violations.map((v) => `axe ${v.id}: ${v.help} (${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(", ")})`);
}

/** Waits until the page has asked for nothing for a moment. The stream of live updates never
 * ends, so "networkidle" would wait for it. */
function quiet(page) {
  const open = new Set();
  let last = Date.now();
  const done = (request) => { if (open.delete(request)) last = Date.now(); };
  page.on("request", (request) => {
    if (request.resourceType() === "eventsource") return;
    // A new page ends what the one before it still asked. WebKit asks twice for the page itself
    // and never says what became of the first.
    if (request.isNavigationRequest() && !request.frame().parentFrame()) open.clear();
    open.add(request);
    last = Date.now();
  });
  page.on("requestfinished", done);
  page.on("requestfailed", done);
  return async () => {
    const end = Date.now() + 10_000;
    last = Date.now();
    while (open.size || Date.now() - last < 150) {
      if (Date.now() > end) return false;
      await new Promise((resolve) => setTimeout(resolve, 25));
    }
    return true;
  };
}

async function walk(browser, view, texts) {
  const context = await browser.newContext({ ...TRUST, ...view, storageState: state });
  const page = await context.newPage();
  let where = "";
  const problems = [];
  const say = (what) => problems.push(`${name} ${view.name} ${where || "start"}: ${what}`);
  page.on("pageerror", (error) => say(`script error: ${error.message}`));
  page.on("console", (message) => {
    // A refused request is reported below, with its address.
    if (message.type() === "error" && !message.text().startsWith("Failed to load resource")) say(`console: ${message.text()}`);
  });
  page.on("response", (answer) => {
    if (answer.status() >= 400) say(`${answer.status()} ${answer.request().method()} ${answer.url().replace(base, "")}`);
  });
  const settled = quiet(page);
  // Between two requests a slow machine can be busy with scripts for longer than the moment that
  // settled() allows, with nothing on the page yet. One that stays empty is still a problem.
  const drawn = async () => {
    const quietNow = await settled();
    await page.waitForFunction(() => document.querySelector("main")?.innerText.trim(), null, { timeout: 5_000 }).catch(() => null);
    return quietNow && settled();
  };
  await page.goto(`${base}/`);
  await drawn();
  const seen = new Set();
  const todo = (await page.evaluate(look, texts)).links;
  if (todo.length < 5) say("the menu is missing");
  todo.push("#/account", "#/vault?view=folders", "#/vault?view=upkeep", "#/vault?folder=demo&item=mail-password"); // the item where vault.mjs left it
  while (todo.length && seen.size < MOST) {
    const next = todo.shift();
    if (seen.has(next)) continue;
    seen.add(next);
    where = next;
    // From the menu's own page each time, so one page never hides behind the one before it.
    await page.goto("about:blank");
    await page.goto(`${base}/${next}`);
    if (!(await drawn())) say("still loading after 10 seconds");
    const found = await page.evaluate(look, texts);
    found.wrong.forEach(say);
    if (name === "chromium") {
      await page.evaluate(axe.source);
      (await page.evaluate(accessible)).forEach(say);
    }
    todo.push(...found.links);
  }
  if (todo.some((link) => !seen.has(link))) say(`more than ${MOST} pages`);
  await context.close();
  console.log(`${name} ${view.name}: ${seen.size} pages, ${problems.length} problems`);
  return problems;
}

const read = async (language) => (await fetch(`${base}/api/ui/i18n/${language}`)).json();
const [english, dutch] = [await read("en"), await read("nl")];
const texts = { keys: Object.keys(english), failed: [english["error.load"], dutch["error.load"]] };
const browser = await launch();
const problems = [];
try {
  // Side by side: the pages are only read.
  problems.push(...(await Promise.all(VIEWS.map((view) => walk(browser, view, texts)))).flat());
} finally {
  await browser.close();
}
for (const problem of problems) console.error(problem);
process.exitCode = problems.length ? 1 : 0;
