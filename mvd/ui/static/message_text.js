import { esc } from "/static/ds/js/nav.js";

// The text of a message of the Concierge, or of a note on a case. The address of a page of MVD in it (#/approvals) is a
// link; nothing else is, so a text can never lead out of MVD. An address with a query stays text:
// that could open a form that is filled in already.
const PAGE = /(^|[\s(])(#\/[a-z][\w/-]*)(?![\w/?-])/g;

export function conciergeText(text) {
  return esc(text).replace(PAGE, '$1<a href="$2">$2</a>');
}

// Which model gave an answer, and when that was the fallback, why (ADR 0029).
export function madeBy(t, m) {
  if (!m.made_by) return "";
  const parts = (source) => { const at = `${source}/`.indexOf("/"); return { provider: t(`settings.choice.${source.slice(0, at)}`), model: source.slice(at + 1) }; };
  const at = (m.moved || "").lastIndexOf(" "); // the name of a chat can have spaces
  const [first, why] = at < 0 ? ["", ""] : [m.moved.slice(0, at), m.moved.slice(at + 1)];
  const moved = why ? ` ${t("concierge.page.moved", { provider: parts(first).provider, why: t(`concierge.page.moved.${why}`) })}.` : "";
  return `<br><small class="ds-muted">${esc(`${t("concierge.page.made_by", parts(m.made_by))}.${moved}`)}</small>`;
}
