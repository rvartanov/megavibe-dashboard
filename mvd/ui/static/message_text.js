import { esc } from "/static/ds/js/nav.js";

// The text of a message of the Concierge, or of a note on a case. The address of a page of MVD in it (#/approvals) is a
// link; nothing else is, so a text can never lead out of MVD. An address with a query stays text:
// that could open a form that is filled in already.
const PAGE = /(^|[\s(])(#\/[a-z][\w/-]*)(?![\w/?-])/g;

export function conciergeText(text) {
  return esc(text).replace(PAGE, '$1<a href="$2">$2</a>');
}
