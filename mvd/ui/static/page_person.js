// Whom this page was loaded for. A browser has one session for all its tabs, so somebody else may
// sign in while this page is open. Every request says whose page it comes from; MVD refuses it
// when the session is another person's by then (mvd/core/web.py, page_person). Set once: another
// person always gets a page of their own.
// Plain ES module, no build step.
import { leaveFreely } from "/static/leave.js";

let person = null;

export const pageFor = (id) => { person ||= id; };

/** The header for a request of this page; nothing before somebody signed in. */
export const personHeader = () => (person ? { "mvd-person": person } : {});

/** Whether an answer says that somebody else is signed in now; then the page has to start again. */
export const somebodyElse = (status, detail) => status === 409 && detail?.code === "other_session";

/** Loads the page again, as the one who is signed in now. Never resolves: nothing of this page goes on. */
export function startAgain() {
  leaveFreely();
  location.reload();
  return new Promise(() => {});
}

/** Signs the person of this page out, and nobody else. False: it did not work, the session is still there. */
export async function endSession() {
  const response = await fetch("/api/core/session", { method: "DELETE", headers: personHeader() }).catch(() => null);
  if (response?.status === 409 && somebodyElse(409, (await response.json().catch(() => null))?.detail)) await startAgain();
  return Boolean(response?.ok);
}

// What somebody typed stays in this tab when the page loads again, also as another person's. So a
// draft says whose it is, and only that person gets it back.
export const CONCIERGE_DRAFT = "mvd-concierge-draft";
export const keepDraft = (key, value) => { if (person) sessionStorage.setItem(key, JSON.stringify({ person, value })); };
export const dropDraft = (key) => sessionStorage.removeItem(key);

/** The draft of the person of this page, or null; one of anybody else is thrown away. */
export function draftOf(key) {
  try {
    const kept = JSON.parse(sessionStorage.getItem(key) || "null");
    if (kept && person && kept.person === person) return kept.value;
  } catch { /* not a draft */ }
  dropDraft(key);
  return null;
}
