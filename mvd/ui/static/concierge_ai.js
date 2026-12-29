// The AI inside MVD that answers as the Concierge (ADR 0023): one line on the Concierge page with
// its state and costs, the emergency stop, and looking for an answer while it works.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { inBackground } from "/static/live.js";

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
  const buttons = [
    ai.may_stop && !ai.stopped_at && ai.state !== "off"
      ? `<button class="ds-btn" type="button" data-ai="stop">${esc(t("concierge.page.ai.stop"))}</button>` : "",
    ai.may_resume && ai.stopped_at
      ? `<button class="ds-btn" type="button" data-ai="resume">${esc(t("concierge.page.ai.resume"))}</button>` : "",
    manages ? `<a class="ds-btn" href="#/settings?card=concierge">${esc(t("concierge.page.ai.settings"))}</a>` : "",
  ].join("");
  return `<section class="ds-card" aria-labelledby="concierge-ai"><h2 id="concierge-ai">${esc(t("concierge.page.ai"))}</h2>
    <p>${esc(text)}</p>
    ${buttons ? `<div class="mvd-form-actions">${buttons}</div>` : ""}
    <p class="ds-callout ds-callout--warning" role="alert" data-ai-said hidden></p></section>`;
}

/** done(text): draw the page again and say the text; signin(): sign in again; why(error): the
 * text for an error, which stands right under the button. */
export function bindAi(ctx, main, { done, signin, why }) {
  const said = main.querySelector("[data-ai-said]");
  for (const button of main.querySelectorAll("[data-ai]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      said.hidden = true;
      const what = button.dataset.ai;
      try {
        await ctx.json(`${API}/${what}`, { method: "POST" });
        await done(ctx.t(what === "stop" ? "concierge.page.ai.stopped" : "concierge.page.ai.resumed"));
      } catch (error) {
        button.disabled = false;
        if (error.signin) return signin();
        said.textContent = why(error);
        said.hidden = false;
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
      now = await inBackground(json)(`/api/concierge/threads/${encodeURIComponent(id)}`);
    } catch (error) {
      if (error.signin || error.status) return null;
      continue; // the connection was gone for a moment
    }
    if (!here()) return null;
    if (now.messages.length > had || !now.answering) return now;
  }
}
