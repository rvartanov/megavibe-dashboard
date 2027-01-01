// What waits on this person, as one list of single things: read for both the Reception and the
// number in the menu, and kept up to date while the page is open (live.js). A new kind of waiting
// work is one more entry in SOURCES. Plain ES module, no build step. Every text goes through
// ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatClock } from "/static/ds/js/i18n.js";
import { approvalCard, bindApprovals, refusal } from "/static/approvals.js";
import { bindGiven, givenCard } from "/static/given.js";
import { bindProposals, proposalRow } from "/static/proposals.js";
import { REQUEST_ICONS, answering, bindRequests, loadRequest, outcomeText, requestCard, requestFromHash } from "/static/requests.js";
import { CASE_ICONS, caseRow } from "/static/cases.js";
import { TASK_ICONS, waitingTaskCard, waitingTasks } from "/static/tasks.js";
import { arrange, caseEnds, caseNews, caseWaits, changes, drawnFrom, keptLater, newsState } from "/static/waiting_model.js";
import { waitingWiki, waitingWikiCard } from "/static/wiki_proposals.js";

const API = "/api/communication";
const LATER = "/api/core/later";
// How long an answer can be taken back before it goes.
const UNDO_MS = 5000;

const line = (inner) => `<div class="mvd-route"><span class="mvd-route__body">${inner}</span></div>`;

function answerCard(ctx, thread) {
  const { t } = ctx;
  return line(`<a href="#/concierge?thread=${esc(thread.id)}">${esc(t(thread.unread_answers === 1 ? "waiting.answer_one" : "waiting.answer_new", { count: thread.unread_answers }))}</a>`);
}

function messageCard(ctx, m) {
  const { t } = ctx;
  return `${line(`<a href="#/conversations?c=${esc(m.conversation)}">${esc(t("waiting.message", { who: m.from_name, title: m.title }))}</a>
    <span class="mvd-conv-text">${esc(m.detail)}</span>`)}
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-read="${esc(m.conversation)}" data-upto="${Number(m.up_to)}">${esc(t("waiting.message.read"))}</button></div>`;
}

function bindMessages(ctx, root, after, failed) {
  for (const button of root.querySelectorAll("[data-read]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await ctx.json(`${API}/conversations/${encodeURIComponent(button.dataset.read)}/read`, {
          method: "POST",
          body: JSON.stringify({ up_to: Number(button.dataset.upto) }),
        });
        await after(ctx.t("waiting.message.was_read"));
      } catch (error) {
        if (error.signin) return ctx.signin();
        button.disabled = false;
        failed(error);
      }
    });
  }
}

