// The menu model of the shell (docs/design/product.md section 1): what /api/core/nav answers,
// in the order of the design, for the design system's domain list and phone bar. No imports and
// no DOM, so it runs in the tests as it is.

// Reception stands alone and Settings comes last; the rest sits in these groups.
const GROUPS = ["estate", "ai", "access"];

// The order inside the groups. A page that is not listed comes after the listed ones.
const ORDER = [
  "search", "monitoring", "machines", "system", "domains", "services", "security", "vault", "docs",
  "concierge", "agents", "conversations", "tasks",
  "people", "roles", "log",
];

const place = (id) => (ORDER.includes(id) ? ORDER.indexOf(id) : ORDER.length);

export function menuModel(menu) {
  const entries = menu
    .flatMap((domain) => domain.items)
    .map((item) => ({
      id: item.path.slice(1),
      label: item.label,
      icon: item.icon,
      href: `#${item.path}`,
      group: item.group || "none",
    }));
  const reception = entries.find((e) => e.id === "reception") || null;
  const rest = entries.filter((e) => e !== reception);
  const has = (id) => rest.some((e) => e.id === id);
  // Until Machines has its own page, it is part of the system page.
  const machines = has("machines") ? "machines" : "system";
  for (const entry of rest) if (entry.id === "system") entry.short = "nav.system.short";
  return {
    reception,
    groups: GROUPS.map((group) => ({
      id: group,
      label: `nav.group.${group}`,
      domains: rest.filter((e) => e.group === group).sort((a, b) => place(a.id) - place(b.id)),
    })),
    pinned: ["monitoring", machines, "concierge"],
    manage: { id: "manage", label: "nav.group.manage", domains: rest.filter((e) => !GROUPS.includes(e.group)) },
    more: { label: "shell.more", title: "nav.more_title", icon: "ellipsis" },
  };
}

export const menuIcons = (menu) => [...new Set(["ellipsis", ...menu.flatMap((d) => d.items.map((i) => i.icon))])];
