// Pinned public examples, not tuning recommendations or executable recipes.
function appendOnlinePresetSamples(parent) {
  if (!api.list_online_preset_samples_locally || !api.preview_online_preset_sample_locally) return;
  const panel = el("panel");
  const disclosure = element("details");
  const content = element("div");
  const listStatus = element("p");
  listStatus.setAttribute("role", "status");
  disclosure.append(element("summary", "网上配置样本（只读）"), listStatus, content);
  parent.append(disclosure);
  let loaded = false, loading = false, generation = 0;
  let clearPreview = () => {};
  const hidden = () => document.hidden || window.desktopVisible === false;
  const active = () => disclosure.isConnected && disclosure.open && panel.open && !hidden();

  function reset() {
    generation++;
    loading = false;
    if (!loaded) listStatus.textContent = "";
    clearPreview();
  }
  const resetIfHidden = () => { if (hidden()) reset(); };
  document.addEventListener("visibilitychange", resetIfHidden);
  window.addEventListener("ppm-desktop-visibility", resetIfHidden);
  const lifecycle = new MutationObserver(records => {
    if (!disclosure.isConnected || !panel.open) {
      reset();
      lifecycle.disconnect();
      document.removeEventListener("visibilitychange", resetIfHidden);
      window.removeEventListener("ppm-desktop-visibility", resetIfHidden);
    } else if (records.some(record => record.type === "attributes" && record.attributeName === "open"
        && record.oldValue !== null && (record.target === panel || record.target === disclosure))) reset();
  });
  lifecycle.observe(panel, {attributes:true, attributeFilter:["open"], attributeOldValue:true,
    childList:true, subtree:true});

  function card(sample) {
    const section = element("section");
    const heading = element("h3", sample.title);
    section.append(heading, element("p", sample.attribution, "muted"),
      ...sample.values.map(value => element("p", value)), element("p", sample.limitation, "muted"));
    for (const [i, uri] of sample.sources.entries()) {
      const input = element("input");
      input.readOnly = true;
      input.value = uri;
      input.setAttribute("aria-label", sample.title + " 来源 " + (i + 1));
      const copy = element("button", "复制来源地址 " + (i + 1));
      copy.type = "button";
      const copied = element("p");
      copied.setAttribute("role", "status");
      copy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(uri);
          if (active()) copied.textContent = "已复制来源地址。";
        } catch {
          if (!active()) return;
          input.focus();
          input.select();
          copied.textContent = "已选中地址，可按 Ctrl+C 复制。";
        }
      };
      section.append(input, copy, copied);
    }

    if (sample.preview) {
      const side = selector(section, "预览供电侧", [["", "请选择"], ["ac", "接通电源"], ["dc", "使用电池"]], "");
      const show = element("button", "预览本机差异（不应用）");
      show.type = "button";
      const result = element("div");
      result.setAttribute("role", "status");
      const unavailable = {
        balanced_missing:"本机没有该样本所用的平衡计划，未改用其他方案。",
        inventory_changed:"本机电源计划列表已变化，请重新预览。",
        parameters_unverified:"两项计时器的原始单位、范围或当前值无法完整核对，未生成预览。",
      };
      let serial = 0;
      clearPreview = () => {
        serial++;
        result.replaceChildren();
        show.disabled = !side.value;
      };
      side.onchange = clearPreview;
      clearPreview();
      section.append(show, result);
      show.onclick = async () => {
        if (!active() || !side.value) return;
        const request = ++serial;
        const selected = side.value;
        show.disabled = true;
        result.textContent = "正在只读核对本机平衡计划…";
        let preview;
        try { preview = await api.preview_online_preset_sample_locally(sample.id, selected); }
        catch { /* Display only the fixed unavailable message. */ }
        if (!active() || request !== serial || side.value !== selected) return;
        show.disabled = false;
        if (preview?.status !== "preview_only" || preview.supply !== selected || preview.rows?.length !== 2) {
          result.textContent = unavailable[preview?.status] || "本机核对未完成，未生成预览。";
          return;
        }
        const format = value => value === 0 ? "0 秒（不使用此空闲计时）" : value + " 秒";
        result.replaceChildren(
          element("p", "本机平衡计划 · " + side.selectedOptions[0].textContent + " · 未保存、未应用"),
          ...preview.rows.map(row => element("p", row.name + "：" + format(row.before) + " → " + format(row.after))),
          ...(selected === "dc" ? [element("p", "样本睡眠计时短于熄屏计时，实际行为仍受系统策略影响。", "muted")] : []),
        );
      };
    }
    return section;
  }

  disclosure.ontoggle = async () => {
    if (!active() || loading || loaded) return;
    const request = ++generation;
    loading = true;
    listStatus.textContent = "正在读取内置样本…";
    let samples;
    try { samples = await api.list_online_preset_samples_locally(); }
    catch { /* No fetch or fallback to unverified source data. */ }
    if (generation !== request || !active()) return;
    loading = false;
    if (!Array.isArray(samples) || !samples.length) {
      listStatus.textContent = "样本暂不可用，关闭后可重新打开。";
      return;
    }
    loaded = true;
    listStatus.textContent = "以下为固定来源的配置摘录，不代表推荐值或本机实测。没有联网读取或执行来源文件。";
    content.replaceChildren(...samples.map(card));
  };
}
