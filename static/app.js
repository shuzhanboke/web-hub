/* WebHub 前端逻辑：五步向导、新手引导、专业视图和实时状态刷新。 */
"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const PROVIDER_LABEL = { cpolar: "cpolar", cloudflared: "Cloudflare 临时通道", tailscale: "Tailscale", ngrok: "ngrok", frp: "frp" };
const PROVIDER_SHORT = {
  cpolar: "国内访问稳定，地址每次会变化",
  cloudflared: "无需账号，地址随机，适合临时演示",
  tailscale: "只有登录同一账号的设备能打开",
};
const STATUS_LABEL = {
  starting: "正在连接",
  online: "在线",
  stopping: "正在停止",
  stopped: "已停止",
  failed: "失败",
};
const KIND_LABEL = { page: "网页", api: "接口", unknown: "未识别", none: "非网页" };

const state = {
  step: 1,
  view: "wizard",
  proTab: "services",
  includeAll: false,
  services: [],
  allServices: [],
  stats: { visible_count: 0, all_count: 0 },
  selected: null,
  provider: "",
  providers: [],
  tools: {},
  config: {},
  existing: [],
  session: null,
  pollTimer: null,
  uptimeTimer: null,
  autoTimer: null,
  proTunnels: [],
  onboardSlide: 1,
  busy: false,
};

/* ------------------------------------------------------------ 基础工具 */
function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function api(path, options = {}) {
  const { timeout = 12000, ...fetchOptions } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      signal: controller.signal,
      ...fetchOptions,
    });
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      throw new Error("本地服务返回了无法识别的内容");
    }
    if (!response.ok || data.ok === false) {
      const error = new Error(data.message || "操作没有成功");
      error.hint = data.hint || "";
      throw error;
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("操作时间有点长，请稍后再试。");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

function toast(message) {
  const box = $("#toast");
  box.textContent = message;
  box.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => box.classList.add("hidden"), 2600);
}

function formatUptime(startedAt) {
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - Number(startedAt || 0)));
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours > 0) return `${hours} 小时 ${minutes % 60} 分`;
  if (minutes > 0) return `${minutes} 分 ${seconds % 60} 秒`;
  return `${seconds} 秒`;
}

function providerName(id) {
  return PROVIDER_LABEL[id] || id || "未知渠道";
}

function providerInfo(id) {
  return state.providers.find((item) => item.id === id) || {};
}

/* ------------------------------------------------------------ 启动 */
document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  goStep(1);
  boot();
});

async function boot() {
  setScanning(true, "正在检查本机正在运行的服务...");
  try {
    const overview = await api("/api/overview");
    applyOverview(overview);
    chooseDefaultProvider();
    renderProviders();
    renderExisting(overview.existing || []);
    renderConfigTools(overview.tools || {});
    refreshProviders();
    await loadServices(false);
    if (overview.first_run && !localStorage.getItem("webhub.onboarded")) {
      showOnboard(1);
    }
  } catch (error) {
    setScanError(error);
  }
}

function applyOverview(overview) {
  state.providers = overview.providers || [];
  state.tools = overview.tools || {};
  state.config = overview.config || {};
  state.existing = overview.existing || [];
  $("#stat-services").textContent = overview.service_count ?? "--";
  $("#stat-tunnels").textContent = overview.active_count ?? "--";
  $("#stat-ip").textContent = overview.lan_ip || "未检测到";
}

function chooseDefaultProvider() {
  const available = state.providers.filter((item) => item.available);
  const preferredId = state.config.default_provider || "cpolar";
  const preferred = available.find((item) => item.id === preferredId);
  if (preferred) {
    state.provider = preferred.id;
    return;
  }
  if (available.length) {
    state.provider = available[0].id;
    return;
  }
  // 没有任何现成渠道时，仍选默认渠道，让准备面板引导用户完成一次登录。
  state.provider = (state.providers[0] && state.providers[0].id) || "cpolar";
}

/* ------------------------------------------------------------ 扫描与服务 */
async function loadServices(force) {
  setScanning(true, force ? "正在重新扫描本机端口..." : "正在检查本机正在运行的服务...");
  try {
    const data = await api(`/api/services?all=1&refresh=${force ? 1 : 0}`);
    state.allServices = data.services || [];
    state.services = state.allServices.filter((item) => !item.hidden && item.is_web && item.kind === "page" && !item.no_expose);
    state.stats = { visible_count: data.visible_count || 0, all_count: data.all_count || 0 };
    renderServiceGrid();
    renderServicesTable();
    updateScanResult();
    $("#stat-services").textContent = data.visible_count || 0;
  } catch (error) {
    setScanError(error);
  } finally {
    setScanning(false);
  }
}

