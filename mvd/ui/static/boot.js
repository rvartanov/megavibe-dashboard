// Never an empty page: when the app does not start, say so, with the reason and a button to try
// again. A plain script without imports, so it runs when a module of the app does not.
{
  const SLOW = 15000; // milliseconds; the app draws over the message when it still comes
  const started = () => document.documentElement.dataset.started === "1";
  const show = (reason) => {
    const main = document.getElementById("main");
    const template = document.getElementById("boot-failed");
    if (started() || !main || !template || main.children.length) return;
    main.append(template.content.cloneNode(true));
    main.querySelector("[data-boot-reason]").textContent = reason;
    main.querySelector("[data-boot-again]").addEventListener("click", () => location.reload());
  };
  const failed = (reason) => {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => show(reason), { once: true });
    else show(reason);
  };
  // Capture: a script that cannot be fetched reports on its own element only.
  window.addEventListener("error", (event) => {
    if (event.message) failed(event.message);
    else if (event.target instanceof HTMLScriptElement) failed(new URL(event.target.src).pathname);
  }, true);
  window.addEventListener("unhandledrejection", (event) => failed(String(event.reason?.message || event.reason)));
  setTimeout(() => failed(`${SLOW / 1000} s`), SLOW);
}
