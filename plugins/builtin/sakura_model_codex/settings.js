export function mount(context) {
  const { document, window, read, write, action, signal, isCurrent, onCatalogChanged } = context;
  const draft = () => read("connection");
  const initial = draft();
  let verified = initial.enabled ? initial.model : "";
  let verifiedEffort = initial.effort || "";
  let levels = read("efforts") || {};
  const labels = { none: "关闭", minimal: "最小", low: "低", medium: "中", high: "高",
    xhigh: "很高", max: "最高", ultra: "超高" };
  const supported = id => Object.hasOwn(levels, id) ? levels[id] : ["low", "medium", "high", "xhigh", "max"];
  let pending = null;
  function node(tag, className = "", text = "") {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    return el;
  }
  const element = node("div");
  const label = node("label", "check-control");
  const enabled = node("input");
  enabled.type = "checkbox";
  label.append(enabled, "使用 Codex SDK");
  const panel = node("div");
  const row = node("div", "form-row");
  const title = node("label", "", "模型 ID");
  const model = node("input");
  model.type = "text";
  model.autocomplete = "off";
  model.placeholder = "手动输入或获取模型后选择";
  title.htmlFor = model.id = "codex-model-id";
  row.append(title, model);
  const choices = node("select");
  choices.setAttribute("aria-label", "可用的 Codex 模型");
  const choiceRow = node("div", "form-row");
  choiceRow.append(node("span", "setting-title", "可用模型"), choices);
  choiceRow.hidden = true;
  const effortRow = node("div", "form-row");
  const effort = node("select");
  effort.setAttribute("aria-label", "推理强度（Effort）");
  effortRow.append(node("span", "setting-title", "推理强度"), effort);
  effortRow.style.marginTop = "8px";
  context.enhanceSelect(effort);
  const actions = node("div");
  actions.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;margin-top:10px";
  const login = node("button", "secondary-button", "登录 ChatGPT");
  const list = node("button", "secondary-button", "获取模型");
  const test = node("button", "secondary-button", "测试连接");
  const stop = node("button", "secondary-button", "取消");
  for (const button of [login, list, test, stop]) button.type = "button";
  actions.append(login, list, test, stop);
  const status = node("p", "hint");
  status.setAttribute("role", "status");
  panel.append(node("p", "hint", "复用本机 Codex 登录。首次登录会打开浏览器并立即生效。图片会发送给所选模型，工具由 Sakura 执行。测试会消耗少量额度。"),
    choiceRow, row, effortRow, actions, status);
  panel.style.marginTop = "8px";
  row.style.marginTop = choiceRow.style.marginTop = status.style.marginTop = "8px";
  element.append(label, panel);

  function update() {
    const value = draft();
    enabled.checked = value.enabled;
    panel.hidden = !value.enabled;
    if (model.value !== value.model) {
      model.value = value.model;
      choices.value = value.model;
    }
    row.hidden = !!choices.value;
    const id = value.model.trim();
    effortRow.hidden = !id;
    const options = supported(id);
    effort.replaceChildren(new window.Option("跟随 Codex 默认值", ""));
    for (const level of options) effort.append(new window.Option(`${labels[level]}（${level}）`, level));
    if (value.effort && !options.includes(value.effort)) {
      effort.append(new window.Option(`${value.effort}（请重新选择）`, value.effort));
    }
    effort.value = value.effort || "";
    effort.disabled = !!pending || !id;
    context.refreshSelect(effort);
    model.disabled = choices.disabled = list.disabled = login.disabled = !!pending;
    context.refreshSelect(choices);
    test.disabled = !!pending || !model.value.trim();
    stop.hidden = !pending;
  }
  function cancel() {
    if (!pending) return;
    const values = pending;
    pending = null;
    update();
    status.textContent = "已取消";
    return action("cancel", values).catch(context.onError);
  }
  function change() {
    const id = model.value.trim();
    const value = { enabled: enabled.checked, model: model.value,
      effort: id === draft().model.trim() ? effort.value : "" };
    if (id === verified && !(initial.enabled && id === initial.model) && value.effort !== verifiedEffort) verified = "";
    write("connection", value);
    status.textContent = value.model.trim() === verified && verified
      ? "请在对话模型中选择 Codex SDK。" : "请填写模型 ID 并测试连接。";
    update();
    onCatalogChanged();
  }
  enabled.onchange = () => { cancel(); change(); };
  model.oninput = change;
  effort.onchange = () => {
    change();
    if (verified === model.value.trim()) status.textContent = "应用后，新请求将使用所选推理强度。";
  };
  choices.onchange = () => {
    if (choices.value) { model.value = choices.value; change(); }
    else { update(); model.focus(); }
  };
  stop.onclick = cancel;

  async function probe(operation) {
    const values = { connection: { enabled: true, model: model.value.trim(), effort: effort.value },
      probe: { operation, id: window.crypto.randomUUID() } };
    pending = values;
    const current = () => pending === values && !signal.aborted && isCurrent();
    update();
    status.textContent = operation === "login" ? "正在检查登录，请按浏览器提示授权…"
      : operation === "list_models" ? "正在获取模型…" : "正在等待模型回复…";
    try {
      let response = await action("probe", values);
      while (current()) {
        const result = response.values?.result;
        if (result?.id !== values.probe.id) throw new Error("测试已失效，请重试。");
        if (result.state === "running") {
          await new Promise(resolve => window.setTimeout(resolve, 250));
          if (!current()) return;
          response = await action("poll", values);
          continue;
        }
        if (result.state !== "completed") throw new Error(result.message || "测试已取消。");
        if (operation !== "test_connection") {
          levels = result.efforts || {};
          choices.replaceChildren(new window.Option("手动输入", ""));
          for (const id of result.models) choices.append(new window.Option(id, id));
          choices.value = result.models.includes(model.value) ? model.value : "";
          choiceRow.hidden = !result.models.length;
          context.enhanceSelect(choices);
          context.refreshSelect(choices);
          status.textContent = result.models.length ? "请选择模型并测试连接。" : "没有可用模型，请检查账号权限。";
        } else {
          verified = values.connection.model;
          verifiedEffort = values.connection.effort;
          status.textContent = "连接成功。请在上方对话模型中选择 Codex SDK，然后应用。";
          onCatalogChanged();
        }
        break;
      }
    } catch (error) {
      if (current()) {
        if (operation === "test_connection") { verified = ""; onCatalogChanged(); }
        status.textContent = error.message;
      }
    } finally {
      if (current()) { pending = null; update(); }
    }
  }
  login.onclick = () => probe("login");
  list.onclick = () => probe("list_models");
  test.onclick = () => probe("test_connection");
  return {
    element, update, cancel, dispose: cancel,
    validate() {
      const value = draft();
      if (value.enabled && value.effort && !supported(value.model.trim()).includes(value.effort)) {
        throw new Error("当前模型不支持该推理强度，请重新选择。");
      }
      if (draft().enabled && (!verified || verified !== draft().model.trim())) {
        throw new Error("请在模型页填写 Codex 模型 ID 并通过连接测试。");
      }
      const stale = context.getModelSlots().find(({ selection }) =>
        selection?.serviceKey === "sakura.model.codex" && (!draft().enabled || selection.modelId !== verified));
      if (stale) throw new Error(`请先为「${stale.label}」重新选择模型。`);
    },
    contributions() {
      const ready = draft().enabled && verified && draft().model.trim() === verified;
      return { modelCatalog: [{ serviceKey: "sakura.model.codex", label: "Codex SDK",
        profiles: ready ? [{ profileId: "local", label: "Codex SDK",
          models: [{ modelId: verified, label: verified, supportsTools: true, inputModalities: ["text", "image"] }] }] : [] }] };
    },
  };
}