function setScanning(scanning, message) {
  const spinner = $("#scan-spinner");
  if (spinner) spinner.classList.toggle("hidden", !scanning);
  if (message) $("#scan-text").textContent = message;
  $("#btn-step1-next").disabled = Boolean(scanning);
  if (scanning) $("#scan-empty").classList.add("hidden");
}

function updateScanResult() {
  const count = state.stats.visible_count || state.services.length;
  const total = state.stats.all_count || state.allServices.length;
  $("#scan-text").innerHTML = `发现 <strong>${count}</strong> 个可以分享的服务 <span class="muted">（共检查 ${total} 个端口）</span>`;
  $("#scan-empty").classList.toggle("hidden", count > 0);
  $("#btn-step1-next").disabled = false;
  $("#stat-services").textContent = count;
}

function setScanError(error) {
  $("#scan-spinner").classList.add("hidden");
  $("#scan-text").textContent = `扫描没有完成：${error.message}`;
  $("#scan-empty").classList.remove("hidden");
  $("#scan-empty").innerHTML = `<strong>暂时没能读到本机服务</strong><p>${esc(error.message)}。可以点“重新扫描”再试一次。</p>`;
  $("#btn-step1-next").disabled = false;
}

function renderServiceGrid() {
  const grid = $("#service-grid");
  if (!state.services.length) {
    grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1"><strong>没有找到可以分享的网站</strong><p>先把你的网站程序启动起来，然后点上一步的“重新扫描”；也可以在下面手动填写端口。</p></div>`;
    return;
  }
  grid.innerHTML = state.services.map((service) => {
    const selected = state.selected && state.selected.port === service.port;
    const badges = [];
    if (service.framework) badges.push(`<span class="badge blue">${esc(service.framework)}</span>`);
    badges.push(`<span class="badge">${KIND_LABEL[service.kind] || "服务"}</span>`);
    if (service.lan_url) badges.push(`<span class="badge green">局域网可访问</span>`);
    return `
      <button class="service-card ${selected ? "selected" : ""}" data-port="${service.port}" type="button">
        <div class="svc-top">
          <div>
            <div class="svc-name">${esc(service.name)}</div>
            <div class="svc-port"><span class="term" data-tip="程序在电脑里的门牌号，一般不用改。">端口</span> ${service.port}</div>
          </div>
          <span class="check" aria-hidden="true"></span>
        </div>
        <div class="tag-row">${badges.join("")}</div>
        <div class="svc-url">${esc(service.local_url || "")}</div>
      </button>`;
  }).join("");
}

function selectService(service) {
  state.selected = service;
  renderServiceGrid();
  $("#btn-step2-next").disabled = false;
  $("#manual-hint").textContent = "";
}

/* ------------------------------------------------------------ 渠道 */
function renderProviders() {
  const grid = $("#provider-grid");
  grid.innerHTML = state.providers.map((item) => {
    const selected = state.provider === item.id;
    const classes = ["provider-card", selected ? "selected" : "", item.available ? "" : "needs-config"].join(" ");
    const badgeClass = item.available ? "green" : "amber";
    return `
      <button class="${classes}" data-provider="${esc(item.id)}" type="button">
        <div class="p-head">
          <div>
            <div class="p-name">${esc(item.name)} <span class="badge ${badgeClass}">${esc(item.badge || "")}</span></div>
            <div class="p-title">${esc(item.title || "")}</div>
          </div>
        </div>
        <div class="p-desc">${esc(item.description || "")}</div>
        ${item.reason ? `<div class="p-reason">${esc(item.reason)}</div>` : ""}
        ${item.available ? "" : `<div class="p-config-link">点击这里自动准备</div>`}
      </button>`;
  }).join("");
  updateProviderNotice();
  renderProviderSetup();
  $("#btn-step3-next").disabled = !providerInfo(state.provider).available;
}

function selectProvider(id) {
  state.provider = id;
  renderProviders();
}

function updateProviderNotice() {
  const info = providerInfo(state.provider);
  const notice = $("#provider-notice");
  if (!info.id) {
    notice.innerHTML = `<strong>还没有可用的渠道</strong><span>先在下面选择一个渠道并完成配置。</span>`;
    return;
  }
  if (!info.available) {
    notice.innerHTML = `<strong>${esc(info.name)} 还不能用</strong><span>${esc(info.reason || "")} 点下面的按钮，我来自动准备；只有需要登录时才会打开登录页。</span>`;
    return;
  }
  if (info.id === "cpolar") {
    notice.innerHTML = `<strong>推荐 cpolar</strong><span>国内访问更稳定，已经用你电脑上的账号登录好了。免费版同时能开的通道数量有限，地址每次会变化。</span>`;
  } else if (info.id === "cloudflared") {
    notice.innerHTML = `<strong>Cloudflare 临时通道</strong><span>不用登录，点一下就能拿到随机地址。国内网络偶尔会慢，地址在关闭后立即失效。</span>`;
  } else {
    notice.innerHTML = `<strong>Tailscale</strong><span>这不是公网地址，只有登录同一 Tailscale 账号的手机或电脑能打开，适合自己用。</span>`;
  }
}