// id: names the texts waiting.<id>.one (what it is) and waiting.<id>.failed. rank: who waits for
// a decision goes first. action: the right it takes to read the list; without it the source is
// skipped (a refused read is recorded). load: the items. key and at: of one item, its id and
// since when it waits. ends: when it has to be done, if that is not its expires_at. news: what brings it back when
// it was set aside, if not all of it. waits: false when it does not need this person now. card: its HTML.
// bind: the buttons; after(said) once one is decided. refused: what a 403 on a decision means.
const SOURCES = [
  {
    id: "requests",
    rank: 0,
    icons: REQUEST_ICONS,
    load: async (json) => (await json(`${API}/requests?state=pending&for_me=true`)).requests,
    key: (r) => r.id,
    at: (r) => r.created_at,
    card: (ctx, r, me) => requestCard(ctx, r, { me: me.id, open: true }),
    bind: (ctx, root, after, failed, who) => bindRequests(ctx, root, after, {
      // A session that has to ask for the passkey first does that at the tap itself.
      wait: () => (who().session?.strong && !who().session.lapsed ? UNDO_MS : 0),
    }),
  },
  {
    id: "approvals",
    rank: 0,
    load: async (json) => (await json("/api/core/approvals")).to_decide,
    key: (a) => a.id,
    at: (a) => a.created_at,
    card: (ctx, a) => approvalCard(ctx, a, { tag: "div" }),
    bind: bindApprovals,
    refused: "approvals.fresh",
  },
  {
    id: "proposals",
    rank: 0,
    load: async (json) => (await json("/api/core/proposals")).to_decide,
    key: (p) => p.id,
    at: (p) => p.created_at,
    card: (ctx, p) => proposalRow(ctx, p, "div"),
    bind: bindProposals,
    refused: "concierge.page.error.forbidden",
  },
  {
    // Rights given on the server under this person's name: their own decision only after a yes.
    id: "given",
    rank: 1,
    action: "core.grant.manage",
    load: async (json) => (await json("/api/core/given")).to_confirm,
    key: (g) => g.holder,
    at: (g) => g.at,
    card: givenCard,
    bind: bindGiven,
    refused: "waiting.given.forbidden",
  },
  {
    id: "wiki",
    rank: 0,
    action: "docs.page.read",
    load: waitingWiki,
    key: (p) => p.id,
    at: (p) => p.created_at,
    card: waitingWikiCard,
  },
  {
    id: "tasks",
    rank: 1,
    action: "tasks.task.read",
    icons: TASK_ICONS,
    load: waitingTasks,
    key: (task) => task.id,
    at: (task) => task.created_at,
    ends: (task) => task.due && `${task.due.slice(0, 10)}T00:00:00`,
    card: waitingTaskCard,
  },
  {
    // Closing a case is on the Concierge page.
    id: "cases",
    rank: 1,
    action: "concierge.case.read",
    icons: CASE_ICONS,
    load: async (json) => (await json("/api/concierge/cases")).cases,
    key: (c) => c.id,
    at: (c) => c.opened_at,
    ends: caseEnds,
    news: caseNews,
    waits: caseWaits,
    card: (ctx, c, me) => `${caseRow(ctx, c, { closable: false, taskable: me.actions.includes("tasks.task.create"), tag: "div" })}
      <p><a href="#/concierge">${esc(ctx.t("waiting.cases.all"))}</a></p>`,
  },
  {
    id: "messages",
    rank: 2,
    action: "communication.conversation.read",
    load: async (json) => (await json(`${API}/attention`)).items.filter((i) => i.kind === "mention"),
    key: (m) => m.id,
    at: (m) => m.at,
    // What others say there in the meantime is no news for this person.
    news: (m) => [m.at, m.count, m.detail],
    card: messageCard,
    bind: bindMessages,
    refused: "waiting.message.failed",
  },
  {
    id: "answers",
    rank: 2,
    action: "concierge.chat.ask",
    icons: ["bell"],
    load: async (json) => (await json("/api/concierge/threads")).threads.filter((th) => th.unread_answers > 0),
    key: (th) => th.id,
    at: (th) => th.updated_at,
    card: answerCard,
  },
];

async function loadLater(json) {
  try {
    return await json(LATER);
  } catch (error) {
    if (error.signin) throw error;
    return null;
  }
}

// Every list this person may read: {source, items, later}, items null when it could not be
// loaded. later: what they set aside over all lists, null when that could not be read.
export async function loadWaiting(json, me) {
  const may = SOURCES.filter((s) => !s.action || me.actions.includes(s.action));
  const aside = loadLater(json);
  const lists = await Promise.all(may.map(async (source) => {
    try {
      return { source, items: await source.load(json) };
    } catch (error) {
      if (error.signin) throw error;
      return { source, items: null };
    }
  }));
  const later = await aside;
  return lists.map((list) => ({ ...list, later }));
}

export const waitingCount = (lists) => arrange(lists, Date.now()).waits.length;

const failedLines = (ctx, lists) => lists.filter(({ items }) => items === null)
  .map(({ source }) => `<p class="ds-callout ds-callout--warning">${esc(ctx.t(`waiting.${source.id}.failed`))}</p>`).join("");

// Setting one thing aside, or taking it back.
function laterPart(ctx, { later }, what) {
  const { t } = ctx;
  if (!later) return "";
  if (later.until) {
    return `<div class="mvd-form-actions"><span class="ds-muted">${esc(t("waiting.later.until", { when: formatDateTime(later.until) }))}</span>
      <button class="ds-btn" type="button" data-later-back>${esc(t("waiting.later.back"))}</button></div>`;
  }
  if (later.over) return `<p class="ds-muted">${esc(t("waiting.later.over"))}</p>`;
  if (!later.choices.length) return "";
  return `<details class="mvd-mon-more"><summary aria-label="${esc(t("waiting.later.named", { what }))}">${esc(t("waiting.later"))}</summary>
    <div class="mvd-form-actions">${later.choices.map((c) => `<button class="ds-btn" type="button" data-later="${esc(c.when)}">${esc(t(`waiting.later.${c.when}`, { when: formatDateTime(c.until) }))}</button>`).join("")}</div></details>`;
}

