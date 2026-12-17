/* ScriptMate web workflow: settings -> script -> review, plus history and score calibration. */
(function () {
  "use strict";

  const view = document.getElementById("view");
  const banner = document.getElementById("banner");
  const params = new URLSearchParams(location.search);
  if (params.get("token")) sessionStorage.setItem("scriptmate-token", params.get("token"));
  const token = sessionStorage.getItem("scriptmate-token") || "";

  let appState = null;
  let pollTimer = null;
  let lastJobId = sessionStorage.getItem("scriptmate-last-job") || "";

  const LEVEL_LABELS = ["不能用", "勉强沾边", "可作备选", "可以用", "理想"];
  const SCOPE_LABELS = {
    image: ["图片已核验", "good"],
    video_frames: ["视频多帧已核验", "good"],
    video_thumbnail: ["仅看了视频封面", "warn"],
    metadata: ["仅依据标题/标签", "warn"],
  };
  const METHOD_LABELS = {
    rubric_vision_judge: "量表评分 · 看图评审",
    rubric_llm_judge: "量表评分 · 元数据评审",
    ssr_vision_judge: "SSR · 看图评审",
    ssr_llm_judge: "SSR · 元数据评审",
    vision_judge: "直接打分 · 看图",
    llm_judge: "直接打分 · 元数据",
    vision_judge_direct: "直接打分（SSR 不可用）",
    llm_judge_direct: "直接打分（SSR 不可用）",
    typesafe_jev_metadata: "TypeSafe · 元数据",
    heuristic: "启发式（降级）",
    local_index: "本地素材索引",
  };
  const MODE_LABELS = { rubric: "量表评分", ssr: "语义相似度评分（SSR）", direct: "直接打分", typesafe: "TypeSafe 分布评分", "": "未就绪" };
  const ASPECTS = [
    ["9:16", "竖屏", 12, 20], ["16:9", "横屏", 22, 12], ["1:1", "方形", 16, 16], ["3:4", "竖版 3:4", 14, 18], ["4:3", "横版 4:3", 18, 14],
  ];
  const MEDIA_TYPES = [
    ["auto", "自动", "按每段内容选视频或图片"],
    ["video", "只要视频", "Openverse、Commons 只有图片，会被跳过"],
    ["image", "只要图片", "Coverr 只有视频，会被跳过"],
  ];

  // ---------- helpers ----------
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function pct(value) { return value == null ? "—" : Math.round(value * 100) + "%"; }
  function fmt(value, digits) { return value == null ? "—" : Number(value).toFixed(digits == null ? 2 : digits); }
  function withToken(url) {
    if (!token) return url;
    return url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(token);
  }
  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    if (token) opts.headers["X-ScriptMate-Token"] = token;
    if (opts.json !== undefined) {
      opts.body = JSON.stringify(opts.json);
      opts.headers["Content-Type"] = "application/json";
      delete opts.json;
    }
    const response = await fetch(path, opts);
    let data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (!response.ok) {
      const detail = data && data.detail;
      throw new Error(typeof detail === "string" ? detail : (Array.isArray(detail) ? detail.map((d) => d.msg).join("；") : "请求失败（" + response.status + "）"));
    }
    return data;
  }
  function toast(message, duration) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.hidden = true; }, duration || 2600);
  }
  function mediaUrl(jobId, value) {
    if (!value) return "";
    if (/^https?:\/\//i.test(value)) return value;
    return withToken("/api/jobs/" + encodeURIComponent(jobId) + "/media?path=" + encodeURIComponent(value));
  }
  function isVideoUrl(value) { return /\.(mp4|mov|webm|m4v)(\?|$)/i.test(value || ""); }
  function setNav(name) {
    document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === name));
  }
  function showBanner(html) {
    banner.innerHTML = html || "";
    banner.hidden = !html;
  }
  function stopPolling() { if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; } }

  async function refreshState() {
    appState = await api("/api/state");
    const r = appState.readiness;
    if (r.config_error) {
      showBanner("配置文件无法读取（" + esc(r.config_error) + "）。保存一次设置会重写它，原文件会备份为 .bak。");
    } else if (!r.ready) {
      showBanner("还差几步才能开始：" + esc(missingItems(r).join("、")) + "。<a href=\"#/settings\">去设置</a>");
    } else {
      showBanner("");
    }
    return appState;
  }
  function missingItems(r) {
    const items = [];
    if (!r.planner_ready) items.push("文案分析模型的 API Key");
    if (!r.judge_ready) items.push("评分模型的 API Key");
    if (!r.usable_sources || !r.usable_sources.length) items.push("至少一个可用素材源");
    if (r.scoring_error) items.push(r.scoring_error);
    return items;
  }

  function licenseText(c) {
    const text = [c.license_type, c.license_version].filter((v) => v && v !== "unknown").join(" ");
    if (text) return text;
    return c.source === "local" ? "本地素材库（按你自己的授权使用）" : "请到来源页核对";
  }

  function fmtTime(value) {
    if (!value) return "";
    const d = new Date(value);
    if (isNaN(d)) return String(value);
    const pad = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  // ---------- router ----------
  async function route() {
    stopPolling();
    hideTooltip();
    const hash = location.hash || "";
    window.scrollTo(0, 0);
    try {
      if (!appState) await refreshState();
      if (hash.startsWith("#/settings")) return renderSettings();
      if (hash.startsWith("#/history")) return renderHistory();
      if (hash.startsWith("#/calibration")) return renderCalibration();
      if (hash.startsWith("#/job/")) return renderJob(decodeURIComponent(hash.slice(6)));
      if (hash.startsWith("#/review")) {
        if (lastJobId) { location.hash = "#/job/" + encodeURIComponent(lastJobId); return; }
        return renderHistory();
      }
      if (!hash && !appState.readiness.ready) { location.hash = "#/settings"; return; }
      return renderNew();
    } catch (error) {
      view.innerHTML = '<div class="card"><h2>出错了</h2><p>' + esc(error.message) + "</p></div>";
    }
  }
  window.addEventListener("hashchange", route);

  // ---------- settings ----------
  function presetOptions(presets, selected) {
    return Object.entries(presets).map(([name, p]) => '<option value="' + esc(name) + '"' + (name === selected ? " selected" : "") + ">" + esc(p.label) + "</option>").join("");
  }
  function keyField(name, key, url, placeholder) {
    const hint = key && key.configured ? "已保存（" + esc(key.hint) + "），留空表示不修改" : "尚未填写";
    const link = url ? ' · <a href="' + esc(url) + '" target="_blank" rel="noreferrer">去申请</a>' : "";
    return '<label class="field"><span>API Key <span class="hint">' + hint + link + "</span></span>" +
      '<input type="password" autocomplete="off" name="' + esc(name) + '" placeholder="' + esc(placeholder || "粘贴新的 Key") + '"></label>';
  }
  function modelBlock(prefix, values, presets) {
    const preset = presets[values.preset] || presets.custom;
    return '<label class="field"><span>服务商</span><select name="' + prefix + '_preset" data-preset-for="' + prefix + '">' + presetOptions(presets, values.preset) + "</select></label>" +
      keyField(prefix + "_key", values.key, preset.key_url) +
      '<details' + (values.preset === "custom" ? " open" : "") + '><summary>模型名与接口地址（一般不用改）</summary>' +
      '<div class="grid-2"><label class="field"><span>模型名</span><input type="text" name="' + prefix + '_model" value="' + esc(values.model) + '"></label>' +
      '<label class="field"><span>接口地址</span><input type="text" name="' + prefix + '_base_url" value="' + esc(values.base_url) + '"></label></div></details>';
  }
  function testButton(target) {
    return '<button type="button" class="btn small" data-test="' + target + '">测试连接</button><span class="test-result" data-result="' + target + '"></span>';
  }

  function renderSettings() {
    setNav("settings");
    const s = appState.settings;
    const p = appState.presets;
    const r = appState.readiness;
    const sources = Object.entries(p.sources).map(([name, info]) => {
      const checked = s.sources.enabled.includes(name) ? " checked" : "";
      return '<label class="check"><input type="checkbox" name="source" value="' + esc(name) + '"' + checked + "><span>" + esc(info.label) + "</span></label>";
    }).join("");
    const independent = s.scoring.independent === null ? "auto" : (s.scoring.independent ? "on" : "off");
    view.innerHTML =
      '<div class="page-head"><div><h1>设置</h1><div class="muted">密钥只保存在这台电脑的配置文件里：' + esc(appState.config_path) + "</div></div></div>" +
      '<form id="settings-form">' +
      '<section class="card"><div class="card-head"><h2>文案分析模型</h2><div>' + testButton("planner") + "</div></div>" +
      '<p class="muted small">把文案拆成段落，并为每段规划画面和搜索词。</p>' + modelBlock("planner", s.planner, p.models) + "</section>" +
      '<section class="card"><div class="card-head"><h2>素材评分模型</h2><div>' + testButton("judge") + "</div></div>" +
      '<label class="check"><input type="checkbox" name="judge_same"' + (s.judge.same_as_planner ? " checked" : "") + "><span>和文案分析用同一个模型与 Key</span></label>" +
      '<div id="judge-own"' + (s.judge.same_as_planner ? " hidden" : "") + ">" + modelBlock("judge", s.judge, p.models) + "</div>" +
      '<label class="check"><input type="checkbox" name="vision"' + (s.judge.vision ? " checked" : "") + "><span><strong>让评分模型看图片</strong>（更准，但消耗更多额度；需要支持图片的模型，例如 DeepSeek 视觉或通义千问 VL）</span></label>" +
      '<div id="vision-warning" class="chip warn" hidden>当前评分模型不能看图片：请把评分模型换成带“可看图片”的服务商，或关闭这一项。</div>' +
      "</section>" +
      '<section class="card"><div class="card-head"><h2>评分方式</h2><span class="chip accent">当前：' + esc(MODE_LABELS[r.scoring_mode || ""] || r.scoring_mode) + "</span></div>" +
      '<div class="radio-cards">' +
      radioCard("scoring_mode", "auto", s.scoring.mode, "自动（推荐）", "评分模型先写结论，再给出 1–5 档的概率，不用额外配置") +
      "</div>" +
      '<label class="check"><input type="checkbox" name="video_frames"' + (s.scoring.video_frames ? " checked" : "") + "><span><strong>视频抽帧核验</strong>：从视频预览里均匀抽 4 帧拼图给评分模型看，而不是只看封面（需要开启“看图片”" + (r.ffmpeg ? "" : "，并安装 ffmpeg——当前未检测到") + "）</span></label>" +
      '<details id="scoring-advanced"' + (s.scoring.mode !== "auto" || s.embedding.enabled ? " open" : "") + "><summary>高级：其他评分方式与向量模型（一般不用改）</summary>" +
      '<div class="radio-cards">' +
      radioCard("scoring_mode", "rubric", s.scoring.mode, "量表评分", "和“自动”相同，但配了向量模型也不改用 SSR") +
      radioCard("scoring_mode", "ssr", s.scoring.mode, "语义相似度评分 SSR", "需要向量模型：评审结论换算成分布，更稳定") +
      radioCard("scoring_mode", "direct", s.scoring.mode, "直接打分", "评审直接给 0–1 分，没有概率分布") +
      "</div>" +
      '<p class="muted small">SSR 参考高露洁与 PyMC Labs 的论文（arXiv:2510.08338）：先写结论，再用向量相似度映射成分布，比模型自己报概率校准得更好，但要多配一个向量模型（例如阿里云百炼）。选“自动”时，配好下面的向量模型就会自动改用 SSR。</p>' +
      '<label class="field"><span>每个候选单独评审</span><select name="independent">' +
      '<option value="auto"' + (independent === "auto" ? " selected" : "") + ">自动（SSR 单独评，其余 4 个一批）</option>" +
      '<option value="on"' + (independent === "on" ? " selected" : "") + ">总是单独评（更客观，请求更多）</option>" +
      '<option value="off"' + (independent === "off" ? " selected" : "") + ">4 个一批（更省请求）</option></select></label>" +
      '<div class="subcard"><div class="card-head"><h3>向量模型（仅 SSR 需要）</h3><div>' + testButton("embedding") + "</div></div>" +
      '<label class="check"><input type="checkbox" name="embedding_enabled"' + (s.embedding.enabled ? " checked" : "") + "><span>启用向量模型（勾选后才能填写下面的服务商和 Key）</span></label>" +
      '<fieldset id="embedding-fields" class="plain"' + (s.embedding.enabled ? "" : " disabled") + ">" + modelBlock("embedding", s.embedding, p.embeddings) + "</fieldset></div>" +
      "</details></section>" +
      '<section class="card"><div class="card-head"><h2>素材源</h2><div>' + testButton("pexels") + testButton("pixabay") + "</div></div>" +
      '<div class="grid-2"><div>' + sources + "</div><div>" +
      keyField("pexels_key", s.sources.keys.pexels, p.sources.pexels.key_url, "Pexels Key") +
      keyField("pixabay_key", s.sources.keys.pixabay, p.sources.pixabay.key_url, "Pixabay Key") +
      "</div></div></section>" +
      '<section class="card"><h2>本地素材库（可选）</h2>' +
      '<label class="field"><span>素材文件夹路径 <span class="hint">填了会优先匹配你自己的素材</span></span><input type="text" name="library_root" value="' + esc(s.library.root) + '" placeholder="例如 /Users/me/素材库 或 D:\\素材"></label></section>' +
      '<div class="actions"><button type="submit" class="btn primary big">保存设置</button><span class="muted small" id="save-status"></span></div>' +
      "</form>";

    const form = document.getElementById("settings-form");
    form.judge_same.addEventListener("change", () => { document.getElementById("judge-own").hidden = form.judge_same.checked; });
    form.embedding_enabled.addEventListener("change", () => { document.getElementById("embedding-fields").disabled = !form.embedding_enabled.checked; });
    form.querySelectorAll("[data-preset-for]").forEach((select) => {
      select.addEventListener("change", () => {
        const prefix = select.dataset.presetFor;
        const presets = prefix === "embedding" ? p.embeddings : p.models;
        const preset = presets[select.value];
        if (preset && select.value !== "custom") {
          form[prefix + "_model"].value = preset.model;
          form[prefix + "_base_url"].value = preset.base_url;
        } else {
          // A custom service needs its model name and address filled in.
          const details = form[prefix + "_model"].closest("details");
          if (details) details.open = true;
        }
        if (prefix !== "embedding" && preset && preset.supports_vision && (prefix === "judge" || form.judge_same.checked)) form.vision.checked = true;
        updateVisionWarning();
      });
    });
    function updateVisionWarning() {
      const prefix = form.judge_same.checked ? "planner" : "judge";
      const preset = p.models[form[prefix + "_preset"].value];
      const warn = document.getElementById("vision-warning");
      warn.hidden = !(form.vision.checked && preset && form[prefix + "_preset"].value !== "custom" && !preset.supports_vision);
    }
    form.vision.addEventListener("change", updateVisionWarning);
    form.judge_same.addEventListener("change", updateVisionWarning);
    updateVisionWarning();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      await saveSettings(form, true);
    });
    form.querySelectorAll("[data-test]").forEach((button) => {
      button.addEventListener("click", async () => {
        const target = button.dataset.test;
        const out = form.querySelector('[data-result="' + target + '"]');
        if (target === "embedding" && !form.embedding_enabled.checked) {
          out.className = "test-result fail";
          out.textContent = "请先勾选“启用向量模型”并填写 Key。";
          return;
        }
        out.className = "test-result";
        out.textContent = "保存并测试中…";
        try {
          await saveSettings(form, false);
          const result = await api("/api/test/" + target, { method: "POST" });
          out.className = "test-result " + (result.ok ? "ok" : "fail");
          out.textContent = result.message;
        } catch (error) {
          out.className = "test-result fail";
          out.textContent = error.message;
        }
      });
    });
  }
  function radioCard(name, value, current, title, desc) {
    return '<label><input type="radio" name="' + name + '" value="' + value + '"' + (current === value ? " checked" : "") + "><strong>" + esc(title) + '</strong><span class="muted small">' + esc(desc) + "</span></label>";
  }
  function modelForm(form, prefix) {
    return {
      preset: form[prefix + "_preset"].value,
      model: form[prefix + "_model"].value.trim(),
      base_url: form[prefix + "_base_url"].value.trim(),
      api_key: form[prefix + "_key"].value.trim(),
    };
  }
  async function saveSettings(form, rerender) {
    const independent = form.independent.value;
    const payload = {
      planner: modelForm(form, "planner"),
      judge: Object.assign(modelForm(form, "judge"), { same_as_planner: form.judge_same.checked, vision: form.vision.checked }),
      embedding: Object.assign(modelForm(form, "embedding"), { enabled: form.embedding_enabled.checked }),
      scoring: {
        mode: form.querySelector('input[name="scoring_mode"]:checked').value,
        independent: independent === "auto" ? null : independent === "on",
        video_frames: form.video_frames.checked,
      },
      sources: {
        enabled: Array.from(form.querySelectorAll('input[name="source"]:checked')).map((el) => el.value),
        keys: { pexels: { api_key: form.pexels_key.value.trim() }, pixabay: { api_key: form.pixabay_key.value.trim() } },
      },
      library: { root: form.library_root.value.trim() },
    };
    const status = document.getElementById("save-status");
    try {
      appState = await api("/api/settings", { method: "PUT", json: payload });
      await refreshState();
      ["planner_key", "judge_key", "embedding_key", "pexels_key", "pixabay_key"].forEach((name) => { if (form[name]) form[name].value = ""; });
      if (rerender) {
        toast(appState.readiness.ready ? "已保存，可以开始匹配了" : "已保存");
        renderSettings();
      } else if (status) {
        status.textContent = "已保存";
      }
    } catch (error) {
      if (status) status.textContent = error.message;
      toast(error.message);
      throw error;
    }
  }

  // ---------- new job ----------
  function renderNew() {
    setNav("new");
    const r = appState.readiness;
    const s = appState.settings;
    const draft = sessionStorage.getItem("scriptmate-draft") || "";
    const scoring = MODE_LABELS[r.scoring_mode || ""] + (r.scoring_mode === "ssr" ? "（" + esc(s.embedding.model) + "）" : "") +
      (r.vision ? " · 看图评审" + (s.scoring.video_frames && r.ffmpeg ? " + 视频抽帧" : "") : " · 仅元数据评审");
    view.innerHTML =
      '<div class="page-head"><div><h1>粘贴文案</h1><div class="muted">每段会返回至少 3 条真实素材候选，默认不降级、不下载，只给链接。</div></div>' +
      (appState.running_job ? '<a class="btn" href="#/job/' + esc(appState.running_job) + '">查看进行中的任务</a>' : "") + "</div>" +
      '<form id="new-form" class="card">' +
      '<label class="field"><span>文案 <span class="hint" id="count"></span></span><textarea name="text" maxlength="20000" placeholder="把口播或解说文案粘贴到这里，例如：\n中国新能源汽车出口连续三年增长，越来越多的车从上海港装船，开往欧洲和东南亚……">' + esc(draft) + "</textarea></label>" +
      '<div class="field"><span>画面比例</span><div class="radio-cards">' +
      ASPECTS.map(([value, label, w, h], i) => '<label><input type="radio" name="aspect" value="' + value + '"' + (i === 0 ? " checked" : "") + '><span class="shape" style="width:' + w + "px;height:" + h + 'px"></span><strong>' + esc(value) + '</strong><span class="muted small">' + esc(label) + "</span></label>").join("") +
      "</div></div>" +
      '<div class="field"><span>素材类型</span><div class="radio-cards">' +
      MEDIA_TYPES.map(([value, title, desc], i) => radioCard("media_type", value, i === 0 ? value : "", title, desc)).join("") +
      "</div></div>" +
      '<div class="grid-2"><label class="field"><span>最低分辨率</span><select name="resolution"><option value="1080">1080p（推荐）</option><option value="4K">4K</option><option value="720">720p</option></select></label>' +
      '<label class="field"><span>每段候选数</span><select name="top">' + [3, 4, 5, 6, 8].map((n) => '<option value="' + n + '">' + n + " 条</option>").join("") + "</select></label></div>" +
      "<details><summary>高级选项</summary>" +
      '<label class="check"><input type="checkbox" name="download"><span>把主选和备选下载到本地（占用磁盘和流量）</span></label>' +
      '<label class="check"><input type="checkbox" name="allow_judge_fallback"><span>评分模型出错时，允许用关键词启发式评分代替</span></label>' +
      '<label class="check"><input type="checkbox" name="allow_search_fallback"><span>候选不足时，允许放宽搜索</span></label>' +
      '<label class="check"><input type="checkbox" name="allow_planner_fallback"><span>文案分析模型出错时，允许用本地规则拆段</span></label>' +
      "</details>" +
      '<div class="actions" style="margin-top:12px"><button class="btn primary big" type="submit"' + (r.ready ? "" : " disabled") + ">开始匹配素材</button>" +
      '<span class="muted small">评分：' + scoring + ' · <a href="#/settings">修改</a></span></div></form>';
    const form = document.getElementById("new-form");
    const count = document.getElementById("count");
    const update = () => {
      count.textContent = form.text.value.length + " / 20000 字";
      sessionStorage.setItem("scriptmate-draft", form.text.value);
    };
    form.text.addEventListener("input", update);
    update();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!form.text.value.trim()) { toast("请先粘贴文案"); return; }
      const button = form.querySelector("button[type=submit]");
      button.disabled = true;
      try {
        const record = await api("/api/jobs", {
          method: "POST",
          json: {
            text: form.text.value,
            aspect: form.querySelector('input[name="aspect"]:checked').value,
            resolution: form.resolution.value,
            media_type: form.querySelector('input[name="media_type"]:checked').value,
            top: Number(form.top.value),
            download: form.download.checked,
            allow_judge_fallback: form.allow_judge_fallback.checked,
            allow_search_fallback: form.allow_search_fallback.checked,
            allow_planner_fallback: form.allow_planner_fallback.checked,
          },
        });
        appState.running_job = record.job_id;
        location.hash = "#/job/" + encodeURIComponent(record.job_id);
      } catch (error) {
        toast(error.message);
        button.disabled = false;
      }
    });
  }

  // ---------- job: progress + review ----------
  async function renderJob(jobId) {
    setNav("review");
    lastJobId = jobId;
    sessionStorage.setItem("scriptmate-last-job", jobId);
    const data = await api("/api/jobs/" + encodeURIComponent(jobId));
    const job = data.job;
    if (job.status === "running") return renderProgress(jobId, data);
    if (job.status !== "completed") {
      view.innerHTML = '<div class="card"><h2>任务' + ({ failed: "失败", cancelled: "已取消", interrupted: "已中断" }[job.status] || job.status) + "</h2>" +
        (job.error ? '<p class="muted">' + esc(job.error) + "</p>" : "") +
        '<p class="muted">文案：' + esc((data.input.text || "").slice(0, 120)) + '</p><div class="actions"><a class="btn primary" href="#/new">重新开始</a><a class="btn" href="#/settings">检查设置</a></div></div>';
      appState.running_job = null;
      return;
    }
    appState.running_job = null;
    renderReview(jobId, data);
  }

  function renderProgress(jobId, data) {
    const job = data.job;
    const total = job.total_segments;
    const done = job.completed_segments || 0;
    const started = new Date(job.created_at);
    const elapsed = Math.max(0, Math.round((Date.now() - started.getTime()) / 1000));
    const stage = total ? "正在匹配第 " + Math.min(done + 1, total) + " / " + total + " 段" : "正在分析文案、拆分段落…";
    view.innerHTML = '<div class="card"><h2>' + stage + "</h2>" +
      '<div class="progress' + (total ? "" : " indeterminate") + '"><div style="width:' + (total ? Math.round(done / total * 100) : 30) + '%"></div></div>' +
      '<div class="muted small">已用时 ' + Math.floor(elapsed / 60) + " 分 " + (elapsed % 60) + " 秒 · 每段会搜索多个素材源并逐条评审，通常每段 10–40 秒</div>" +
      '<p class="muted">' + esc((data.input.text || "").slice(0, 160)) + (data.input.text && data.input.text.length > 160 ? "…" : "") + "</p>" +
      '<div class="actions"><button class="btn" id="cancel">取消任务</button></div></div>';
    document.getElementById("cancel").addEventListener("click", async () => {
      if (!confirm("取消后已发出的请求可能已经消耗额度，确定取消？")) return;
      await api("/api/jobs/" + encodeURIComponent(jobId) + "/cancel", { method: "POST" });
      route();
    });
    pollTimer = setTimeout(() => { if (location.hash === "#/job/" + encodeURIComponent(jobId)) route(); }, 1500);
  }

  let reviewMediaType = "auto";
  const REMATCH_MEDIA = [["auto", "视频或图片"], ["video", "只要视频"], ["image", "只要图片"]];

  // Second-round matching for one segment: new queries from the planner, steered by an optional hint.
  function rematchHtml(segment) {
    const history = segment.rematches || [];
    const last = history[history.length - 1];
    return '<div class="rematch">' +
      '<button type="button" class="btn small" data-rematch-toggle>二次匹配</button>' +
      (history.length ? ' <span class="muted small">已二次匹配 ' + history.length + " 次，上次搜索词：" + esc((last.queries || []).join("、")) + "</span>" : "") +
      '<form class="rematch-form" hidden>' +
      '<label class="field"><span>想要什么画面？ <span class="hint">可不填：不填就换一批不同角度、不同景别的画面</span></span>' +
      '<input type="text" name="hint" maxlength="200" placeholder="例如：冰川崩塌的航拍、卫星视角的海岸线"></label>' +
      '<div class="rematch-row"><select name="media_type">' +
      REMATCH_MEDIA.map(([value, label]) => '<option value="' + value + '"' + (value === reviewMediaType ? " selected" : "") + ">" + label + "</option>").join("") +
      '</select><button type="submit" class="btn small primary">重新搜索这一段</button>' +
      '<span class="muted small" data-rematch-status></span></div></form></div>';
  }

  function bindRematch(el, jobId, segment, feedback) {
    const toggle = el.querySelector("[data-rematch-toggle]");
    const form = el.querySelector(".rematch-form");
    if (!toggle || !form) return;
    toggle.addEventListener("click", () => {
      form.hidden = !form.hidden;
      if (!form.hidden) form.hint.focus();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = form.querySelector("button[type=submit]");
      const status = form.querySelector("[data-rematch-status]");
      submit.disabled = true;
      status.textContent = "正在重新规划搜索词、搜索并评审，通常 20–60 秒……";
      try {
        const result = await api("/api/jobs/" + encodeURIComponent(jobId) + "/segments/" + encodeURIComponent(segment.id) + "/rematch", {
          method: "POST", json: { hint: form.hint.value.trim(), media_type: form.media_type.value },
        });
        Object.assign(segment, result.segment);
        renderSegment(el, jobId, segment, feedback, result.added[0] || null);
        const warnings = (result.warnings || []).slice(0, 2);
        const summary = result.added.length ? "新增 " + result.added.length + " 条候选，已排在备选最前面" : "这次没有找到新的候选，换个说法再试试";
        toast(warnings.length ? summary + "。部分素材源出错：" + warnings.join("；") : summary, warnings.length ? 9000 : 2600);
      } catch (error) {
        status.textContent = error.message;
        submit.disabled = false;
      }
    });
  }

  function segmentCandidates(segment) {
    return [segment.chosen, ...(segment.alternatives || [])].filter(Boolean);
  }

  function renderReview(jobId, data) {
    reviewMediaType = data.input.media_type || "auto";
    const manifest = data.manifest;
    const feedback = data.feedback || { ratings: {}, selections: {} };
    const summary = manifest.match_summary || {};
    const segments = manifest.segments || [];
    const unmatched = segments.filter((s) => s.type !== "skip" && !s.chosen).length;
    const review = segments.filter((s) => s.chosen && (s.chosen.needs_review || s.review_priority === "high" || s.review_priority === "critical")).length;
    view.innerHTML =
      '<div class="page-head"><div><h1>审阅素材</h1><div class="muted">' + esc(fmtTime(data.job.created_at)) + " · " + segments.length + " 段 · " +
      esc(MODE_LABELS[data.input.scoring_mode || ""] || "") + "</div></div>" +
      '<a class="btn" href="#/new">新文案</a></div>' +
      '<div class="summary-row">' +
      stat(summary.exact || 0, "精准匹配") + stat(summary.approximate || 0, "近似匹配") + stat(summary.generic_real || 0, "通用画面") +
      stat(unmatched, "未达门槛") + stat(review, "建议人工复核") + "</div>" +
      ((manifest.warnings || []).length ? '<div class="card"><h3>提示</h3><ul class="notes">' + manifest.warnings.slice(0, 8).map((w) => "<li>" + esc(w) + "</li>").join("") + "</ul></div>" : "") +
      '<p class="muted small">给候选打 1–5 分、或把更合适的备选设为主选：导出表会用你的选择，“评分校准”页会用这些评分检验模型和你的一致程度。</p>' +
      '<div id="segments"></div>' +
      '<div class="export-bar"><strong>导出</strong>' +
      '<a class="btn primary" href="' + withToken("/api/jobs/" + jobId + "/export/selection") + '">最终选择表（CSV）</a>' +
      '<a class="btn" href="' + withToken("/api/jobs/" + jobId + "/export/attributions") + '">署名清单</a>' +
      '<a class="btn" href="' + withToken("/api/jobs/" + jobId + "/export/review") + '">离线审阅页</a>' +
      '<a class="btn" href="' + withToken("/api/jobs/" + jobId + "/export/manifest") + '">manifest.json</a>' +
      '<span class="muted small">文件夹：' + esc(data.job.output_dir) + "</span></div>";
    const container = document.getElementById("segments");
    segments.forEach((segment) => {
      const el = document.createElement("section");
      el.className = "segment";
      container.appendChild(el);
      renderSegment(el, jobId, segment, feedback, null);
    });
  }
  function stat(value, label) {
    return '<div class="stat"><div class="value">' + esc(value) + '</div><div class="label">' + esc(label) + "</div></div>";
  }

  function renderSegment(el, jobId, segment, feedback, focusedId) {
    const key = String(segment.id);
    const candidates = segmentCandidates(segment);
    const selection = (feedback.selections[key] || {}).candidate_id;
    const primaryId = selection || (segment.chosen && segment.chosen.id);
    const shownId = focusedId || primaryId || (candidates[0] && candidates[0].id);
    const shown = candidates.find((c) => c.id === shownId);
    const ratings = feedback.ratings[key] || {};
    const head = '<div class="segment-head"><span class="idx">段落 ' + esc(segment.id) + "</span>" +
      '<span class="chip">' + esc(segment.segment_role || "") + "</span>" +
      (segment.type === "skip" ? '<span class="chip">口播/人工镜头</span>' : "") +
      (selection ? '<span class="chip accent">已人工改选</span>' : "") +
      (!segment.chosen && segment.type !== "skip" ? '<span class="chip warn">主选未达门槛</span>' : "") + "</div>";
    const left = '<div><p class="segment-text">' + esc(segment.text) + "</p>" +
      (segment.strategy ? '<div class="muted small">' + esc(segment.strategy) + "</div>" : "") +
      (segment.edit_suggestion ? '<div class="muted small">剪辑建议：' + esc(segment.edit_suggestion) + "</div>" : "") +
      ((segment.notes || []).slice(1).length ? '<ul class="notes">' + segment.notes.slice(1).map((n) => "<li>" + esc(n) + "</li>").join("") + "</ul>" : "") +
      (segment.external_search_links || []).map((link) => '<a class="btn small" target="_blank" rel="noreferrer" href="' + esc(link.url) + '">去 ' + esc(link.name) + " 搜</a> ").join("") +
      rematchHtml(segment) +
      "</div>";
    let right = "";
    if (segment.type === "skip") {
      right = '<div class="preview empty">这一段留给真人口播或现场镜头</div>';
    } else if (!shown) {
      right = '<div class="preview empty">没有找到候选</div>';
    } else {
      right = candidateDetail(jobId, segment, shown, shown.id === primaryId, ratings[shown.id]) +
        (candidates.length > 1 ? '<div class="alts">' + candidates.map((c) => altCard(jobId, c, c.id === shownId, c.id === primaryId, ratings[c.id])).join("") + "</div>" : "");
    }
    el.innerHTML = head + '<div class="segment-body">' + left + "<div>" + right + "</div></div>";

    el.querySelectorAll("[data-focus]").forEach((button) => button.addEventListener("click", () => renderSegment(el, jobId, segment, feedback, button.dataset.focus)));
    el.querySelectorAll("[data-rate]").forEach((button) => button.addEventListener("click", async () => {
      const value = Number(button.dataset.rate);
      const current = (ratings[shown.id] || {}).rating;
      try {
        const updated = await api("/api/jobs/" + encodeURIComponent(jobId) + "/feedback", {
          method: "PUT", json: { segment_id: segment.id, candidate_id: shown.id, rating: current === value ? null : value, clear_rating: current === value },
        });
        Object.assign(feedback, updated);
        renderSegment(el, jobId, segment, feedback, shown.id);
      } catch (error) { toast(error.message); }
    }));
    el.querySelectorAll("[data-select]").forEach((button) => button.addEventListener("click", async () => {
      try {
        const updated = await api("/api/jobs/" + encodeURIComponent(jobId) + "/feedback", {
          method: "PUT", json: { segment_id: segment.id, candidate_id: shown.id, select: button.dataset.select === "1" },
        });
        Object.assign(feedback, updated);
        renderSegment(el, jobId, segment, feedback, shown.id);
        toast(button.dataset.select === "1" ? "已设为这一段的主选" : "已恢复自动主选");
      } catch (error) { toast(error.message); }
    }));
    el.querySelectorAll(".dist").forEach(bindDistTooltip);
    bindRematch(el, jobId, segment, feedback);
  }

  function previewHtml(jobId, candidate) {
    const file = candidate.file || candidate.uri;
    const thumb = mediaUrl(jobId, candidate.thumbnail_url);
    const src = mediaUrl(jobId, file);
    if (candidate.media_type === "video" && (isVideoUrl(file) || !thumb)) {
      return '<video class="preview" controls preload="none" muted playsinline' + (thumb ? ' poster="' + esc(thumb) + '"' : "") + ' src="' + esc(src) + '"></video>';
    }
    const image = candidate.media_type === "image" ? (src || thumb) : (thumb || src);
    return image ? '<img class="preview" loading="lazy" alt="" src="' + esc(image) + '">' : '<div class="preview empty">无预览</div>';
  }

  function candidateDetail(jobId, segment, c, isPrimary, ratingEntry) {
    const scope = SCOPE_LABELS[c.evidence_scope] || ["画面待核对", "warn"];
    const rating = ratingEntry && ratingEntry.rating;
    const confidence = c.score_confidence;
    const confidenceLabel = confidence == null ? "" : (c.needs_review ? ["低，建议人工复核", "warn"] : confidence >= 0.6 ? ["高", "good"] : ["中", ""]);
    const links = [];
    if (c.source_page && /^https?:/i.test(c.source_page)) links.push('<a href="' + esc(c.source_page) + '" target="_blank" rel="noreferrer">来源页</a>');
    if (c.uri && /^https?:/i.test(c.uri)) links.push('<a href="' + esc(c.uri) + '" target="_blank" rel="noreferrer">素材直链</a>');
    return previewHtml(jobId, c) +
      '<div class="primary-head"><div>' + (isPrimary ? '<span class="chip accent">主选</span> ' : '<span class="chip">备选</span> ') +
      (c.rematch_round ? '<span class="chip accent">二次匹配 · 第 ' + esc(c.rematch_round) + " 轮</span> " : "") +
      '<span class="chip">' + esc(c.source_label || c.source) + '</span> <span class="chip ' + scope[1] + '">' + esc(scope[0]) + "</span> " +
      (c.resolution ? '<span class="chip">' + esc(c.resolution) + "</span>" : "") +
      (c.needs_crop ? ' <span class="chip warn" title="' + esc(c.crop_note || "") + '">需裁切</span>' : "") + "</div>" +
      '<div class="actions">' + (isPrimary ? (segment.chosen && segment.chosen.id !== c.id ? '<button class="btn small" data-select="0">恢复自动主选</button>' : "") : '<button class="btn small primary" data-select="1">设为主选</button>') + "</div></div>" +
      distChart(c) +
      (c.fit_statement ? '<div class="verdict">' + esc(c.fit_statement) + "</div>" : (c.reason ? '<div class="verdict">' + esc(c.reason) + "</div>" : "")) +
      '<dl class="kv">' +
      (c.visual_observation ? "<dt>看到的画面</dt><dd>" + esc(c.visual_observation) + "</dd>" : "") +
      ((c.missing_concepts || []).length ? "<dt>缺少</dt><dd>" + esc(c.missing_concepts.join("；")) + "</dd>" : "") +
      ((c.conflicts || []).length ? "<dt>冲突</dt><dd>" + esc(c.conflicts.join("；")) + "</dd>" : "") +
      (confidenceLabel ? '<dt>评分一致性</dt><dd><span class="chip ' + confidenceLabel[1] + '">' + esc(confidenceLabel[0]) + "</span></dd>" : "") +
      "<dt>评分方式</dt><dd>" + esc(METHOD_LABELS[c.score_method] || c.score_method || "") + " · 综合分 " + fmt(c.score) + (c.direct_score != null ? " · 评审自评 " + fmt(c.direct_score) : "") + "</dd>" +
      "<dt>许可</dt><dd>" + esc(licenseText(c)) + (c.attribution_required ? '（需署名：' + esc(c.attribution || c.creator || "见来源页") + "）" : "") + "</dd>" +
      (links.length ? "<dt>链接</dt><dd>" + links.join(" · ") + "</dd>" : (c.uri && !/^https?:/i.test(c.uri) ? "<dt>文件</dt><dd class=\"path\">" + esc(c.uri) + "</dd>" : "")) +
      "</dl>" +
      '<div class="primary-head"><span class="muted small">你的评分（用于评分校准）</span><div class="rating">' +
      [1, 2, 3, 4, 5].map((n) => '<button type="button" title="' + n + " · " + LEVEL_LABELS[n - 1] + '" data-rate="' + n + '" class="' + (rating === n ? "on" : "") + '">' + n + "</button>").join("") +
      "</div></div>";
  }

  function altCard(jobId, c, focused, primary, ratingEntry) {
    const thumb = mediaUrl(jobId, c.thumbnail_url) || (c.media_type === "image" ? mediaUrl(jobId, c.file || c.uri) : "");
    const media = thumb ? '<img loading="lazy" alt="" src="' + esc(thumb) + '">' : '<div class="thumb-empty">' + (c.media_type === "video" ? "视频" : "无预览") + "</div>";
    const score = c.p_usable != null ? "可用 " + pct(c.p_usable) : "分 " + fmt(c.score);
    return '<button type="button" class="alt' + (focused ? " focused" : "") + '" data-focus="' + esc(c.id) + '">' + media +
      '<div class="meta"><span>' + (primary ? "主选" : (c.rematch_round ? "二次 · " : "") + esc(c.source_label || c.source)) + "</span><span>" + esc(score) + "</span></div>" +
      ((ratingEntry && ratingEntry.rating) ? '<div class="meta muted"><span>你评 ' + ratingEntry.rating + " 分</span></div>" : "") + "</button>";
  }

  // Five ordered levels, one series: bar height = probability of that rating.
  function distChart(c) {
    const dist = c.score_distribution;
    if (!dist || dist.length !== 5) return "";
    const w = 22, gap = 2, h = 40, max = Math.max(...dist, 0.0001);
    let bars = "";
    dist.forEach((p, i) => {
      const bh = Math.max(p / max * h, p > 0 ? 2 : 0);
      const x = i * (w + gap), y = h - bh, r = Math.min(4, bh / 2);
      const path = bh > 0 ? "M" + x + "," + h + "V" + (y + r) + "Q" + x + "," + y + " " + (x + r) + "," + y + "H" + (x + w - r) + "Q" + (x + w) + "," + y + " " + (x + w) + "," + (y + r) + "V" + h + "Z" : "";
      bars += (path ? '<path class="bar" d="' + path + '"></path>' : "") +
        '<rect class="bar-hit" x="' + (x - 1) + '" y="0" width="' + (w + gap) + '" height="' + (h + 14) + '" data-tip="评级 ' + (i + 1) + "（" + LEVEL_LABELS[i] + "）：" + pct(p) + '"></rect>' +
        '<text class="tick" x="' + (x + w / 2) + '" y="' + (h + 12) + '" text-anchor="middle">' + (i + 1) + "</text>";
    });
    const width = 5 * w + 4 * gap;
    return '<div class="dist" role="img" aria-label="评分分布：' + dist.map((p, i) => (i + 1) + " 分 " + pct(p)).join("，") + '">' +
      '<svg width="' + width + '" height="' + (h + 14) + '" viewBox="0 0 ' + width + " " + (h + 14) + '">' + bars +
      '<line class="axis" x1="0" x2="' + width + '" y1="' + h + '" y2="' + h + '"></line></svg>' +
      '<div class="headline"><div class="value">' + pct(c.p_usable) + '</div><div class="label">评 4–5 分（可直接用）的概率</div></div>' +
      '<div class="headline"><div class="value">' + fmt(c.score_expected, 1) + '</div><div class="label">期望评级（1–5）</div></div></div>';
  }
  let tooltipEl = null;
  function bindDistTooltip(el) {
    el.querySelectorAll("[data-tip]").forEach((rect) => {
      rect.addEventListener("mousemove", (event) => {
        if (!tooltipEl) { tooltipEl = document.createElement("div"); tooltipEl.className = "tooltip"; document.body.appendChild(tooltipEl); }
        tooltipEl.textContent = rect.dataset.tip;
        tooltipEl.hidden = false;
        // Sit above the chart so the headline numbers beside it stay readable.
        const box = (rect.ownerSVGElement || rect).getBoundingClientRect();
        const width = tooltipEl.offsetWidth;
        tooltipEl.style.left = Math.max(8, Math.min(window.innerWidth - width - 8, event.clientX - width / 2)) + "px";
        tooltipEl.style.top = Math.max(8, box.top - tooltipEl.offsetHeight - 6) + "px";
      });
      rect.addEventListener("mouseleave", hideTooltip);
    });
  }
  function hideTooltip() { if (tooltipEl) tooltipEl.hidden = true; }

  // ---------- history ----------
  async function renderHistory() {
    setNav("history");
    const data = await api("/api/jobs");
    const statusChip = { completed: ["完成", "good"], running: ["进行中", "accent"], failed: ["失败", "bad"], cancelled: ["已取消", ""], interrupted: ["已中断", "warn"] };
    view.innerHTML = '<div class="page-head"><div><h1>历史任务</h1><div class="muted">结果保存在 ' + esc(appState.output_root) + "</div></div>" +
      '<a class="btn primary" href="#/new">新文案</a></div>' +
      (data.jobs.length ? '<div class="card"><table class="data"><thead><tr><th>时间</th><th>文案</th><th>比例</th><th>段落</th><th>评分方式</th><th>已评分</th><th>状态</th></tr></thead><tbody>' +
        data.jobs.map((job) => {
          const chip = statusChip[job.status] || [job.status, ""];
          return '<tr class="link" data-job="' + esc(job.job_id) + '"><td class="nowrap">' + esc(fmtTime(job.created_at)) + "</td><td>" + esc(job.snippet) + '</td><td class="nowrap">' + esc(job.aspect) +
            "</td><td>" + esc(job.total_segments == null ? "—" : job.total_segments) + "</td><td>" + esc(MODE_LABELS[job.scoring_mode] || job.scoring_mode || "—") + "</td><td>" + esc(job.rated) +
            '</td><td><span class="chip ' + chip[1] + '">' + esc(chip[0]) + "</span></td></tr>";
        }).join("") + "</tbody></table></div>"
        : '<div class="card empty-state">还没有任务。<a href="#/new">粘贴一段文案开始</a></div>');
    view.querySelectorAll("tr[data-job]").forEach((row) => row.addEventListener("click", () => { location.hash = "#/job/" + encodeURIComponent(row.dataset.job); }));
  }

  // ---------- calibration ----------
  async function renderCalibration() {
    setNav("calibration");
    const m = await api("/api/eval");
    const head = '<div class="page-head"><div><h1>评分校准</h1><div class="muted">用你在审阅页打的分，检验模型评分和人工判断的一致程度（论文同款指标的小规模版本）。</div></div></div>';
    if (!m.rated_candidates && !m.selections) {
      view.innerHTML = head + '<div class="card empty-state">还没有人工评分。到审阅页给一些候选打 1–5 分，或把更合适的备选设为主选，这里就会出现结果。<br>建议至少评 30 条，指标才比较稳定。</div>';
      return;
    }
    const tiles = [
      [m.rated_candidates, "已评分候选", ""],
      [m.spearman == null ? "—" : fmt(m.spearman), "排序一致性（Spearman）", "1 表示模型排序和你完全一致，0 表示无关"],
      [m.ks_similarity == null ? "—" : pct(m.ks_similarity), "分布相似度（1 − KS）", "模型给出的评级分布和你的评分分布有多像"],
      [m.ndcg_at_3 == null ? "—" : fmt(m.ndcg_at_3), "前 3 名质量（NDCG@3）", "同一段里，模型排前面的是不是你评分高的"],
      [m.top1_agreement == null ? "—" : pct(m.top1_agreement), "主选一致率", "你改选或确认的主选里，与自动主选相同的比例（" + m.selections + " 段）"],
      [m.mean_abs_error_levels == null ? "—" : fmt(m.mean_abs_error_levels, 2) + " 档", "平均偏差", "模型期望评级与你评分的平均差距"],
    ];
    let html = head + '<div class="summary-row">' + tiles.map((t) => '<div class="stat" title="' + esc(t[2]) + '"><div class="value">' + esc(t[0]) + '</div><div class="label">' + esc(t[1]) + "</div>" + (t[2] ? '<div class="muted small">' + esc(t[2]) + "</div>" : "") + "</div>").join("") + "</div>";
    if (m.ssr_vs_direct) {
      const c = m.ssr_vs_direct;
      html += '<div class="card"><h2>SSR 对比直接打分（同一批 ' + c.n + " 条候选）</h2>" +
        '<table class="data"><thead><tr><th></th><th>排序一致性</th><th>分布相似度</th></tr></thead><tbody>' +
        "<tr><td>SSR（先写结论再换算）</td><td>" + fmt(c.ssr_spearman) + "</td><td>" + pct(c.ssr_ks_similarity) + "</td></tr>" +
        "<tr><td>评审直接给的 1–5 分</td><td>" + fmt(c.direct_spearman) + "</td><td>" + pct(c.direct_ks_similarity) + "</td></tr></tbody></table>" +
        '<p class="muted small">哪一行更高，说明哪种评分更接近你的判断。样本少于 30 条时差异不太可靠。</p></div>';
    }
    const methods = Object.entries(m.by_method || {});
    if (methods.length) {
      html += '<div class="card"><h2>按评分方式</h2><table class="data"><thead><tr><th>评分方式</th><th>条数</th><th>排序一致性</th><th>分布相似度</th></tr></thead><tbody>' +
        methods.map(([name, v]) => "<tr><td>" + esc(METHOD_LABELS[name] || name) + "</td><td>" + v.n + "</td><td>" + fmt(v.spearman) + "</td><td>" + pct(v.ks_similarity) + "</td></tr>").join("") + "</tbody></table></div>";
    }
    if ((m.calibration || []).length) {
      html += '<div class="card"><h2>校准表</h2><p class="muted small">模型预测为某一档的候选，你平均打了几分。理想情况下两列接近。</p><table class="data"><thead><tr><th>模型预测评级</th><th>条数</th><th>你的平均评分</th></tr></thead><tbody>' +
        m.calibration.map((row) => "<tr><td>" + row.predicted_level + "</td><td>" + row.n + "</td><td>" + fmt(row.mean_human_rating, 2) + "</td></tr>").join("") + "</tbody></table></div>";
    }
    view.innerHTML = html;
  }

  route();
})();
