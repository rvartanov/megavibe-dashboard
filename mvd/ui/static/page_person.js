// Whom this page was loaded for. A browser has one session for all its tabs, so somebody else may
// sign in while this page is open. Every request says whose page it comes from; MVD refuses it
// when the session is another person's by then (mvd/core/web.py, page_person). Set once: another
// person always gets a page of their own.
// Plain ES module, no build step.
let person = null;

export const pageFor = (id) => { person ||= id; };

/** The header for a request of this page; nothing before somebody signed in. */
export const personHeader = () => (person ? { "mvd-person": person } : {});

/** Whether an answer says that somebody else is signed in now; then the page has to start again. */
export const somebodyElse = (status, detail) => status === 409 && detail?.code === "other_session";