function itemHtml(ctx, entry, me) {
  const { source, item, at } = entry;
  const when = Number.isNaN(Date.parse(at)) ? "" : ` · ${esc(ctx.t("waiting.since", { when: formatDateTime(at) }))}`;
  const what = ctx.t(`waiting.${source.id}.one`);
  return `<li class="mvd-waiting__item" data-item="${esc(entry.key)}"><p class="ds-muted mvd-waiting__what">${esc(what)}${when}</p>${source.card(ctx, item, me)}<div data-later-part>${laterPart(ctx, entry, what)}</div></li>`;
}

export async function waitingSection(ctx) {
  const { t } = ctx;
  await Promise.all(SOURCES.flatMap((source) => source.icons || []).map(ctx.loadIcon));
  return `<section class="mvd-waiting" aria-labelledby="waiting-title"><div class="mvd-waiting__head"><h2 id="waiting-title" tabindex="-1"></h2>
    <p class="ds-muted" id="waiting-fresh"></p></div>
    <p id="waiting-said" role="status"></p>
    <div data-asked></div><div data-failed></div>
    <ul class="mvd-waiting__list" data-list="waits"></ul>
    <p data-waiting-none hidden>${esc(t("waiting.none"))}</p>
    <details class="mvd-mon-more" data-block="aside" hidden><summary></summary><ul class="mvd-waiting__list" data-list="aside"></ul></details>
    <details class="mvd-mon-more" data-block="running" hidden><summary></summary><ul class="mvd-waiting__list" data-list="running"></ul></details>
    <details class="mvd-mon-more" data-block="handled" hidden><summary></summary><ul class="mvd-waiting__list" data-list="handled"></ul></details>
    <p><a href="#/approvals">${esc(t("approvals.all"))}</a></p></section>`;
}

// What the person was asked and no longer waits since a day, with how it ended.
const HANDLED = {
  id: "handled",
  rank: 0,
  key: (r) => r.id,
  at: (r) => r.closed_at || r.decided_at || r.expires_at,
  card(ctx, r) {
    const { t } = ctx;
    const back = ["elsewhere", "withdrawn"].includes(r.status) && Date.parse(r.expires_at) > Date.now();
    const sent = r.decided_at && !r.fetched_at ? `<span class="ds-muted">${esc(t("waiting.handled.sent"))}</span>` : "";
    return `${line(`<a href="#/conversations?c=${esc(r.conversation)}&amp;r=${esc(r.id)}">${esc(r.asker_name)}: ${esc(r.summary)}</a>
      <span>${esc(outcomeText(ctx, r))}</span>${r.note ? `<span class="mvd-conv-text">${esc(r.note)}</span>` : ""}${sent}`)}
      ${back ? `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-back="${esc(r.id)}">${esc(t("waiting.handled.back"))}</button></div>` : ""}`;
  },
};

