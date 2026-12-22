// Certificates as rows, on the Domains page (all machines) and on a machine's own tab. Plain ES
// module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { watchLink } from "/static/watch_link.js";

// One shape per state, so it never rests on colour alone.
const ICON = { valid: "circle-check", managed: "circle-check", expiring: "triangle-alert", expired: "octagon-alert", not_in_storage: "clock", no_openssl: "circle-help", unknown: "circle-help" };
export const CERT_ICONS = [...new Set(Object.values(ICON))];

function row(ctx, cert, { machine, watch }) {
  const { t } = ctx;
  const expires = cert.expires ? t("system.certificate.expires", { date: formatDay(cert.expires) }) : "";
  // The machine itself does not trust it: expired, or of an authority it does not know.
  const trust = cert.verified === false ? t("system.machine.unverified") : "";
  // A machine's agent gives the issuer's own name; the server's Caddy one of ours.
  const known = `system.certificate.issuer.${cert.issuer}`;
  const issuer = t(known) === known ? cert.issuer || "" : t(known);
  const where = machine && cert.machine
    ? `<a href="#/machines/${esc(cert.machine)}?tab=certificates">${esc(t("system.certificate.machine", { name: cert.machine }))}</a>` : "";
  return `<li class="ds-card mvd-route"><span class="mvd-state mvd-cert--${esc(cert.state)}" aria-hidden="true">${ctx.icons.get(ICON[cert.state]) || ""}</span>
    <span class="mvd-route__body"><strong>${esc(cert.domain)}</strong>
    <span>${esc([t(`system.certificate.state.${cert.state}`), expires, trust].filter(Boolean).join(" · "))}</span>
    <span class="ds-muted">${[where, esc(issuer), watch ? watchLink(ctx, "tls", "host", cert.domain, cert.domain) : ""].filter(Boolean).join(" · ")}</span></span></li>`;
}

// ``machine``: also say, with a link, which machine serves each one. ``watch``: offer to watch it.
export const certificateList = (ctx, certificates, { machine, watch }) => (certificates.length
  ? `<ul class="mvd-routes">${certificates.map((c) => row(ctx, c, { machine, watch })).join("")}</ul>`
  : `<p>${esc(ctx.t("system.certificates.none"))}</p>`);
