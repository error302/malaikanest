(() => {
  const catalogue = document.querySelector("[data-catalogue]");
  if (!catalogue) return;

  let pending;
  const close = (menu, restoreFocus = false) => {
    menu.open = false;
    if (restoreFocus) menu.querySelector("summary").focus();
  };

  function fitMenus() {
    catalogue.querySelectorAll("[data-catalogue-menu][open]").forEach(menu => {
      const panel = menu.querySelector(".coast-filter-panel, .coast-sort-list");
      if (panel.matches(".coast-filter-panel") && matchMedia("(max-width: 639px)").matches) {
        panel.style.removeProperty("--menu-room");
        panel.classList.remove("opens-up");
        return;
      }
      const trigger = menu.querySelector("summary").getBoundingClientRect();
      const above = trigger.top;
      const below = window.innerHeight - trigger.bottom;
      const opensUp = panel.scrollHeight > below && above > below;
      panel.classList.toggle("opens-up", opensUp);
      panel.style.setProperty("--menu-room", `${Math.max(0, (opensUp ? above : below) - 12)}px`);
    });
  }

  catalogue.addEventListener("toggle", event => {
    if (event.target.matches("[data-catalogue-menu], [data-filter-group]")) fitMenus();
  }, true);
  window.addEventListener("resize", fitMenus);
  window.addEventListener("scroll", fitMenus, { passive: true });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    catalogue.querySelectorAll("[data-catalogue-menu][open]").forEach(menu => close(menu, true));
  });

  async function load(url, link) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    catalogue.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(url, { signal: request.signal });
      if (!response.ok) throw new Error("Catalogue unavailable");
      const next = new DOMParser().parseFromString(await response.text(), "text/html");
      const replacement = next.querySelector("[data-catalogue]");
      if (!replacement) throw new Error("Missing catalogue");
      if (request.signal.aborted) return;

      const panel = catalogue.querySelector(".coast-filter-panel");
      const filterMenu = panel.closest("details");
      const keepFilters = filterMenu.open;
      const expandedGroups = Array.from(panel.querySelectorAll("[data-filter-group][open]"), group => group.dataset.filterGroup);
      const group = link?.closest("[data-filter-group]")?.dataset.filterGroup;
      const option = link?.dataset.filterOption;
      const scrollTop = panel.scrollTop;
      catalogue.replaceChildren(...replacement.childNodes);
      document.title = next.title;
      document.querySelectorAll('form[role="search"] input[name="q"][id]').forEach(input => {
        const updated = next.getElementById(input.id);
        if (updated && document.activeElement !== input) input.value = updated.value;
      });
      if (link && location.href !== url) history.pushState({ catalogueUrl: url }, "", url);

      const updatedFilters = catalogue.querySelector(".coast-filter-menu");
      if (keepFilters) {
        updatedFilters.open = true;
        updatedFilters.querySelectorAll("[data-filter-group]").forEach(section => {
          section.open = expandedGroups.includes(section.dataset.filterGroup);
        });
        updatedFilters.querySelector(".coast-filter-panel").scrollTop = scrollTop;
        if (group) {
          const section = Array.from(updatedFilters.querySelectorAll("[data-filter-group]")).find(item => item.dataset.filterGroup === group);
          const control = Array.from(section.querySelectorAll("[data-filter-option]")).find(item => item.dataset.filterOption === option);
          control?.focus({ preventScroll: true });
        }
      } else if (link) {
        const trigger = link.closest(".coast-sort-menu") ? ".coast-sort-trigger" : ".coast-filter-trigger";
        catalogue.querySelector(trigger).focus({ preventScroll: true });
      }
    } catch (error) {
      if (!request.signal.aborted) {
        if (link) location.assign(url);
        else location.reload();
      }
    } finally {
      if (pending === request) catalogue.removeAttribute("aria-busy");
    }
  }

  document.addEventListener("click", (event) => {
    const target = event.target;
    const link = target.closest("[data-catalogue-link]");
    const keepFilters = link && !link.closest(".coast-sort-menu");
    catalogue.querySelectorAll("[data-catalogue-menu][open]").forEach(menu => {
      if (!menu.contains(target) && !(keepFilters && menu.matches(".coast-filter-menu"))) close(menu);
    });
    const done = target.closest("[data-catalogue-close]");
    if (done) close(done.closest("[data-catalogue-menu]"), true);
    if (!link || event.defaultPrevented || event.button !== 0 ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const sort = link.closest(".coast-sort-menu");
    if (sort) close(sort, true);
    load(link.href, link);
  });

  window.addEventListener("popstate", () => load(location.href));
})();
