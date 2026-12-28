/* Searchable planting picker: a live filter over the checkbox list, with selected chips. */
(() => {
  "use strict";
  document.querySelectorAll("[data-planting-picker]").forEach(picker => {
    const search = picker.querySelector("[data-planting-search]");
    if (!search || !picker.querySelector("input[type=checkbox]")) return;
    const noResults = picker.querySelector("[data-planting-no-results]");
    const chips = picker.querySelector("[data-planting-chips]");
    const form = picker.closest("form");
    let rows = [];

    function normalize(text) {
      return text.normalize("NFC").toLocaleLowerCase(document.documentElement.lang);
    }

    function rowOf(input) {
      // Climb from the input's label to the outermost wrapper that still holds only this
      // one choice, so the whole row hides whatever markup the widget renders.
      let row = input.closest("label") || input;
      while (
        row.parentElement &&
        !row.parentElement.hasAttribute("data-planting-picker") &&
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
      rows.forEach(row => row.input.addEventListener("change", syncChips));
    }

    function filter() {
      const terms = normalize(search.value).trim().split(/\s+/).filter(Boolean);
      let count = 0;
      for (const row of rows) {
        row.row.hidden = !terms.every(term => normalize(row.text).includes(term));
        if (!row.row.hidden) count++;
      }
      if (noResults) noResults.hidden = count > 0;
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
        });
        chip.append(remove);
        chips.append(chip);
      }
      chips.hidden = !chips.children.length;
    }

    // The search field and chips are enhancements; without script the checkbox list stands.
    search.hidden = false;
    search.addEventListener("input", filter);
    form?.addEventListener("draft:restored", () => {
      collect();
      filter();
      syncChips();
    });
    collect();
    syncChips();
  });
})();