async function refreshProviders() {
  try {
    const data = await api("/api/providers", { timeout: 30000 });
    state.providers = data.providers || state.providers;
    state.tools = data.tools || state.tools;
    if (!providerInfo(state.provider).id) chooseDefaultProvider();
    renderProviders();
    renderConfigTools(state.tools);
  } catch (error) {
    // 首屏已经用快速检测结果渲染，这里失败就保持原样。
  }
}

let providerPollTimer = null;

function stopProviderPolling() {
  if (providerPollTimer) clearTimeout(providerPollTimer);
  providerPollTimer = null;
}

function renderProviderSetup() {
  const box = $("#provider-config");
  if (!box) return;
  const info = providerInfo(state.provider);
  if (!info.id || info.available) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  const tool = (state.tools || {})[info.id] || {};

  if (info.can_configure === false) {
    const links = [];
    if (info.download_url) links.push(`<a class="text-link" href="${esc(info.download_url)}" target="_blank" rel="noopener">了解 ${esc(info.name)}</a>`);
    box.innerHTML = `
      <div class="config-card">
        <div class="config-head"><strong>${esc(info.name)} 暂未接入</strong><span class="badge gray">占位</span></div>
        <p class="config-reason">${esc(info.reason || "")}</p>
        <p class="config-hint">${esc(info.configure_hint || "")}</p>
        <div class="config-links">${links.join("")}</div>
      </div>`;
    return;
  }

  let buttonLabel = "自动准备通道";
  if (info.id === "cpolar") buttonLabel = "自动准备（需要登录时只打开登录页）";
  else if (info.id === "cloudflared") buttonLabel = "自动下载并准备";
  else if (info.id === "tailscale") buttonLabel = tool.found ? "打开登录页，登录后自动继续" : "打开安装页";

  box.innerHTML = `
    <div class="config-card">
      <div class="config-head"><strong>${esc(info.name)} 需要准备一下</strong><span class="badge amber">还不能用</span></div>
      <p class="config-reason">${esc(info.reason || "")}</p>
      ${info.configure_hint ? `<p class="config-hint">${esc(info.configure_hint)}</p>` : ""}
      <p class="config-hint">点下面的按钮，我会自动处理；只有需要登录时才会打开登录页，不用填写 token 或程序路径。</p>
      <div class="actions-row tight">
        <button class="primary-btn" id="pc-prepare" type="button">${esc(buttonLabel)}</button>
      </div>
      <p class="fine-print" id="pc-status">不用填写任何配置。</p>
    </div>`;

  const button = $("#pc-prepare");
  if (button) button.addEventListener("click", () => prepareProvider(button));
}

async function prepareProvider(button) {
  const providerId = state.provider;
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "正在自动准备...";
  const status = $("#pc-status");
  if (status) status.textContent = "正在检查并准备，需要下载时可能要等一会儿...";
  try {
    const data = await api(`/api/providers/${providerId}/prepare`, {
      method: "POST",
      timeout: 180000,
    });
    state.providers = data.providers || state.providers;
    state.tools = data.tools || state.tools;
    if (data.provider) state.provider = data.provider;
    toast(data.message || "通道已准备好");
    renderProviders();
    const statusBox = $("#pc-status");
    if (statusBox && data.message) statusBox.textContent = data.message;
    if (data.poll) startProviderPolling(data.provider || providerId);
  } catch (error) {
    toast(error.message);
    if (status) status.textContent = error.hint || error.message;
    button.disabled = false;
    button.textContent = original;
  }
}

function startProviderPolling(providerId) {
  stopProviderPolling();
  const startedAt = Date.now();
  const tick = async () => {
    if (state.provider !== providerId) {
      stopProviderPolling();
      return;
    }
    try {
      const data = await api(`/api/providers/${providerId}/status`, { timeout: 15000 });
      state.providers = data.providers || state.providers;
      state.tools = data.tools || state.tools;
      renderProviders();
      const info = data.provider || providerInfo(providerId);
      if (info && info.available) {
        stopProviderPolling();
        toast(`${info.name || providerName(providerId)} 已准备好`);
        return;
      }
      const statusBox = $("#pc-status");
      if (statusBox) statusBox.textContent = "正在等你完成登录，完成后会自动继续...";
    } catch (error) {
      // 登录过程中偶尔检查失败不打断，下一轮继续。
    }
    if (Date.now() - startedAt < 180000) {
      providerPollTimer = setTimeout(tick, 3000);
    } else {
      stopProviderPolling();
      const statusBox = $("#pc-status");
      if (statusBox) statusBox.textContent = "还没检测到登录完成。完成登录后，再点一次上面的按钮即可继续。";
    }
  };
  providerPollTimer = setTimeout(tick, 2000);
}

