/* Repeatable planting-action blocks: choice switching, cycle loads, date defaults, minimize and removal. */
(() => {
  "use strict";
  const form = document.getElementById("capture-form");
  const blocksRoot = form?.querySelector("[data-action-blocks]");
  if (!form || !blocksRoot) return;
  const addButton = form.querySelector("[data-action-add]");
  const save = document.getElementById("save-entry");
  const date = form.elements.namedItem("date");
  const overrides = form.elements.namedItem("date_overrides");
  const overridden = new Set(overrides.value.split(",").filter(Boolean));
  const blocks = new Map();
  const byDetails = new WeakMap();
  const added = new Set();
  // The field name stems one block owns; block n >= 1 prefixes every one with block<n>-.
  const stems = ["planting_action", "action_planting", "action_plantings", "planting-", "event-", "first_event-", "cycle-"];
  // From settings.DIARY_MAX_ACTION_BLOCKS via the photo_limits context processor;
  // the server refuses louder submissions, so a missing value must not block adding.
  const MAX_BLOCKS = Number(form.dataset.maxActionBlocks) || Infinity;
  let nextIndex = 1;

  function blockOf(node) {
    const details = node.closest?.("[data-planting-action]");
    return details ? byDetails.get(details) : undefined;
  }

  // The unbound form renders exactly one block and offers no empty prefixed block to clone,
  // so a new block is copied from block 0's markup with every name and id re-prefixed.
  function rewriteNames(root, index) {
    const prefix = `block${index}-`;
    const named = value => stems.some(stem => value.startsWith(stem)) ? prefix + value : value;
    const identified = value => value.startsWith("id_") && stems.some(stem => value.slice(3).startsWith(stem))
      ? `id_${prefix}${value.slice(3)}` : value;
    for (const element of [root, ...root.querySelectorAll("*")]) {
      for (const attribute of ["name", "data-field-errors", "data-form-field-errors"]) {
        const value = element.getAttribute(attribute);
        if (value) element.setAttribute(attribute, named(value));
      }
      for (const attribute of ["id", "for"]) {
        const value = element.getAttribute(attribute);
        if (value) element.setAttribute(attribute, identified(value));
      }
      for (const attribute of ["aria-describedby", "aria-controls"]) {
        const value = element.getAttribute(attribute);
        if (value) element.setAttribute(attribute, value.split(/\s+/).map(identified).join(" "));
      }
    }
  }

  function normalize(root) {
    // A clone must look like a fresh unbound block, not like the block it was copied from.
    root.querySelectorAll("noscript").forEach(node => node.remove());
    root.querySelectorAll(".errorlist, .field-errors").forEach(node => node.replaceChildren());
    root.querySelectorAll("[aria-invalid]").forEach(node => node.removeAttribute("aria-invalid"));
    root.querySelectorAll("[data-ready]").forEach(node => { delete node.dataset.ready; });
    // Member snapshot fields belong to the cycle the source block loaded, not to a fresh block.
    root.querySelectorAll("[data-cycle-evaluations]").forEach(node => node.remove());
    for (const input of [...root.querySelectorAll("input")]) {
      if (/^(?:cycle-)?(?:evaluation|member_version)_[1-9]\d*$/.test(input.name)) input.remove();
    }
    root.querySelectorAll("[data-photo-picker]").forEach(picker => {
      // photos.js enhances each picker once at load; a cloned picker keeps its native file inputs.
      const native = picker.querySelector("[data-native-photos]");
      if (native) native.hidden = false;
      const chooser = picker.querySelector("[data-photo-chooser]");
      if (chooser) {
        chooser.hidden = true;
        chooser.removeAttribute("aria-describedby");
      }
      picker.querySelectorAll("[data-photo-previews], [data-photo-count]").forEach(node => node.replaceChildren());
      const warning = picker.querySelector("[data-photo-limit-warning]");
      if (warning) warning.hidden = true;
    });
    for (const input of root.querySelectorAll("input, select, textarea")) {
      if (input.type === "checkbox" || input.type === "radio") {
        input.checked = false;
        input.removeAttribute("checked");
      } else if (input.tagName === "SELECT") {
        input.selectedIndex = 0;
        for (const option of input.options) option.removeAttribute("selected");
      } else if (input.type === "file") {
        input.value = "";
      } else {
        input.value = "";
        if (input.tagName === "TEXTAREA") input.textContent = "";
        else input.setAttribute("value", "");
      }
    }
    const details = root.querySelector("[data-planting-action]");
    details.removeAttribute("open");
    details.hidden = false;
    root.querySelector("[data-action-tools]").hidden = true;
    root.querySelector("[data-action-minimized]").hidden = true;
    return root;
  }

  function setupBlock(wrapper, index) {
    const details = wrapper.querySelector("[data-planting-action]");
    const prefix = index ? `block${index}-` : "";
    const name = base => prefix + base;
    const field = base => details.querySelector(`[name="${name(base)}"]`);
    const action = field("planting_action");
    const planting = field("action_planting");
    const existing = wrapper.querySelector("[data-existing-planting]");
    const plantings = wrapper.querySelector("[data-existing-plantings]");
    const status = wrapper.querySelector("[data-action-status]");
    const load = wrapper.querySelector("[data-action-load]");
    const tools = wrapper.querySelector("[data-action-tools]");
    const minimizeButton = wrapper.querySelector("[data-action-minimize]");
    const bar = wrapper.querySelector("[data-action-minimized]");
    const summaryText = wrapper.querySelector("[data-action-summary-text]");
    const crop = field("planting-crop");
    const variety = field("planting-variety");
    const label = field("planting-label");
    const generated = field("planting-generated_label");
    const defaults = new Map();
    let controller;
    let loaded = field("cycle-expected_updated_at")?.value ? planting.value : "";
    let loading = false;
    let minimized = false;
    let customLabel = Boolean(label.value && label.value !== generated.value);

    function follow(input, year = false) {
      if (!input || defaults.has(input)) return;
      defaults.set(input, {year, automatic: !overridden.has(input.name) && (!input.value || input.value === (year ? date.value.slice(0, 4) : date.value))});
      input.addEventListener("input", () => {
        defaults.get(input).automatic = false;
        overridden.add(input.name);
        overrides.value = [...overridden].join(",");
      });
    }
    function newDefaults() {
      follow(field("planting-start_year"), true);
      follow(field("planting-started_on"));
      follow(field("planting-completed_on"));
      follow(field("event-actual_date"));
      follow(field("first_event-actual_date"));
    }
    function cycleDefaults() {
      for (const base of ["cycle-started_on", "cycle-completed_on"]) {
        const input = field(base);
        if (input) {
          defaults.set(input, {year: false, automatic: false});
          input.addEventListener("input", () => { defaults.get(input).automatic = false; });
        }
      }
    }
    function applyDefaults() {
      defaults.forEach((state, input) => {
        if (state.automatic) input.value = state.year ? date.value.slice(0, 4) : date.value;
      });
    }
    function updateVarieties() {
      for (const option of variety.options) {
        option.hidden = Boolean(crop.value && option.value && option.dataset.crop && option.dataset.crop !== crop.value);
        option.disabled = option.hidden;
      }
      if (!customLabel) {
        const cropName = crop.selectedOptions[0]?.dataset.recordName || "";
        const varietyName = variety.selectedOptions[0]?.dataset.recordName || "";
        if (crop.value && !cropName || variety.value && !varietyName) return;
        label.value = generated.value = cropName + (varietyName ? `-${varietyName}` : "");
      }
    }
    function summary() {
      const actionText = action.selectedOptions[0]?.textContent || "";
      let detail = "";
      if (action.value === "new") {
        detail = label.value || (crop.value ? crop.selectedOptions[0]?.textContent || "" : "");
      } else if (action.value === "event") {
        const kind = field("event-kind");
        const count = [...wrapper.querySelectorAll(`[name="${name("action_plantings")}"]`)].filter(box => box.checked).length;
        detail = [kind?.selectedOptions[0]?.textContent || "", count ? `(${count})` : ""].filter(Boolean).join(" ");
      } else if (action.value === "cycle") {
        detail = field("cycle-status")?.selectedOptions[0]?.textContent || "";
      }
      return [actionText, detail].filter(Boolean).join(": ");
    }
    function setMinimized(value, moveFocus = true) {
      minimized = value;
      details.hidden = value;
      bar.hidden = !value;
      if (value) {
        summaryText.textContent = summary();
        if (moveFocus) wrapper.querySelector("[data-action-edit]").focus();
      } else {
        details.open = true;
        if (moveFocus) details.querySelector("summary").focus();
      }
      form.dispatchEvent(new CustomEvent("draft:changed"));
    }
    function update() {
      wrapper.querySelectorAll("[data-cycle-presets]").forEach(group => { group.hidden = false; });
      details.querySelectorAll("[data-capture-action]").forEach(section => {
        section.hidden = section.dataset.captureAction !== action.value;
        section.querySelectorAll("input, select, textarea, button").forEach(input => { input.disabled = section.hidden; });
      });
      existing.hidden = action.value !== "cycle";
      planting.disabled = action.value !== "cycle";
      plantings.hidden = action.value !== "event";
      load.hidden = action.value !== "cycle";
      minimizeButton.hidden = !action.value;
      wrapper.querySelectorAll("[data-action-remove]").forEach(button => { button.hidden = blocks.size < 2; });
      tools.hidden = minimizeButton.hidden && blocks.size < 2;
      if (minimized) summaryText.textContent = summary();
    }
    function cancelCycleLoad() {
      const pending = controller;
      controller = undefined;
      pending?.abort();
      loading = false;
      status.textContent = "";
      status.removeAttribute("aria-busy");
    }
    async function loadCycle() {
      cancelCycleLoad();
      if (action.value !== "cycle" || !planting.value) { updateAll(); return false; }
      controller = new AbortController();
      const current = controller;
      const selected = planting.value;
      loading = true;
      status.textContent = "";
      status.setAttribute("aria-busy", "true");
      updateAll();
      const data = new FormData(form);
      const cookie = document.cookie.split("; ").find(value => value.startsWith("csrftoken="));
      if (cookie) data.set("csrfmiddlewaretoken", decodeURIComponent(cookie.split("=")[1]));
      for (const [key, value] of [...data]) if (value instanceof File) data.delete(key);
      data.set("choose_action", "1");
      if (index) data.set("choose_action_block", String(index));
      let ready = false;
      try {
        const response = await fetch(form.action, {method: "POST", body: data,
          headers: {"HX-Request": "true"}, signal: current.signal});
        if (!response.ok) throw new Error("choices");
        const html = await response.text();
        if (current !== controller || selected !== planting.value) return false;
        const template = document.createElement("template");
        template.innerHTML = html;
        const section = details.querySelector('[data-capture-action="cycle"]');
        if (!template.content.querySelector("[data-cycle-action-fields]")) throw new Error("choices");
        section.replaceChildren(template.content);
        loaded = selected;
        cycleDefaults();
        document.dispatchEvent(new CustomEvent("capture:choices", {detail: {prefix}}));
        ready = true;
      } catch (error) {
        if (current === controller && error.name !== "AbortError") status.textContent = status.dataset.error;
      } finally {
        if (current === controller) {
          loading = false;
          status.removeAttribute("aria-busy");
          updateAll();
        }
      }
      return ready;
    }
    function supplyCycleDate(state) {
      const base = state === "completed" ? "cycle-completed_on" : "cycle-started_on";
      const input = field(base);
      if (state !== "planned" && input && !input.value) {
        input.value = date.value;
        const entry = defaults.get(input);
        if (entry) entry.automatic = true;
      }
    }
    function applyPreset(preset) {
      const state = field("cycle-status");
      state.value = preset === "complete" ? "completed" : preset === "planned" ? "planned" : "ongoing";
      supplyCycleDate(state.value);
      state.dispatchEvent(new Event("change", {bubbles: true}));
    }
    function remove(moveFocus = true) {
      cancelCycleLoad();
      const sibling = wrapper.nextElementSibling || wrapper.previousElementSibling;
      blocks.delete(index);
      added.delete(index);
      byDetails.delete(details);
      wrapper.remove();
      updateAll();
      if (moveFocus) {
        const target = sibling?.querySelector("[data-planting-action] > summary") || addButton;
        target?.focus();
      }
    }
    function revealErrors() {
      if (minimized && wrapper.querySelector("[aria-invalid='true']")) setMinimized(false, false);
    }
    function onRestored(retry) {
      if (retry && action.value === "cycle") loaded = planting.value;
      setMinimized(false, false);
      details.open = Boolean(action.value);
      defaults.clear();
      newDefaults();
      cycleDefaults();
      customLabel = Boolean(label.value && label.value !== generated.value);
      updateVarieties();
    }
    function onDiscarded() {
      cancelCycleLoad();
      loaded = "";
      setMinimized(false, false);
      details.open = false;
    }
    function onSaved() {
      cancelCycleLoad();
      action.value = "";
      loaded = "";
      setMinimized(false, false);
      details.open = false;
      // A new observation must not inherit the previous cycle's member snapshot.
      details.querySelectorAll('[data-capture-action="cycle"] [name^="cycle-evaluation_"], [data-capture-action="cycle"] [name^="cycle-member_version_"]').forEach(input => {
        (input.closest("[data-field-name]") || input).remove();
      });
      const version = field("cycle-expected_updated_at");
      if (version) version.value = version.defaultValue = "";
      customLabel = false;
      defaults.clear();
      newDefaults();
      updateVarieties();
    }

    label.addEventListener("input", () => { customLabel = true; });
    crop.addEventListener("change", () => {
      if (variety.selectedOptions[0]?.dataset.crop !== crop.value) variety.value = "";
      updateVarieties();
    });
    variety.addEventListener("change", () => {
      if (!crop.value && variety.selectedOptions[0]?.dataset.crop) crop.value = variety.selectedOptions[0].dataset.crop;
      updateVarieties();
    });
    load.addEventListener("click", event => { event.preventDefault(); loadCycle(); });
    planting.addEventListener("change", () => { loaded = ""; loadCycle(); });
    action.addEventListener("change", () => {
      if (action.value !== "cycle") cancelCycleLoad();
      updateAll();
      if (action.value === "cycle" && loaded !== planting.value) loadCycle();
    });
    minimizeButton.addEventListener("click", () => setMinimized(true));
    wrapper.querySelector("[data-action-edit]").addEventListener("click", () => setMinimized(false));
    wrapper.querySelectorAll("[data-action-remove]").forEach(button => {
      button.addEventListener("click", () => remove());
    });

    const block = {
      index, wrapper, details, prefix, name, field,
      actionValue: () => action.value,
      plantingValue: () => planting.value,
      loadedValue: () => loaded,
      isLoading: () => loading,
      isMinimized: () => minimized,
      update, applyDefaults, updateVarieties, loadCycle, supplyCycleDate, applyPreset,
      setMinimized, remove, revealErrors, onRestored, onDiscarded, onSaved,
    };
    byDetails.set(details, block);
    newDefaults();
    cycleDefaults();
    updateVarieties();
    return block;
  }

  function updateAll() {
    for (const block of blocks.values()) block.update();
    if (addButton) addButton.hidden = blocks.size >= MAX_BLOCKS;
    save.disabled = [...blocks.values()].some(block =>
      block.isLoading() || (block.actionValue() === "cycle" && block.loadedValue() !== block.plantingValue()));
    document.dispatchEvent(new CustomEvent("capture:action"));
    form.dispatchEvent(new CustomEvent("draft:changed"));
  }
  function updateDefaults() {
    for (const block of blocks.values()) block.applyDefaults();
    form.dispatchEvent(new CustomEvent("draft:changed"));
  }

  function addBlock(index) {
    const wrapper = normalize(blockTemplate.cloneNode(true));
    rewriteNames(wrapper, index);
    wrapper.dataset.actionBlock = String(index);
    blocksRoot.append(wrapper);
    const block = setupBlock(wrapper, index);
    blocks.set(index, block);
    added.add(index);
    if (index >= nextIndex) nextIndex = index + 1;
    block.applyDefaults();
    // Let cycles.js initialize the cloned cycle sections; drafts.js resets only this block's members.
    document.dispatchEvent(new CustomEvent("capture:choices", {detail: {prefix: block.prefix}}));
    return block;
  }

  function carryLegacyPlanting(fields) {
    // A draft saved before one save could record several plantings names the old field only.
    const block = blocks.get(0);
    if (!block || Object.hasOwn(fields, "action_plantings")) return;
    const planting = block.field("action_planting");
    if (!planting.value) return;
    const boxes = [...block.wrapper.querySelectorAll('[name="action_plantings"]')];
    if (boxes.some(box => box.checked)) return;
    const match = boxes.find(box => box.value === planting.value);
    if (match) match.checked = true;
  }

  function revealBlock(link) {
    const id = decodeURIComponent((link.getAttribute("href") || "").slice(1));
    const target = id ? document.getElementById(id) : null;
    const block = target ? blockOf(target) : undefined;
    if (!block) return;
    if (block.isMinimized()) block.setMinimized(false, false);
    for (let parent = target.parentElement; parent && parent !== form; parent = parent.parentElement) {
      if (parent.tagName === "DETAILS") parent.open = true;
    }
  }

  // Captured before any block is set up, so the clone source carries no listener state.
  const blockTemplate = blocksRoot.children[0].cloneNode(true);
  for (const wrapper of [...blocksRoot.children]) {
    const index = Number(wrapper.dataset.actionBlock || 0);
    blocks.set(index, setupBlock(wrapper, index));
  }
  nextIndex = Math.max(0, ...blocks.keys()) + 1;
  if (addButton) {
    addButton.addEventListener("click", () => {
      if (blocks.size >= MAX_BLOCKS) return;
      const block = addBlock(nextIndex);
      block.details.open = true;
      updateAll();
      block.field("planting_action").focus();
    });
  }

  date.addEventListener("change", updateDefaults);
  document.addEventListener("capture:idle", updateAll);
  form.addEventListener("click", event => {
    const preset = event.target.closest("[data-cycle-preset]")?.dataset.cyclePreset;
    if (preset) {
      blockOf(event.target)?.applyPreset(preset);
      return;
    }
    const link = event.target.closest(".error-summary a");
    if (link) revealBlock(link);
  });
  form.addEventListener("change", event => {
    const block = blockOf(event.target);
    if (block && event.target.name === block.name("cycle-status")) block.supplyCycleDate(event.target.value);
  });
  form.addEventListener("draft:prepare", event => {
    const fields = event.detail.fields;
    // Recreate every block the draft names before any value is applied to it.
    const indexes = new Set();
    for (const key of Object.keys(fields)) {
      const match = /^block([1-9]\d*)-/.exec(key);
      if (match) indexes.add(Number(match[1]));
    }
    for (const index of [...indexes].sort((a, b) => a - b)) {
      if (!blocks.has(index)) addBlock(index);
    }
    for (const block of blocks.values()) {
      event.detail.restoreField(block.name("planting_action"));
      event.detail.restoreField(block.name("action_planting"));
      event.detail.restoreField(block.name("action_plantings"));
    }
    carryLegacyPlanting(fields);
    updateAll();
    const loads = [];
    for (const block of blocks.values()) {
      if (block.actionValue() === "cycle") loads.push(block.loadCycle());
    }
    event.detail.ready = Promise.all(loads).then(results => results.every(Boolean));
  });
  form.addEventListener("draft:discarded", () => {
    for (const block of [...blocks.values()]) {
      if (added.has(block.index)) block.remove(false);
      else block.onDiscarded();
    }
    updateAll();
  });
  form.addEventListener("draft:restored", event => {
    overridden.clear();
    overrides.value.split(",").filter(Boolean).forEach(name => overridden.add(name));
    for (const block of blocks.values()) block.onRestored(Boolean(event.detail?.retry));
    updateAll();
  });
  document.addEventListener("diary:saved", () => {
    overridden.clear();
    overrides.value = "";
    for (const block of [...blocks.values()]) {
      if (block.index > 0) block.remove(false);
      else block.onSaved();
    }
    added.clear();
    nextIndex = 1;
    updateDefaults();
    updateAll();
  });
  document.addEventListener("htmx:afterSwap", event => {
    if (event.detail.target?.id !== "capture-errors") return;
    for (const block of blocks.values()) block.revealErrors();
  });

  updateDefaults();
  updateAll();
})();
