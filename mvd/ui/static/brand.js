// The app's own face (interface rule 46): the full figure on sign-in, first run, empty pages,
// errors and About, and MegaVibe as the umbrella. The files are copies of the approved artwork
// in brand/; the header and the footer in index.html use the same ones. Both the light and the
// dark drawing are in the page and app.css shows the one of the theme. Decorative: the words
// next to it say the same, so the images have an empty alt.
import { esc } from "/static/ds/js/nav.js";

const drawing = (name, theme, size) =>
  `<img class="mvd-art mvd-art--${theme}" src="/static/icons/${name}-${theme}.svg" alt="" width="${size}" height="${size}">`;
const both = (name, size) => drawing(name, "light", size) + drawing(name, "dark", size);

export const figure = (size = 72) => `<span class="mvd-figure">${both("app-icon", size)}</span>`;

// A whole page that is empty or could not load: the figure above what the page says.
export const figurePage = (html) => `<div class="mvd-figure-page">${figure()}${html}</div>`;

// Something could not be read. The button reads the page again (app.js listens for it).
// more: markup after the words, such as a link.
const again = (t) => `<button class="ds-btn" type="button" data-load-again>${esc(t("error.again"))}</button>`;
export const notLoaded = (t, words = t("error.load"), more = "") =>
  figurePage(`<p class="ds-callout ds-callout--danger" role="alert"><span>${esc(words)}${more}</span></p>${again(t)}`);

export const partOf = (t) =>
  `<a class="mvd-part-of" href="https://megavibe.nl">${both("megavibe-mark", 20)}<span>${esc(t("brand.part_of"))}</span></a>`;