/* ------------------------------------------------------------ 步骤切换 */
function goStep(step) {
  state.step = step;
  if (step !== 3) stopProviderPolling();
  $$(".pane").forEach((pane) => pane.classList.add("hidden"));
  $(`#pane-${step}`).classList.remove("hidden");
  $$("#stepper .step").forEach((item) => {
    const number = Number(item.dataset.step);
    item.classList.toggle("active", number === step);
    item.classList.toggle("done", number < step);
  });
  if (step === 4) renderSummary();
  if (step === 5 && state.session) renderSuccess();
}

function resetStartUI() {
  $("#start-error").classList.add("hidden");
  $("#start-log").classList.add("hidden");
  $$("#start-progress .progress-item").forEach((item) => {
    item.className = "progress-item";
  });
  $("#btn-start").disabled = false;
  $("#btn-start").textContent = "生成公网地址";
}

/* ------------------------------------------------------------ 生成地址 */
function renderSummary() {
  const service = state.selected;
  if (!service) return;
  const info = providerInfo(state.provider);
  $("#start-summary").innerHTML = `
    <div>
      <div class="s-name">${esc(service.name || `端口 ${service.port}`)}</div>
      <div class="muted">端口 ${service.port} · ${KIND_LABEL[service.kind] || "服务"}</div>
    </div>
    <span class="s-arrow">→</span>
    <div>
      <div class="s-name">${esc(providerName(state.provider))}</div>
      <div class="muted">${esc(info.title || PROVIDER_SHORT[state.provider] || "")}</div>
    </div>`;
}

async function startTunnel() {
  if (state.busy || !state.selected) return;
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  state.busy = true;
  resetStartUI();
  $("#btn-start").disabled = true;
  $("#btn-start").textContent = "正在生成...";
  markProgress("check", "done");
  markProgress("connect", "active");

  try {
    const data = await api("/api/tunnels", {
      method: "POST",
      body: JSON.stringify({ provider: state.provider, port: state.selected.port }),
    });
    state.session = data.tunnel;
    renderStartLog();
    pollSession();
  } catch (error) {
    failStart(error.message, error.hint);
  }
}

function markProgress(phase, status) {
  const item = $(`#start-progress .progress-item[data-phase="${phase}"]`);
  if (!item) return;
  item.classList.remove("active", "done", "failed");
  if (status) item.classList.add(status);
}

function pollSession() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  const tick = async () => {
    if (!state.session) return;
    try {
      const data = await api(`/api/tunnels/${state.session.id}`);
      state.session = data.tunnel;
      renderStartLog();
      if (state.session.status === "online") {
        markProgress("check", "done");
        markProgress("connect", "done");
        markProgress("address", "done");
        finishSuccess();
        return;
      }
      if (state.session.status === "failed" || state.session.status === "stopped") {
        failStart(state.session.error || "通道没有成功建立。", state.session.hint);
        return;
      }
      const elapsed = Date.now() / 1000 - Number(state.session.started_at || 0);
      markProgress("check", "done");
      markProgress("connect", elapsed > 3 ? "done" : "active");
      markProgress("address", elapsed > 3 ? "active" : "");
      if (elapsed > 95) {
        failStart("等待时间太长了。", "可以换一个渠道再试，或到专业视图查看详细日志。");
      }
    } catch (error) {
      failStart(error.message, error.hint);
    }
  };
  tick();
  state.pollTimer = setInterval(tick, 1000);
}

function renderStartLog() {
  if (!state.session) return;
  const text = (state.session.logs || []).join("\n");
  $("#start-log").textContent = text || "暂时还没有日志。";
  $("#success-log").textContent = text || "暂时还没有日志。";
}

function failStart(message, hint) {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  state.busy = false;
  $("#btn-start").disabled = false;
  $("#btn-start").textContent = "重新生成地址";
  $$("#start-progress .progress-item").forEach((item) => {
    if (item.classList.contains("active")) {
      item.classList.remove("active");
      item.classList.add("failed");
    }
  });
  $("#start-error").classList.remove("hidden");
  $("#error-title").textContent = message || "启动失败";
  $("#error-hint").textContent = hint || "可以换一个渠道试试，或打开下面的详情看看原始日志。";
}

function finishSuccess() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  state.busy = false;
  $("#btn-start").disabled = false;
  $("#btn-start").textContent = "生成公网地址";
  goStep(5);
  renderSuccess();
  refreshOverview();
}

