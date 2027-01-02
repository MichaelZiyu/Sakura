export function syncSlider(input) {
  const output = input.parentElement?.querySelector(".slider-value");
  if (output) output.textContent = input.value;
  const min = Number(input.min || 0);
  const max = Number(input.max || 100);
  const progress = max > min ? ((Number(input.value) - min) / (max - min)) * 100 : 0;
  input.style.setProperty("--slider-progress", `${Math.max(0, Math.min(100, progress))}%`);
}

function clampInt(value, bounds) {
  const number = Number.parseInt(value, 10);
  if (!Number.isFinite(number)) {
    return bounds[0];
  }
  return Math.min(bounds[1], Math.max(bounds[0], number));
}

export function installSliderEditors(document) {
  // 点击 .slider-value 可进入编辑模式，回车/失焦后切回显示并同步滑块。
  document.querySelectorAll(".slider-control").forEach((control) => {
    const output = control.querySelector(".slider-value");
    const slider = control.querySelector("input[type='range']");
    if (!output || !slider || output.dataset.upgraded) return;
    output.dataset.upgraded = "true";
    slider.addEventListener("input", () => syncSlider(slider));
    slider.addEventListener("change", () => syncSlider(slider));

    output.addEventListener("click", () => {
      if (slider.disabled) return;
      const min = Number(slider.min || 0);
      const max = Number(slider.max || 100);
      const editor = document.createElement("input");
      editor.type = "number";
      editor.className = "slider-value-editor";
      editor.min = String(min);
      editor.max = String(max);
      editor.step = slider.step || "1";
      editor.value = slider.value;
      editor.style.width = `${Math.max(40, output.offsetWidth)}px`;
      output.replaceWith(editor);
      editor.focus();
      editor.select();

      function finish(commitValue) {
        // 移除聚焦输入框会同步触发 blur；先结束监听，避免重入提交或把取消变成提交。
        editor.removeEventListener("blur", commit);
        editor.removeEventListener("keydown", handleKeyDown);
        if (commitValue) {
          const clamped = clampInt(editor.value, [Number(editor.min), Number(editor.max)]);
          const changed = String(clamped) !== slider.value;
          slider.value = String(clamped);
          if (changed) {
            slider.dispatchEvent(new Event("input", { bubbles: true }));
          }
        }
        output.textContent = slider.value;
        editor.replaceWith(output);
      }

      function commit() { finish(true); }

      function handleKeyDown(event) {
        if (event.key === "Enter" || event.key === "Escape") {
          event.preventDefault();
          finish(event.key === "Enter");
        }
      }

      editor.addEventListener("blur", commit);
      editor.addEventListener("keydown", handleKeyDown);
    });
  });
}
