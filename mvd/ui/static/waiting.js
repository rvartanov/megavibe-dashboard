// What waits on this person: one list of sources, read once for both the Reception and the
// number in the menu. A new kind of waiting work is one more entry in SOURCES. Plain ES module,
// no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { approvalCard, bindApprovals, refusal } from "/static/approvals.js";
import { bindProposals, proposalRow } from "/static/proposals.js";
import { REQUEST_ICONS, bindRequests, requestCard } from "/static/requests.js";
import { CASE_ICONS, caseRow } from "/static/cases.js";
import { TASK_ICONS, waitingTaskRows, waitingTasks } from "/static/tasks.js";
import { waitingWiki, waitingWikiRows } from "/static/wiki_proposals.js";

const cards = (html) => `<ul class="mvd-approvals">${html.join("")}</ul>`;
const rows = (html) => `<ul class="mvd-routes">${html.join("")}</ul>`;

function answerRow(ctx, thread) {
  const { t } = ctx;
  return `<li class="mvd-route"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("bell") || ""}</span>
    <span class="mvd-route__body"><a href="#/concierge?thread=${esc(thread.id)}">${esc(t(thread.unread_answers === 1 ? "waiting.answer_one" : "waiting.answer_new", { count: thread.unread_answers }))}</a>
    <span class="ds-muted">${esc(formatDateTime(thread.updated_at))}</span></span></li>`;
}

// id: names the texts waiting.<id> (heading) and waiting.<id>.failed. action: the right it
// takes to read the list; without it the source is skipped (a refused read is recorded).
// load: the items. body: their HTML. bind: the buttons; after(said, card) once one is decided.
// refused: what a 403 on a decision means here.
const SOURCES = [
  {
    id: "requests",
    icons: REQUEST_ICONS,
    load: async (json) => (await json("/api/communication/requests?state=pending&for_me=true")).requests,
    body: (ctx, items, me) => cards(items.map((r) => `<li>${requestCard(ctx, r, { me: me.id, open: true, level: 4 })}</li>`)),
    bind: bindRequests,
  },
  {
    id: "approvals",
    load: async (json) => (await json("/api/core/approvals")).to_decide,
    body: (ctx, items) => cards(items.map((a) => approvalCard(ctx, a, { level: 4 }))),
    bind: bindApprovals,
    refused: "approvals.fresh",
  },
  {
    id: "proposals",
    load: async (json) => (await json("/api/core/proposals")).to_decide,
    body: (ctx, items) => cards(items.map((p) => proposalRow(ctx, p))),
    bind: bindProposals,
    refused: "concierge.page.error.forbidden",
  },
  {
    id: "wiki",
    action: "docs.page.read",
    load: waitingWiki,
    body: waitingWikiRows,
  },
  {
    id: "tasks",
    action: "tasks.task.read",
    icons: TASK_ICONS,
    load: waitingTasks,
    body: waitingTaskRows,
  },
  {
    // Closing a case is on the Concierge page.
    id: "cases",
    action: "concierge.case.read",
    icons: CASE_ICONS,
    load: async (json) => (await json("/api/concierge/cases")).cases,
    body: (ctx, items, me) => `${rows(items.map((c) => caseRow(ctx, c, { closable: false, taskable: me.actions.includes("tasks.task.create") })))}
      <p><a href="#/concierge">${esc(ctx.t("waiting.cases.all"))}</a></p>`,
  },
  {
    id: "answers",
    action: "concierge.chat.ask",
    icons: ["bell"],
    load: async (json) => (await json("/api/concierge/threads")).threads.filter((th) => th.unread_answers > 0),
    body: (ctx, items) => rows(items.map((th) => answerRow(ctx, th))),
  },
];

// Every list this person may read: {source, items}, items null when it could not be loaded.
export async function loadWaiting(json, me) {
  const may = SOURCES.filter((s) => !s.action || me.actions.includes(s.action));
  return Promise.all(may.map(async (source) => {
    try {
      return { source, items: await source.load(json) };
    } catch (error) {
      if (error.signin) throw error;
      return { source, items: null };
    }
  }));
}

export const waitingCount = (lists) => lists.reduce((sum, { items }) => sum + (items ? items.length : 0), 0);

const heading = (ctx, id, count) => ctx.t(`waiting.${id}`, { count });

export async function waitingSection(ctx, lists, me) {
  const { t } = ctx;
  await Promise.all(lists.flatMap(({ source }) => (source.icons || []).map(ctx.loadIcon)));
  const failed = lists.filter(({ items }) => items === null);
  const blocks = lists.filter(({ items }) => items?.length).map(({ source, items }) =>
    `<section class="mvd-waiting" aria-labelledby="waiting-${source.id}" data-waiting="${source.id}" data-count="${items.length}">
      <h3 id="waiting-${source.id}">${esc(heading(ctx, source.id, items.length))}</h3>${source.body(ctx, items, me)}</section>`);
  return `<section aria-labelledby="waiting-title"><h2 id="waiting-title" tabindex="-1">${esc(t("waiting.title"))}</h2>
    <p id="waiting-said" role="status"></p>
    ${failed.map(({ source }) => `<p class="ds-callout ds-callout--warning">${esc(t(`waiting.${source.id}.failed`))}</p>`).join("")}
    ${blocks.join("")}<p data-waiting-none${blocks.length || failed.length ? " hidden" : ""}>${esc(t("waiting.none"))}</p>
    <p><a href="#/approvals">${esc(t("approvals.all"))}</a></p></section>`;
}

// Decisions in place. A decided card leaves the page and the rest stays as it is, so a note
// being typed on another card is not lost. ``changed(count)`` hears what still waits.
export function bindWaiting(ctx, root, lists, changed) {
  const said = root.querySelector("#waiting-said");
  let left = waitingCount(lists);
  for (const { source, items } of lists) {
    if (!items?.length || !source.bind) continue;
    const block = root.querySelector(`[data-waiting="${source.id}"]`);
    const after = async (text, card) => {
      // The person went elsewhere meanwhile; the page they are on now is not this one.
      if (!block.isConnected) return;
      (card.closest("li") || card).remove();
      left -= 1;
      const count = Number(block.dataset.count) - 1;
      block.dataset.count = String(count);
      if (count) block.querySelector("h3").textContent = heading(ctx, source.id, count);
      else block.remove();
      if (!left && !lists.some((l) => l.items === null)) root.querySelector("[data-waiting-none]").hidden = false;
      said.textContent = text;
      // The button that had the focus is gone: go on from the heading above what is left.
      root.querySelector("#waiting-title").focus({ preventScroll: true });
      changed(left);
    };
    source.bind(ctx, block, after, (error) => {
      said.textContent = ctx.t(refusal(error, source.refused));
    });
  }
}