function renderSuccess() {
  const session = state.session;
  if (!session) return;
  const url = session.public_url || "";
  $("#public-url").textContent = url || "地址还没生成";
  $("#public-url").href = url || "#";
  $("#success-log").textContent = (session.logs || []).join("\n") || "暂时还没有日志。";
  $("#success-lead").textContent = session.provider === "tailscale"
    ? "这个地址只对登录同一 Tailscale 账号的设备有效，可以发给自己的手机或另一台电脑。"
    : "链接已经可以访问，点“打开看看”就能打开。如果页面要求登录或配对，按提示完成一次即可；这是网站自己的安全设置。";
  renderSuccessMeta();
  if (state.uptimeTimer) clearInterval(state.uptimeTimer);
  state.uptimeTimer = setInterval(renderSuccessMeta, 1000);
}

function renderSuccessMeta() {
  const session = state.session;
  if (!session) return;
  const parts = [
    `渠道：${providerName(session.provider)}`,
    `端口：${session.port}`,
    `已运行：${formatUptime(session.started_at)}`,
  ];
  if (session.provider === "tailscale") {
    parts.push("范围：仅同账号设备");
  } else if (session.meta && session.meta.verified === true) {
    parts.push("状态：已从本机验证可访问");
  } else if (session.meta && session.meta.verified === false) {
    parts.push("状态：地址已生成，可能还要几秒生效");
  }
  $("#success-meta").textContent = parts.join(" · ");
}