// The list on the page, and how it follows what changes. A card stays as it is until its own
// thing changes, so a note being typed is not lost. ``changed(count)`` hears what still waits.
export function bindWaiting(ctx, root, lists, me, changed) {
  const { t } = ctx;
  const box = root.querySelector(".mvd-waiting");
  const said = box.querySelector("#waiting-said");
  const shown = { waits: new Map(), aside: new Map(), running: new Map(), handled: new Map() };
  const last = new Map();
  let later = null;
  const find = (key) => box.querySelector(`[data-item="${CSS.escape(key)}"]`);
  const refused = (source) => (error) => { said.textContent = t(refusal(error, source.refused)); };
  // Reads everything again after a step of the person here.
  const again = async (json = ctx.json) => {
    me = await json("/api/core/me");
    const now = await loadWaiting(json, me);
    draw(now, await loadHandled(json));
    return now.every(({ items }) => items !== null);
  };

  function bind(entry, el) {
    if (!entry.source.bind) return;
    entry.source.bind(ctx, el, async (text) => {
      if (!box.isConnected) return;
      said.textContent = text;
      el.remove();
      shown.waits.delete(entry.key);
      shown.aside.delete(entry.key);
      const { id, key } = entry.source;
      last.set(id, (last.get(id) || []).filter((item) => key(item) !== key(entry.item)));
      // The button that had the focus is gone: go on from the heading above what is left.
      box.querySelector("#waiting-title").focus({ preventScroll: true });
      await again().catch((error) => { if (error.signin) throw error; });
    }, refused(entry.source), () => me);
  }

  const takeBack = (key) => ctx.json(`${LATER}/back`, { method: "POST", body: JSON.stringify({ item: key }) });

  function bindLater(entry, el) {
    for (const button of el.querySelectorAll("[data-later], [data-later-back]")) {
      button.addEventListener("click", async () => {
        if (answering(el)) return; // its answer is on its way
        const { later: when } = button.dataset;
        button.disabled = true;
        try {
          later = await (when
            ? ctx.json(LATER, { method: "POST", body: JSON.stringify({ item: entry.key, state: entry.state, when }) })
            : takeBack(entry.key));
        } catch (error) {
          if (error.signin) return ctx.signin();
          button.disabled = false;
          said.textContent = t("waiting.later.failed");
          return;
        }
        if (!box.isConnected) return;
        box.querySelector("#waiting-title").focus({ preventScroll: true });
        let text = when ? "waiting.later.done" : "waiting.later.was_back";
        try {
          await again();
          // It changed since this card was drawn, so it waits after all.
          const { source } = entry;
          const now = (last.get(source.id) || []).find((item) => source.key(item) === source.key(entry.item));
          if (when && now && newsState(source, now) !== entry.state) text = "waiting.later.changed";
        } catch (error) {
          if (error.signin) return ctx.signin(); // else it is kept; the page follows when it can read
        }
        button.disabled = false;
        said.textContent = t(text);
      });
    }
  }

  const busy = (el) => answering(el) || el.contains(document.activeElement);
  const filledIn = (field) => (field.matches("select")
    ? field.value !== (field.querySelector("option[selected]") || field.options[0])?.value
    : field.value !== field.defaultValue || Boolean(field.checked) !== Boolean(field.defaultChecked));
  // Drawn again later, when the person is done with it.
  const inUse = (el) => busy(el) || [...el.querySelectorAll("textarea, input, select")].some(filledIn);

  // ``stay``: the keys in the list or set aside; those are not gone but go to the other one.
  function place(name, entries, stay = new Set()) {
    const list = box.querySelector(`[data-list="${name}"]`);
    const { gone, draw: fresh } = changes(shown[name], entries);
    const from = { waits: "aside", aside: "waits" }[name];
    const own = (key) => list.querySelector(`[data-item="${CSS.escape(key)}"]`);
    const kept = (key) => { const el = own(key); return el && answering(el); };
    for (const key of gone) {
      if ((from && stay.has(key)) || kept(key)) continue; // kept: it goes when its answer is in
      own(key)?.remove();
      shown[name].delete(key);
    }
    let before = null;
    for (const entry of entries) {
      let el = own(entry.key);
      if (!el) {
        // From the other list it comes as it is, with what was filled in on it; while the person
        // is busy on it, it stays there until the next time.
        el = from && box.querySelector(`[data-list="${from}"] [data-item="${CSS.escape(entry.key)}"]`);
        if (el && busy(el)) continue;
        if (el) {
          list.insertBefore(el, before ? before.nextSibling : list.firstChild);
          shown[from].delete(entry.key);
        }
        if (el && inUse(el)) {
          el.querySelector("[data-later-part]").innerHTML = laterPart(ctx, entry, t(`waiting.${entry.source.id}.one`));
          bindLater(entry, el);
          shown[name].set(entry.key, ""); // drawn again when the person is done with it
        }
      }
      if (!el || (fresh.includes(entry.key) && !inUse(el))) {
        const made = document.createElement("template");
        made.innerHTML = itemHtml(ctx, entry, me);
        const next = made.content.firstElementChild;
        if (el) el.replaceWith(next);
        else list.insertBefore(next, before ? before.nextSibling : list.firstChild);
        el = next;
        bind(entry, el);
        bindLater(entry, el);
        shown[name].set(entry.key, drawnFrom(entry));
      }
      before = el;
    }
  }

  function draw(now, handled) {
    if (!box.isConnected) return;
    // A list that cannot be read now keeps what it showed.
    for (const { source, items } of now) if (items) last.set(source.id, items);
    later = now[0]?.later || keptLater(later, Date.now());
    const { waits, running, aside } = arrange(now.map((l) => ({ ...l, later, items: l.items || last.get(l.source.id) })), Date.now());
    const known = new Set([...shown.waits.keys(), ...shown.aside.keys()]);
    const first = box.dataset.drawn !== "1";
    box.dataset.drawn = "1";
    const stay = new Set([...waits, ...aside].map((e) => e.key));
    const count = waits.length;
    place("waits", waits, stay);
    const fold = (name, entries) => {
      place(name, entries, stay);
      const block = box.querySelector(`[data-block="${name}"]`);
      const number = block.querySelector("[data-list]").childElementCount;
      block.hidden = !number;
      block.querySelector("summary").textContent = t(`waiting.${name}`, { count: number });
    };
    fold("aside", aside);
    fold("running", running);
    if (handled) {
      fold("handled", handled.map((r) => ({ key: `handled:${r.id}`, source: HANDLED, item: r, at: HANDLED.at(r) })));
    }
    box.querySelector("#waiting-title").textContent = count ? t("waiting.title_count", { count }) : t("waiting.title");
    const failed = failedLines(ctx, now);
    box.querySelector("[data-failed]").innerHTML = failed;
    box.querySelector("[data-waiting-none]").hidden = Boolean(count || failed);
    const added = waits.filter((e) => !known.has(e.key)).length;
    if (added && !first) said.textContent = t(added === 1 ? "waiting.new_one" : "waiting.new", { count: added });
    changed(count);
  }

  box.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-back]");
    if (!button) return;
    button.disabled = true;
    try {
      await ctx.json(`${API}/requests/${encodeURIComponent(button.dataset.back)}/reopen`, { method: "POST" });
      // It may have been set aside before it was taken off the list.
      await takeBack(`requests:${button.dataset.back}`).catch((error) => { if (error.signin) throw error; });
      await again();
      said.textContent = t("waiting.handled.was_back");
      box.querySelector("#waiting-title").focus({ preventScroll: true });
    } catch (error) {
      if (error.signin) return ctx.signin();
      button.disabled = false;
      said.textContent = t(refusal(error, "approvals.failed"));
    }
  });

  draw(lists, null);
  loadHandled(ctx.json).then((handled) => draw(lists, handled)).catch(() => null);
  asked(ctx, box, me, find).catch((error) => { if (error.signin) ctx.signin(); });
  return {
    connected: () => box.isConnected,
    refresh: again,
    state(name) {
      const fresh = box.querySelector("#waiting-fresh");
      const text = name === "live" ? t("waiting.fresh", { when: formatClock(new Date()) })
        : t(`waiting.${name}`, { when: fresh.dataset.when || formatClock(new Date()) });
      if (name === "live") fresh.dataset.when = formatClock(new Date());
      if (fresh.textContent !== text) fresh.textContent = text;
    },
  };
}

async function loadHandled(json) {
  try {
    return (await json(`${API}/requests/handled`)).requests;
  } catch (error) {
    if (error.signin) throw error;
    return null;
  }
}

// The request a push message or a link points at: brought into view, or shown with how it ended.
async function asked(ctx, box, me, find) {
  const id = requestFromHash();
  if (!id) return;
  let el = find(`requests:${id}`);
  if (!el) {
    const found = await loadRequest(ctx.json, id).catch((error) => { if (error.signin) throw error; return null; });
    const place = box.querySelector("[data-asked]");
    place.innerHTML = found
      ? requestCard(ctx, { ...found, person: "" }, { me: me.id, open: true })
      : `<p class="ds-callout ds-callout--info">${esc(ctx.t("waiting.unknown"))}</p>`;
    el = place;
  }
  el.closest("details[data-block]")?.setAttribute("open", "");
  (el.querySelector("[data-request]") || el).classList.add("mvd-approval--focus");
  el.scrollIntoView({ block: "start" });
}
