/* Revisión de la Ley de España: progressive enhancement only. Every page works without this script:
 * the findings list shows every card and the filters simply do nothing. No network requests, no storage. */
(() => {
  "use strict";

  const FILTERS = ["categoria", "gravedad", "norma", "carril"];

  function initFilters() {
    const form = document.querySelector("form.filters");
    const list = document.querySelector("[data-findings-list]");
    if (!form || !list) return;
    const cards = Array.from(list.querySelectorAll("article.card"));
    const count = form.querySelector("[data-filter-count]");
    const empty = document.querySelector("[data-filter-empty]");
    const template = count ? count.dataset.template || "{n}" : "{n}";
    const params = new URLSearchParams(location.search);

    FILTERS.forEach((name) => {
      const select = form.elements.namedItem(name);
      const wanted = params.get(name);
      if (select && wanted && Array.from(select.options).some((o) => o.value === wanted)) select.value = wanted;
    });

    function apply(push) {
      const active = {};
      FILTERS.forEach((name) => {
        const select = form.elements.namedItem(name);
        if (select && select.value) active[name] = select.value;
      });
      let shown = 0;
      cards.forEach((card) => {
        const match = Object.entries(active).every(([name, value]) => card.dataset[name] === value);
        card.hidden = !match;
        if (match) shown += 1;
      });
      if (count) count.textContent = template.replace("{n}", String(shown));
      if (empty) empty.hidden = shown !== 0;
      if (push) {
        const next = new URLSearchParams(active);
        const query = next.toString();
        history.replaceState(null, "", location.pathname + (query ? "?" + query : "") + location.hash);
      }
    }

    form.addEventListener("change", () => apply(true));
    form.addEventListener("submit", (event) => { event.preventDefault(); apply(true); });
    form.addEventListener("reset", () => setTimeout(() => apply(true), 0));
    apply(false);
  }

  function initLeadPrefill() {
    const field = document.querySelector("form.lead-form input[name='norma']");
    if (!field) return;
    const norma = new URLSearchParams(location.search).get("norma");
    if (norma && /^BOE-[A-Z]-\d{4}-\d{1,6}$/.test(norma)) field.value = norma;
  }

  document.addEventListener("DOMContentLoaded", () => {
    initFilters();
    initLeadPrefill();
  });
})();