/* ------------------------------------------------------------ 停止 / 再分享 */
async function stopShare() {
  if (!state.session) return;
  const button = $("#btn-stop-share");
  button.disabled = true;
  button.textContent = "正在停止...";
  try {
    await api(`/api/tunnels/${state.session.id}/stop`, { method: "POST" });
    toast("已停止，公网地址已经失效");
    clearSession();
    await loadServices(true);
    refreshOverview();
    goStep(2);
  } catch (error) {
    toast(`停止失败：${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = "停止分享";
  }
}

function clearSession() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  if (state.uptimeTimer) clearInterval(state.uptimeTimer);
  state.pollTimer = null;
  state.uptimeTimer = null;
  state.session = null;
  state.busy = false;
  resetStartUI();
}

/* ------------------------------------------------------------ 专业视图 */
function setView(view) {
  state.view = view;
  const pro = view === "pro";
  $("#pro").classList.toggle("hidden", !pro);
  $("#wizard").classList.toggle("hidden", pro);
  if (pro) {
    loadServices(false);
    loadProTunnels();
    loadEvents();
    startAutoRefresh();
  } else {
    stopAutoRefresh();
  }
}

function startAutoRefresh() {
  stopAutoRefresh();
  const seconds = Math.max(3, Number(state.config.refresh_seconds) || 5);
  state.autoTimer = setInterval(() => {
    if (state.view !== "pro") return;
    if (state.proTab === "services") loadServices(false);
    if (state.proTab === "tunnels") loadProTunnels();
  }, seconds * 1000);
}

function stopAutoRefresh() {
  if (state.autoTimer) clearInterval(state.autoTimer);
  state.autoTimer = null;
}

function renderServicesTable() {
  const body = $("#services-body");
  const rows = state.allServices.filter((item) => state.includeAll || !item.hidden);
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="6" class="muted">没有符合条件的端口。</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((service) => {
    const local = service.local_url
      ? `<a class="mono" href="${esc(service.local_url)}" target="_blank" rel="noopener">${esc(service.local_url)}</a>`
      : `<span class="muted">非网页服务</span>`;
    const lan = service.lan_url ? `<div class="muted mono">${esc(service.lan_url)}</div>` : "";
    const type = service.is_web ? `<span class="badge">${KIND_LABEL[service.kind] || "服务"}</span>` : `<span class="badge gray">非网页</span>`;
    const ignored = service.ignored ? ` <span class="badge amber">已忽略</span>` : "";
    const shareDisabled = service.no_expose || !service.is_web;
    const shareTitle = service.no_expose ? "这是工具自身端口，为了安全不对外分享" : (service.is_web ? "分享到公网" : "非网页服务不能分享");
    return `
      <tr>
        <td class="mono">${service.port}</td>
        <td>${esc(service.name)}${ignored}<div class="muted">${esc(service.framework || "")}</div></td>
        <td>${type}</td>
        <td>${esc(service.process || "")}<div class="muted">PID ${service.pid || "-"}</div></td>
        <td>${local}${lan}</td>
        <td>
          <div class="op-btns">
            <button class="mini-btn" data-action="open" data-url="${esc(service.local_url || "")}" ${service.is_web ? "" : "disabled"}>打开</button>
            <button class="mini-btn" data-action="share" data-port="${service.port}" ${shareDisabled ? "disabled" : ""} title="${esc(shareTitle)}">分享</button>
            <button class="mini-btn ${service.ignored ? "" : "danger"}" data-action="ignore" data-port="${service.port}" data-ignored="${service.ignored ? "1" : "0"}">${service.ignored ? "恢复" : "忽略"}</button>
          </div>
        </td>
      </tr>`;
  }).join("");
}

async function loadProTunnels() {
  try {
    const data = await api("/api/tunnels");
    state.proTunnels = data.tunnels || [];
    state.existing = data.existing || [];
    renderTunnels();
    renderExisting(state.existing);
  } catch (error) {
    $("#tunnels-list").innerHTML = `<div class="empty-state"><strong>读取通道失败</strong><p>${esc(error.message)}</p></div>`;
  }
}

function renderTunnels() {
  const list = $("#tunnels-list");
  if (!state.proTunnels.length) {
    list.innerHTML = `<div class="empty-state"><strong>现在没有正在运行的通道</strong><p>回到向导模式，选一个服务就能生成公网地址。</p></div>`;
    return;
  }
  list.innerHTML = state.proTunnels.map((tunnel) => {
    const online = tunnel.status === "online";
    const url = tunnel.public_url || "";
    const logs = (tunnel.logs || []).slice(-80).join("\n") || "暂时还没有日志。";
    return `
      <div class="tunnel-card">
        <div class="tunnel-top">
          <div>
            <div class="tunnel-title">${esc(providerName(tunnel.provider))} · 端口 ${tunnel.port}</div>
            <div class="tunnel-meta">已运行 ${formatUptime(tunnel.started_at)} · PID ${tunnel.pid || "-"}</div>
          </div>
          <span class="badge ${online ? "green" : (tunnel.status === "failed" ? "red" : "blue")}">${esc(STATUS_LABEL[tunnel.status] || tunnel.status)}</span>
        </div>
        ${url ? `<div class="tunnel-url"><a href="${esc(url)}" target="_blank" rel="noopener">${esc(url)}</a></div>` : ""}
        ${tunnel.error ? `<div class="p-reason">${esc(tunnel.error)}${tunnel.hint ? " · " + esc(tunnel.hint) : ""}</div>` : ""}
        <div class="tunnel-actions">
          ${url ? `<button class="mini-btn" data-tunnel-action="copy" data-url="${esc(url)}">复制地址</button>
          <button class="mini-btn" data-tunnel-action="open" data-url="${esc(url)}">打开</button>` : ""}
          <button class="mini-btn danger" data-tunnel-action="stop" data-id="${esc(tunnel.id)}">停止</button>
        </div>
        <details class="log-details">
          <summary class="text-btn">查看日志</summary>
          <pre class="log">${esc(logs)}</pre>
        </details>
      </div>`;
  }).join("");
}

function renderExisting(items) {
  const list = $("#existing-list");
  if (!list) return;
  if (!items || !items.length) {
    list.innerHTML = `<div class="empty-state"><strong>没有读到旧配置</strong><p>如果之前在 cpolar 或 Cloudflare 里配置过通道，这里会自动显示，但不会去改动它们。</p></div>`;
    return;
  }
  list.innerHTML = items.map((item) => `
    <div class="existing-card">
      <div>
        <div class="e-name">${esc(item.name)}</div>
        <div class="e-target">${esc(item.target || "目标未识别")} ${item.proto ? " · " + esc(item.proto) : ""}</div>
      </div>
      <div>
        <span class="badge">${esc(providerName(item.provider))}</span>
        <span class="badge gray">只读</span>
      </div>
    </div>`).join("");
}

async function loadEvents() {
  try {
    const data = await api("/api/events?limit=60");
    const events = data.events || [];
    $("#events-list").innerHTML = events.length
      ? events.slice().reverse().map((event) => `
        <div class="event-row">
          <span class="e-time">${esc(event.time || "")}</span>
          <span class="e-kind">${esc(event.kind || "")}</span>
          <span class="e-msg">${esc(event.message || "")}</span>
        </div>`).join("")
      : `<div class="empty-state"><strong>还没有操作记录</strong><p>启动或停止通道后，这里会留下记录。</p></div>`;
  } catch (error) {
    $("#events-list").innerHTML = `<div class="empty-state"><strong>读取事件失败</strong><p>${esc(error.message)}</p></div>`;
  }
}

/* ------------------------------------------------------------ 配置 */
async function loadConfig() {
  try {
    const data = await api("/api/config");
    state.config = data.config || {};
    state.tools = data.tools || {};
    state.providers = data.providers || state.providers;
    $("#cfg-provider").value = state.config.default_provider || "cpolar";
    $("#cfg-refresh").value = state.config.refresh_seconds || 5;
    $("#cfg-port").value = state.config.port || 8300;
    $("#data-dir").textContent = data.data_dir ? `数据目录：${data.data_dir}` : "";
    renderConfigTools(state.tools);
  } catch (error) {
    toast(`读取配置失败：${error.message}`);
  }
}

function renderConfigTools(tools) {
  const box = $("#tool-status");
  if (!box) return;
  const items = [
    ["cpolar", tools.cpolar],
    ["tailscale", tools.tailscale],
  ];
  box.innerHTML = items.map(([name, info]) => {
    info = info || {};
    let text = "未找到";
    if (info.found) {
      text = info.logged_in ? "已找到 · 已登录" : "已找到 · 未登录";
      if (info.version) text += ` · ${info.version}`;
    } else if (name === "ngrok" || name === "frp") {
      text = "未配置";
    }
    return `<div class="tool-chip"><strong>${esc(name)}</strong><span>${esc(text)}</span></div>`;
  }).join("");
}

async function saveConfig() {
  const hint = $("#config-hint");
  hint.textContent = "正在保存...";
  hint.classList.remove("error");
  try {
    const payload = {
      default_provider: $("#cfg-provider").value,
      refresh_seconds: Number($("#cfg-refresh").value),
      port: Number($("#cfg-port").value),
    };
    const data = await api("/api/config", { method: "PUT", body: JSON.stringify(payload) });
    state.config = data.config || state.config;
    hint.textContent = "已保存。修改管理台端口需要重启后生效。";
    toast("配置已保存");
    startAutoRefresh();
  } catch (error) {
    hint.textContent = error.message;
    hint.classList.add("error");
  }
}

async function testTools() {
  const hint = $("#config-hint");
  hint.textContent = "正在重新检查...";
  hint.classList.remove("error");
  try {
    const data = await api("/api/config/test", { method: "POST" });
    state.tools = data.tools || {};
    state.providers = data.providers || state.providers;
    renderConfigTools(state.tools);
    renderProviders();
    hint.textContent = "检查完成。";
  } catch (error) {
    hint.textContent = error.message;
    hint.classList.add("error");
  }
}

/* ------------------------------------------------------------ 新手引导 */
function showOnboard(slide) {
  state.onboardSlide = slide || 1;
  renderOnboard();
  $("#onboard").classList.remove("hidden");
}

function renderOnboard() {
  $$("#onboard .onboard-slide").forEach((item) => {
    item.classList.toggle("hidden", Number(item.dataset.slide) !== state.onboardSlide);
  });
  $$("#onboard-dots span").forEach((dot, index) => {
    dot.classList.toggle("active", index === state.onboardSlide - 1);
  });
  $("#btn-onboard-next").textContent = state.onboardSlide >= 3 ? "开始使用" : "下一步";
}

function closeOnboard() {
  $("#onboard").classList.add("hidden");
  localStorage.setItem("webhub.onboarded", "1");
  api("/api/config", { method: "PUT", body: JSON.stringify({ first_run: false }) }).catch(() => {});
}

/* ------------------------------------------------------------ 事件绑定 */
function bindEvents() {
  $("#btn-guide").addEventListener("click", () => showOnboard(1));
  $("#btn-onboard-close").addEventListener("click", closeOnboard);
  $("#btn-onboard-skip").addEventListener("click", closeOnboard);
  $("#btn-onboard-next").addEventListener("click", () => {
    if (state.onboardSlide >= 3) {
      closeOnboard();
      return;
    }
    state.onboardSlide += 1;
    renderOnboard();
  });

  $("#view-switch").addEventListener("change", (event) => {
    setView(event.target.checked ? "pro" : "wizard");
  });

  $("#btn-rescan").addEventListener("click", () => loadServices(true));
  $("#btn-step1-next").addEventListener("click", () => goStep(2));
  $("#btn-step2-next").addEventListener("click", () => goStep(3));
  $("#btn-step3-next").addEventListener("click", () => {
    resetStartUI();
    goStep(4);
  });
  $$("[data-goto]").forEach((button) => {
    button.addEventListener("click", () => goStep(Number(button.dataset.goto)));
  });

  $("#btn-manual").addEventListener("click", () => {
    $("#manual-box").classList.toggle("hidden");
    $("#manual-port").focus();
  });
  $("#btn-manual-use").addEventListener("click", useManualPort);
  $("#manual-port").addEventListener("keydown", (event) => {
    if (event.key === "Enter") useManualPort();
  });

  $("#service-grid").addEventListener("click", (event) => {
    const card = event.target.closest(".service-card");
    if (!card) return;
    const service = state.services.find((item) => String(item.port) === card.dataset.port);
    if (service) selectService(service);
  });

  $("#provider-grid").addEventListener("click", (event) => {
    const card = event.target.closest(".provider-card");
    if (!card) return;
    selectProvider(card.dataset.provider);
  });

  $("#btn-start").addEventListener("click", startTunnel);
  $("#btn-switch-provider").addEventListener("click", () => goStep(3));
  $("#btn-toggle-log").addEventListener("click", () => $("#start-log").classList.toggle("hidden"));

  $("#btn-copy").addEventListener("click", () => copyText(state.session && state.session.public_url));
  $("#btn-open").addEventListener("click", () => {
    if (state.session && state.session.public_url) window.open(state.session.public_url, "_blank", "noopener");
  });
  $("#btn-stop-share").addEventListener("click", stopShare);
  $("#btn-again").addEventListener("click", () => {
    toast("原来的通道还在运行，可在专业视图里查看");
    clearSession();
    goStep(2);
    loadServices(false);
  });
  $("#btn-success-log").addEventListener("click", () => $("#success-log").classList.toggle("hidden"));

  $("#btn-pro-refresh").addEventListener("click", () => {
    loadServices(true);
    loadProTunnels();
    loadEvents();
    toast("数据已刷新");
  });

  $("#pro-tabs").addEventListener("click", (event) => {
    const tab = event.target.closest(".tab");
    if (!tab) return;
    state.proTab = tab.dataset.tab;
    $$("#pro-tabs .tab").forEach((item) => item.classList.toggle("active", item === tab));
    $$("#pro .tab-pane").forEach((pane) => pane.classList.add("hidden"));
    $(`#tab-${state.proTab}`).classList.remove("hidden");
    if (state.proTab === "services") loadServices(false);
    if (state.proTab === "tunnels") loadProTunnels();
    if (state.proTab === "existing") loadProTunnels();
    if (state.proTab === "config") loadConfig();
    if (state.proTab === "events") loadEvents();
  });

  $("#show-all-ports").addEventListener("change", (event) => {
    state.includeAll = event.target.checked;
    renderServicesTable();
  });

  $("#services-body").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "open") {
      if (button.dataset.url) window.open(button.dataset.url, "_blank", "noopener");
      return;
    }
    if (action === "share") {
      shareFromPro(Number(button.dataset.port));
      return;
    }
    if (action === "ignore") {
      toggleIgnore(Number(button.dataset.port), button.dataset.ignored !== "1");
    }
  });

  $("#tunnels-list").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-tunnel-action]");
    if (!button) return;
    const action = button.dataset.tunnelAction;
    if (action === "copy") copyText(button.dataset.url);
    if (action === "open") window.open(button.dataset.url, "_blank", "noopener");
    if (action === "stop") {
      button.disabled = true;
      try {
        await api(`/api/tunnels/${button.dataset.id}/stop`, { method: "POST" });
        toast("通道已停止");
        loadProTunnels();
        refreshOverview();
      } catch (error) {
        toast(`停止失败：${error.message}`);
        button.disabled = false;
      }
    }
  });

  $("#btn-save-config").addEventListener("click", saveConfig);
  $("#btn-test-tools").addEventListener("click", testTools);
}

