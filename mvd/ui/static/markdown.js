// A small, safe Markdown renderer for wiki pages. Every character of the source is escaped
// first; only the structures below become HTML, so raw HTML in a page always shows as text.
// Supported: headings, paragraphs, lists, block quotes, fenced code, rules, `code`,
// **strong**, *emphasis* and links (http, https, mailto and wiki paths only).
// Plain ES module, no build step, no eval.
import { esc } from "/static/ds/js/nav.js";

const WIKI_PATH = /^[a-z0-9][a-z0-9-]*(?:\/[a-z0-9][a-z0-9-]*){0,5}$/;

// The address a link may go to, or "" when it may not be a link.
export function safeHref(target) {
  const href = String(target).trim();
  if (/^https?:\/\/[^\s"'<>]+$/i.test(href) || /^mailto:[^\s"'<>]+$/i.test(href)) return href;
  const path = href.replace(/^\//, "");
  if (WIKI_PATH.test(path)) return `#/docs?page=${path}`;
  return "";
}

// Inline marks on one line of source text. Code spans are taken out first, so marks inside
// them stay literal; the text around them is escaped before any tag is added.
function inline(text) {
  const parts = String(text).split(/(`[^`]+`)/);
  return parts
    .map((part) => {
      if (/^`[^`]+`$/.test(part)) return `<code>${esc(part.slice(1, -1))}</code>`;
      let html = esc(part);
      html = html.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (whole, label, target) => {
        // Escaped once already; undo only the entity for "&" to test the address.
        const href = safeHref(target.replace(/&amp;/g, "&"));
        if (!href) return label;
        const outside = /^(https?|mailto):/i.test(href) ? ' rel="noopener noreferrer" target="_blank"' : "";
        return `<a href="${esc(href)}"${outside}>${label}</a>`;
      });
      html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      html = html.replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
      return html;
    })
    .join("");
}

export function renderMarkdown(source) {
  const lines = String(source || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let paragraph = [];
  let list = null; // { tag, items }
  let quote = [];
  const flushParagraph = () => {
    if (paragraph.length) out.push(`<p>${paragraph.map(inline).join(" ")}</p>`);
    paragraph = [];
  };
  const flushList = () => {
    if (list) out.push(`<${list.tag}>${list.items.map((i) => `<li>${inline(i)}</li>`).join("")}</${list.tag}>`);
    list = null;
  };
  const flushQuote = () => {
    if (quote.length) out.push(`<blockquote><p>${quote.map(inline).join(" ")}</p></blockquote>`);
    quote = [];
  };
  const flush = () => { flushParagraph(); flushList(); flushQuote(); };
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    const fence = line.match(/^\s*```/);
    if (fence) {
      flush();
      const code = [];
      for (i += 1; i < lines.length && !/^\s*```/.test(lines[i]); i += 1) code.push(lines[i]);
      out.push(`<pre class="ds-pre"><code>${esc(code.join("\n"))}</code></pre>`);
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) {
      flush();
      // The page title is the page's own h1, so headings in the text start at h2.
      const level = Math.min(6, heading[1].length + 1);
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); out.push("<hr>"); continue; }
    const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      flushParagraph(); flushQuote();
      const tag = bullet ? "ul" : "ol";
      if (list && list.tag !== tag) flushList();
      if (!list) list = { tag, items: [] };
      list.items.push((bullet || numbered)[1]);
      continue;
    }
    const quoted = line.match(/^\s*>\s?(.*)$/);
    if (quoted) { flushParagraph(); flushList(); quote.push(quoted[1]); continue; }
    if (!line.trim()) { flush(); continue; }
    flushList(); flushQuote();
    paragraph.push(line.trim());
  }
  flush();
  return out.join("\n");
}
