import {
  drawHueSurface,
  drawSaturationValueSurface,
  hexToRgb,
  hsvToRgb,
  rgbToHex,
  rgbToHsv,
} from "./theme-color-picker.js";
import { applyThemeTokens, normalizeColorText } from "../core/theme-runtime.js";

export function createThemeEditor(container, unavailableReason) {
  const document = container.ownerDocument;
  let themeFields = [];
  let defaults = {};
  let activeThemeField = "";
  let themeEditor = {};

  function themeFieldInput(id) {
    return container.querySelector(`[data-theme-field="${id}"]`);
  }

  function themeFieldLabel(id) {
    return themeFields.find((field) => field.id === id)?.label || id;
  }

  function themeFieldValue(id) {
    const input = themeFieldInput(id);
    return normalizeColorText(input?.value, defaults[id]);
  }

  function renderThemeControls() {
    container.textContent = "";
    activeThemeField = activeThemeField || themeFields[0]?.id || "";

    themeFields.forEach(({ id, label }) => {
      const row = document.createElement("div");
      row.className = "form-row theme-color-row";
      row.dataset.themeRole = id;
      const rowLabel = document.createElement("label");
      rowLabel.htmlFor = `theme-${id}`;
      rowLabel.textContent = label;
      const controls = document.createElement("div");
      controls.className = "theme-color-control";

      const swatchButton = document.createElement("button");
      swatchButton.type = "button";
      swatchButton.className = "theme-color-swatch";
      swatchButton.dataset.themeSwatch = id;
      swatchButton.setAttribute("aria-label", `调整${label}`);
      swatchButton.addEventListener("click", () => openThemeColorPopover(id));

      const textInput = document.createElement("input");
      textInput.id = `theme-${id}`;
      textInput.type = "text";
      textInput.maxLength = 7;
      textInput.placeholder = "#RRGGBB";
      textInput.dataset.themeField = id;
      textInput.addEventListener("input", () => {
        syncThemeRole(id);
        if (id === activeThemeField) {
          syncThemeEditor();
        }
        applyThemeTokens(Object.fromEntries(themeFields.map(({ id }) => [id, themeFieldInput(id).value])));
      });

      controls.append(swatchButton, textInput);
      row.append(rowLabel, controls);
      container.append(row);
    });

    container.append(buildThemeEditor());
    selectThemeField(activeThemeField);
  }

  function buildThemeEditor() {
    const editor = document.createElement("dialog");
    editor.className = "theme-color-popover";
    editor.hidden = true;

    const head = document.createElement("div");
    head.className = "theme-editor-head";
    const swatch = document.createElement("div");
    swatch.className = "theme-editor-swatch";
    const title = document.createElement("div");
    title.className = "theme-editor-title";
    const label = document.createElement("strong");
    const key = document.createElement("span");
    title.append(label, key);
    head.append(swatch, title);

    const hexRow = document.createElement("label");
    hexRow.className = "theme-editor-field";
    hexRow.textContent = "HEX";
    const hex = document.createElement("input");
    hex.type = "text";
    hex.maxLength = 7;
    hex.placeholder = "#RRGGBB";
    hex.addEventListener("input", () => {
      const color = normalizeColorText(hex.value, "");
      hex.classList.toggle("is-invalid", !color);
      if (color) {
        updateActiveThemeColor(color);
      }
    });
    hexRow.append(hex);

    const rgb = document.createElement("div");
    rgb.className = "theme-rgb-row";
    const rgbInputs = ["R", "G", "B"].map((name) => {
      const field = document.createElement("label");
      field.textContent = name;
      const input = document.createElement("input");
      input.type = "number";
      input.min = "0";
      input.max = "255";
      input.step = "1";
      input.addEventListener("input", updateThemeFromRgbInputs);
      field.append(input);
      rgb.append(field);
      return input;
    });

    const svPad = document.createElement("div");
    svPad.className = "theme-sv-pad";
    const svCanvas = document.createElement("canvas");
    svCanvas.className = "theme-picker-canvas";
    svCanvas.setAttribute("aria-hidden", "true");
    const svPointer = document.createElement("span");
    svPointer.className = "theme-picker-pointer";
    svPad.append(svCanvas, svPointer);
    svPad.addEventListener("pointerdown", updateThemeFromSvPointer);
    svPad.addEventListener("pointermove", (event) => {
      if (event.buttons & 1) {
        updateThemeFromSvPointer(event);
      }
    });

    const hue = document.createElement("div");
    hue.className = "theme-hue-strip";
    const hueCanvas = document.createElement("canvas");
    hueCanvas.className = "theme-picker-canvas";
    hueCanvas.setAttribute("aria-hidden", "true");
    const huePointer = document.createElement("span");
    huePointer.className = "theme-hue-pointer";
    hue.append(hueCanvas, huePointer);
    hue.addEventListener("pointerdown", updateThemeFromHuePointer);
    hue.addEventListener("pointermove", (event) => {
      if (event.buttons & 1) {
        updateThemeFromHuePointer(event);
      }
    });

    const actions = document.createElement("div");
    actions.className = "theme-editor-actions";
    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = "secondary-button theme-editor-pick";
    pick.disabled = true;
    pick.dataset.tooltip = unavailableReason;
    pick.textContent = "取色";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "secondary-button";
    cancel.textContent = "取消";
    cancel.addEventListener("click", cancelThemeColorPopover);
    const done = document.createElement("button");
    done.type = "button";
    done.className = "primary-button";
    done.textContent = "完成";
    done.addEventListener("click", completeThemeColorPopover);
    actions.append(pick, cancel, done);

    editor.addEventListener("cancel", (event) => {
      event.preventDefault();
      cancelThemeColorPopover();
    });

    editor.append(head, svPad, hue, hexRow, rgb, actions);
    themeEditor = {
      root: editor,
      swatch,
      label,
      key,
      hex,
      rgbInputs,
      svPad,
      svCanvas,
      svPointer,
      hue,
      hueCanvas,
      huePointer,
      initialValue: "",
      editing: false,
    };
    return editor;
  }

  function syncThemeRole(id) {
    const input = themeFieldInput(id);
    const color = normalizeColorText(input?.value, "");
    const fallback = themeFieldValue(id);
    const row = container.querySelector(`[data-theme-role="${id}"]`);
    const swatch = container.querySelector(`[data-theme-swatch="${id}"]`);
    if (row) {
      row.classList.toggle("is-active", id === activeThemeField);
      row.classList.toggle("is-invalid", Boolean(input?.value) && !color);
    }
    if (swatch) {
      swatch.style.backgroundColor = color || fallback;
    }
  }

  function selectThemeField(id) {
    if (!themeFields.some((field) => field.id === id)) {
      activeThemeField = themeFields[0]?.id || "";
    } else {
      activeThemeField = id;
    }
    themeFields.forEach(({ id: fieldId }) => syncThemeRole(fieldId));
    syncThemeEditor();
  }

  function syncThemeEditor() {
    if (!themeEditor.root || !activeThemeField) {
      return;
    }
    const color = themeFieldValue(activeThemeField);
    const rgb = hexToRgb(color);
    const hsv = rgbToHsv(rgb);
    themeEditor.root.style.setProperty("--theme-editor-color", color);
    themeEditor.root.style.setProperty("--theme-editor-hue", `${hsv.h}deg`);
    themeEditor.swatch.style.background = color;
    themeEditor.label.textContent = themeFieldLabel(activeThemeField);
    themeEditor.key.textContent = activeThemeField;
    themeEditor.hex.value = color;
    themeEditor.hex.classList.remove("is-invalid");
    [rgb.r, rgb.g, rgb.b].forEach((value, index) => {
      themeEditor.rgbInputs[index].value = String(value);
    });
    themeEditor.svPointer.style.left = `${hsv.s * 100}%`;
    themeEditor.svPointer.style.top = `${(1 - hsv.v) * 100}%`;
    themeEditor.huePointer.style.left = `${(hsv.h / 360) * 100}%`;
    drawThemeColorSurfaces(hsv.h);
  }

  function openThemeColorPopover(id) {
    selectThemeField(id);
    const popover = themeEditor.root;
    if (!popover) {
      return;
    }
    themeEditor.initialValue = themeFieldInput(activeThemeField)?.value || "";
    themeEditor.editing = true;
    popover.hidden = false;
    if (!popover.open) {
      popover.showModal();
    }
    drawThemeColorSurfaces(rgbToHsv(hexToRgb(themeFieldValue(activeThemeField))).h);
    themeEditor.hex.focus();
  }

  function hideThemeColorPopover() {
    if (themeEditor.root) {
      if (themeEditor.root.open) {
        themeEditor.root.close();
      }
      themeEditor.root.hidden = true;
    }
  }

  function completeThemeColorPopover() {
    hideThemeColorPopover();
    themeEditor.initialValue = "";
    themeEditor.editing = false;
  }

  function cancelThemeColorPopover() {
    const originalValue = themeEditor.initialValue;
    const input = themeFieldInput(activeThemeField);
    hideThemeColorPopover();
    if (themeEditor.editing && input) {
      input.value = originalValue;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    themeEditor.initialValue = "";
    themeEditor.editing = false;
  }

  function drawThemeColorSurfaces(hue) {
    if (!themeEditor.svCanvas || !themeEditor.hueCanvas) return;
    drawSaturationValueSurface(themeEditor.svCanvas, hue);
    drawHueSurface(themeEditor.hueCanvas);
  }

  function updateActiveThemeColor(color) {
    const normalized = normalizeColorText(color, "");
    const input = themeFieldInput(activeThemeField);
    if (!normalized || !input) {
      return;
    }
    input.value = normalized;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function updateThemeFromRgbInputs() {
    if (!themeEditor.rgbInputs?.length) {
      return;
    }
    if (themeEditor.rgbInputs.some((input) => input.value === "")) {
      return;
    }
    const [r, g, b] = themeEditor.rgbInputs.map((input) => (
      Math.min(255, Math.max(0, Number.parseInt(input.value, 10) || 0))
    ));
    updateActiveThemeColor(rgbToHex({ r, g, b }));
  }

  function updateThemeFromSvPointer(event) {
    const rect = themeEditor.svPad.getBoundingClientRect();
    const x = Math.min(rect.width, Math.max(0, event.clientX - rect.left));
    const y = Math.min(rect.height, Math.max(0, event.clientY - rect.top));
    const hsv = rgbToHsv(hexToRgb(themeFieldValue(activeThemeField)));
    updateActiveThemeColor(rgbToHex(hsvToRgb({
      h: hsv.h,
      s: rect.width ? x / rect.width : 0,
      v: rect.height ? 1 - (y / rect.height) : 0,
    })));
  }

  function updateThemeFromHuePointer(event) {
    const rect = themeEditor.hue.getBoundingClientRect();
    const x = Math.min(rect.width, Math.max(0, event.clientX - rect.left));
    const hsv = rgbToHsv(hexToRgb(themeFieldValue(activeThemeField)));
    updateActiveThemeColor(rgbToHex(hsvToRgb({
      h: rect.width ? (x / rect.width) * 360 : 0,
      s: hsv.s,
      v: hsv.v,
    })));
  }

  function render(fields, defaultColors) {
    themeFields = fields;
    defaults = defaultColors;
    renderThemeControls();
  }

  function fill(theme) {
    for (const { id } of themeFields) {
      themeFieldInput(id).value = normalizeColorText(theme[id], defaults[id]);
      syncThemeRole(id);
    }
    applyThemeTokens(theme);
    syncThemeEditor();
  }

  function clear() {
    container.replaceChildren();
    themeEditor = {};
    themeFields = [];
    defaults = {};
    activeThemeField = "";
  }

  return { render, fill, clear };
}