function useManualPort() {
  const value = Number($("#manual-port").value);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    $("#manual-hint").textContent = "请填写 1 到 65535 之间的端口号。";
    $("#manual-hint").classList.add("error");
    return;
  }
  $("#manual-hint").classList.remove("error");
  state.selected = { port: value, name: `端口 ${value} 上的服务`, kind: "unknown", manual: true };
  $("#btn-step2-next").disabled = false;
  goStep(3);
}

function shareFromPro(port) {
  const service = state.allServices.find((item) => item.port === port);
  if (!service) return;
  state.selected = service;
  resetStartUI();
  $("#view-switch").checked = false;
  setView("wizard");
  goStep(4);
}

async function toggleIgnore(port, ignored) {
  try {
    await api("/api/config/ignore", { method: "POST", body: JSON.stringify({ port, ignored }) });
    toast(ignored ? "已忽略这个端口" : "已恢复显示");
    await loadServices(true);
  } catch (error) {
    toast(`操作失败：${error.message}`);
  }
}

async function copyText(text) {
  if (!text) {
    toast("还没有可复制的地址");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    toast("链接已复制");
  } catch (error) {
    const input = document.createElement("textarea");
    input.value = text;
    document.body.appendChild(input);
    input.select();
    document.execCommand("copy");
    document.body.removeChild(input);
    toast("链接已复制");
  }
}

async function refreshOverview() {
  try {
    const overview = await api("/api/overview");
    applyOverview(overview);
    renderExisting(overview.existing || []);
  } catch (error) {
    /* 概览刷新失败不打断主流程 */
  }
}
