/* Brand lever: which name the dashboard and the live map viewer show. Presentation only:
 * logo, favicon, page title and any element marked data-brand-name.
 *
 *   BRAND_LEVER = 0  ->  Marx
 *   BRAND_LEVER = 1  ->  Arco
 *
 * The lever is the default. The Marx/Arco switch in the top bar overrides it for this browser
 * (remembered in localStorage), and ?brand=marx or ?brand=arco in the URL overrides both.
 */
(() => {
  "use strict";

  const BRAND_LEVER = 1;

  const BRANDS = [
    { id: "marx", name: "Marx", logo: "brand/marx-logo.svg", icon: "brand/marx-icon.svg" },
    { id: "arco", name: "Arco", logo: "brand/arco-logo.svg", icon: "brand/arco-icon.svg" },
  ];
  const KEY = "brand";
  const byId = (id) => BRANDS.find((b) => b.id === id);

  const params = new URLSearchParams(location.search);
  const showSwitch = params.get("brands") === "1" || params.get("brand") === "marx";
  let stored = null;
  try { stored = localStorage.getItem(KEY); } catch { /* storage blocked: use the lever */ }
  let current = byId(params.get("brand")) || (showSwitch ? byId(stored) : null) || BRANDS[BRAND_LEVER] || BRANDS[0];

  function apply() {
    const others = BRANDS.filter((b) => b !== current).map((b) => b.name);
    // swap the name in the title, whether it's the bare name or "Name · Sitting"
    const title = document.title.replace(new RegExp(`^(${others.join("|")})\\b`), current.name);
    document.title = title || current.name;
    const icon = document.getElementById("brand-icon");
    if (icon) icon.href = current.icon;
    const logo = document.getElementById("brand-logo");
    if (logo) { logo.src = current.logo; logo.alt = current.id; }
    document.querySelectorAll("[data-brand-name]").forEach((el) => { el.textContent = current.name; });
    document.querySelectorAll("#brand-switch [data-brand]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.brand === current.id));
    });
    document.documentElement.dataset.brand = current.id;
  }

  function set(id) {
    const next = byId(id);
    if (!next || next === current) return;
    current = next;
    try { localStorage.setItem(KEY, id); } catch { /* still switches for this page */ }
    apply();
  }

  window.BRAND = {
    get name() { return current.name; },
    get id() { return current.id; },
    set,
  };

  apply();
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    const sw = document.getElementById("brand-switch");
    if (sw) {
      sw.hidden = !showSwitch;
      sw.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-brand]");
        if (btn) set(btn.dataset.brand);
      });
    }
  });
})();
