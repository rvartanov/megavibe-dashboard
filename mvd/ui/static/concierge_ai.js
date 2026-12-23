// The AI inside MVD that answers as the Concierge (ADR 0023): one line on the Concierge page with
// its state and costs, the emergency stop, and looking for an answer while it works.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";

const API = "/api/concierge/ai";
const LOOK_AGAIN = 3000; // milliseconds

/** The state, or null for who may not see it. */
export async function loadAi(json) {
  try {
    return await json(API);
  } catch (error) {
    if (error.signin || error.status !== 403) throw error;
    return null;
  }
}

/** The block on the page; nothing while it is off for who could not turn it on. */
export function aiBlock(ctx, ai, actions) {
  if (ai === null) return "";
  const { t } = ctx;
  const manages = actions.includes("core.settings.manage");
  if (ai.state === "off" && !manages) return "";
  const text = t(`concierge.page.ai.${ai.state}`, { spent: ai.spent, limit: ai.limit });
  const makes = ai.missing.includes("concierge.ai.agent") && actions.includes("core.role.manage");
  const buttons = [
    ai.may_stop && !ai.stopped_at && ai.state !== "off"
      ? `<button class="ds-btn" type="button" data-ai="stop">${esc(t("concierge.page.ai.stop"))}</button>` : "",
    ai.may_resume && ai.stopped_at
      ? `<button class="ds-btn" type="button" data-ai="resume">${esc(t("concierge.page.ai.resume"))}</button>` : "",
    makes ? `<button class="ds-btn" type="button" data-ai="make">${esc(t("concierge.page.ai.make", { name: ai.agent }))}</button>` : "",
    manages ? `<a class="ds-btn" href="#/settings?card=concierge">${esc(t("concierge.page.ai.settings"))}</a>` : "",
  ].join("");
  return `<section class="ds-card" aria-labelledby="concierge-ai"><h2 id="concierge-ai">${esc(t("concierge.page.ai"))}</h2>
    <p>${esc(text)}</p>${makes ? `<p class="ds-muted">${esc(t("concierge.page.ai.make_about"))}</p>` : ""}
    ${buttons ? `<div class="mvd-form-actions">${buttons}</div>` : ""}</section>`;
}

// Which text says what came of making the agent.
async function make(json, name) {
  try {
    await json(`${API}/agent`, { method: "POST", body: JSON.stringify({ name }) });
    return "made";
  } catch (error) {
    if (error.signin || ![400, 404, 409, 422].includes(error.status)) throw error;
    return error.status === 404 ? "no_role" : "not_made";
  }
}

/** done(text): draw the page again and say the text; failed(error): say why not. */
export function bindAi(ctx, main, ai, { done, failed }) {
  for (const button of main.querySelectorAll("[data-ai]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      const what = button.dataset.ai;
      try {
        if (what === "make") {
          return await done(ctx.t(`concierge.page.ai.${await make(ctx.json, ai.agent)}`, { name: ai.agent }));
        }
        await ctx.json(`${API}/${what}`, { method: "POST" });
        await done(ctx.t(what === "stop" ? "concierge.page.ai.stopped" : "concierge.page.ai.resumed"));
      } catch (error) {
        button.disabled = false;
        failed(error);
      }
    });
  }
}

/** While an answer is on its way: look again until the thread has more messages or nothing
 * works on it any more. here(): whether the page still shows the thread. */
export async function lookForAnswer(json, id, had, here) {
  for (;;) {
    await new Promise((resolve) => { setTimeout(resolve, LOOK_AGAIN); });
    if (!here()) return null;
    let now;
    try {
      now = await json(`/api/concierge/threads/${encodeURIComponent(id)}`);
    } catch (error) {
      if (error.signin || error.status) return null;
      continue; // the connection was gone for a moment
    }
    if (!here()) return null;
    if (now.messages.length > had || !now.answering) return now;
  }
}
