/* Searchable planting picker: a collapsed popover panel over the checkbox list, with selected chips. */
(() => {
  "use strict";
  if (!("showPopover" in HTMLElement.prototype)) return;
  document.querySelectorAll("[data-planting-picker]").forEach(picker => {
    const form = picker.closest("form");
    const trigger = picker.querySelector("[data-planting-trigger]");
    const panel = picker.querySelector("[data-planting-panel]");
    const search = picker.querySelector("[data-planting-search]");
    const noResults = picker.querySelector("[data-planting-no-results]");
    const chips = picker.querySelector("[data-planting-chips]");
    const count = picker.querySelector("[data-planting-count]");
    const chooseAll = picker.querySelector("[data-planting-choose-all]");
    if (!form || !trigger || !panel || !search || !picker.querySelector("input[type=checkbox]")) return;
    let rows = [];
    let anchor;
    let openAtPointerDown = false;

    function normalize(text) {
      return text.normalize("NFC").toLocaleLowerCase(document.documentElement.lang);
    }

    function rowOf(input) {
      // Climb from the input's label to the outermost wrapper that still holds only this
      // one choice, so the whole row hides whatever markup the widget renders. The climb
      // stops at the picker root, the panel and any wrapper holding picker chrome such as
      // the no-results message, so a row never becomes the panel itself.
      let row = input.closest("label") || input;
      while (
        row.parentElement &&
        !row.parentElement.hasAttribute("data-planting-picker") &&
        !row.parentElement.hasAttribute("data-planting-panel") &&
        !row.parentElement.querySelector("[data-planting-no-results]") &&
        row.parentElement.querySelectorAll("input[type=checkbox]").length === 1
      ) {
        row = row.parentElement;
      }
      return row;
    }

    function collect() {
      // Re-collected after a draft restore, which can recreate a checkbox row.
      rows = [...picker.querySelectorAll("input[type=checkbox]")].map(input => {
        const row = rowOf(input);
        return { input, row, text: row.textContent.replace(/\s+/g, " ").trim() };
      });
    }

    function filter() {
      const terms = normalize(search.value).trim().split(/\s+/).filter(Boolean);
      let visible = 0;
      for (const row of rows) {
        row.row.hidden = !terms.every(term => normalize(row.text).includes(term));
        if (!row.row.hidden) visible++;
      }
      if (noResults) noResults.hidden = visible > 0;
      if (count) count.textContent = `${visible} ${picker.dataset.matches}`;
    }

    function syncChips() {
      if (!chips) return;
      chips.replaceChildren();
      for (const row of rows) {
        if (!row.input.checked) continue;
        const chip = document.createElement("li");
        const text = document.createElement("span");
        text.textContent = row.text;
        chip.append(text);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "×";
        remove.setAttribute("aria-label", `${picker.dataset.plantingRemove}: ${row.text}`);
        remove.addEventListener("click", () => {
          row.input.checked = false;
          row.input.dispatchEvent(new Event("change", { bubbles: true }));
          trigger.focus({ preventScroll: true });
        });
        chip.append(remove);
        chips.append(chip);
      }
      chips.hidden = !chips.children.length;
    }

    function isOpen() { return panel.matches(":popover-open"); }
    function close(returnFocus = false) {
      if (isOpen()) panel.hidePopover();
      if (returnFocus) trigger.focus({ preventScroll: true });
    }
    function position() {
      const viewport = window.visualViewport;
      const topEdge = viewport?.offsetTop || 0;
      const leftEdge = viewport?.offsetLeft || 0;
      const heightAvailable = viewport?.height || innerHeight;
      const widthAvailable = viewport?.width || innerWidth;
      const below = topEdge + heightAvailable - anchor.bottom - 18;
      const above = anchor.top - topEdge - 18;
      const width = Math.min(Math.max(anchor.width, 360), widthAvailable - 24);
      // Leave room for actual choices below the search and above Done, even when the
      // trigger sits near the middle of a short viewport.
      const height = Math.min(520, Math.max(400, above, below), heightAvailable - 24);
      const openBelow = below >= Math.min(360, height) || below >= above;
      const top = openBelow ? anchor.bottom + 6 : anchor.top - height - 6;
      panel.style.width = `${width}px`;
      panel.style.height = `${height}px`;
      panel.style.left = `${Math.max(leftEdge + 12, Math.min(anchor.left, leftEdge + widthAvailable - width - 12))}px`;
      panel.style.top = `${Math.max(topEdge + 12, Math.min(top, topEdge + heightAvailable - height - 12))}px`;
    }
    function show(keyboard) {
      // Snapshot the anchor once: chip changes must not move an open picker.
      anchor = trigger.getBoundingClientRect();
      position();
      panel.showPopover();
      (keyboard ? search : trigger).focus({ preventScroll: true });
    }

    trigger.addEventListener("pointerdown", () => { openAtPointerDown = isOpen(); });
    trigger.addEventListener("click", event => {
      // Light dismiss may already have hidden the panel on the pointerdown outside it, so
      // a mouse click decides from the state the press started with; a keyboard click
      // (detail 0) never light-dismisses and reads the current state.
      if (event.detail === 0 ? isOpen() : openAtPointerDown) close();
      else show(event.detail === 0);
    });
    panel.addEventListener("beforetoggle", event => {
      trigger.setAttribute("aria-expanded", String(event.newState === "open"));
    });
    panel.addEventListener("mousedown", event => {
      // A row's text otherwise focuses the fieldset's tabindex=-1 ancestor before its
      // label activates the checkbox, moving focus mid-click.
      if (event.button === 0 && event.target.closest("label")) event.preventDefault();
    });
    form.addEventListener("keydown", event => {
      if (event.key === "Escape" && isOpen()) { event.preventDefault(); close(true); }
    });
    form.addEventListener("focusout", event => {
      // Label activation briefly clears focus; a null relatedTarget must not close it.
      if (event.relatedTarget && event.relatedTarget !== trigger && !picker.contains(event.relatedTarget)) close();
    });
    form.addEventListener("click", event => {
      // An error summary link can name the checkbox list inside the collapsed panel: open it first.
      const link = event.target.closest(".error-summary a");
      const href = link?.getAttribute("href");
      if (!href?.startsWith("#")) return;
      const target = panel.querySelector(href);
      if (!target) return;
      event.preventDefault();
      // A stale filter would leave the named choice hidden and unfocusable, so clear it first.
      search.value = "";
      filter();
      if (!isOpen()) show(true);
      // The link names the list wrapper, which cannot take focus itself; focus its first choice.
      const choice = target.matches("input[type=checkbox]")
        ? target
        : target.querySelector("input[type=checkbox]");
      if (choice) choice.focus();
    });
    form.addEventListener("form:busy", () => close());
    picker.querySelector("[data-planting-done]").addEventListener("click", () => close(true));
    if (chooseAll) {
      chooseAll.addEventListener("click", () => {
        // Only the rows the filter currently shows: hidden rows keep their state, a row
        // already checked stays checked, and no visible row makes the click a no-op. Each
        // newly checked row goes through the same change event an individual tick
        // dispatches, so the chips and draft capture follow along.
        for (const row of rows) {
          if (row.row.hidden || row.input.checked) continue;
          row.input.checked = true;
          row.input.dispatchEvent(new Event("change", { bubbles: true }));
        }
      });
    }
    search.addEventListener("input", filter);
    search.addEventListener("keydown", event => {
      if (event.key !== "Enter") return;
      // Enter moves to the first matching choice instead of submitting the form.
      event.preventDefault();
      const first = rows.find(row => !row.row.hidden);
      if (first) {
        first.input.focus({ preventScroll: true });
        first.row.scrollIntoView({ block: "nearest" });
      }
    });
    // One delegated listener: a draft restore can recreate checkbox rows.
    picker.addEventListener("change", event => {
      if (event.target.matches("input[type=checkbox]")) syncChips();
    });
    form.addEventListener("draft:restored", () => {
      collect();
      filter();
      syncChips();
    });
    function resized() { if (isOpen()) position(); }
    window.addEventListener("resize", resized);
    window.visualViewport?.addEventListener("resize", resized);
    window.visualViewport?.addEventListener("scroll", resized);

    // The trigger, search and footer are enhancements; without script the checkbox list stands.
    panel.setAttribute("popover", "auto");
    picker.classList.add("tags-enhanced");
    picker.querySelectorAll("[data-planting-search-panel], [data-planting-footer]").forEach(node => { node.hidden = false; });
    trigger.hidden = false;
    if (chooseAll) chooseAll.hidden = false;
    collect();
    filter();
    syncChips();
  });
})();
