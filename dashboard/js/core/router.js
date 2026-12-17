// Hash router: #/overview | #/hosts | #/host/<name>[/<tab>] | #/notifications | #/dcg

export const HOST_TABS = ["overview", "compute", "storage", "network", "services", "roles"];

export function parseRoute(hash = location.hash) {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const page = parts[0] || "overview";
  if (page === "host" && parts[1]) {
    return { page: "host", host: parts[1], tab: HOST_TABS.includes(parts[2]) ? parts[2] : "overview" };
  }
  if (["overview", "hosts", "notifications", "dcg"].includes(page)) return { page };
  return { page: "overview" };
}

export function hrefFor(route) {
  if (route.page === "host") {
    const tab = route.tab && route.tab !== "overview" ? `/${route.tab}` : "";
    return `#/host/${encodeURIComponent(route.host)}${tab}`;
  }
  return `#/${route.page}`;
}

export function navigate(route) {
  const target = hrefFor(route);
  if (location.hash === target) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = target;
}
