const state = {
  latest: 0,
  status: null,
  messages: [],
  memories: { short: [], semantic: [], hub: null },
  attachments: [],
  voiceDraft: "",
  activeConfirm: null,
  selectedPersona: null,
  personaOriginal: null,
  connectionLost: false,
  avatar: { speaking: false, userSpeaking: false, completedAt: 0, failedAt: 0, latestAssistantText: "", speech: { id: null, text: "" }, speechTexts: new Map(), lastActivityAt: Date.now() },
  wake: null,
  agentJobs: {},
  agentHistory: [],
  agentPrompts: null,
  confirmHistory: [],
  remoteHosts: [],
  orchestration: null,
  jobLines: {},
  catalogs: {},
  catalogVersion: null,
  selectedAgentJobId: null,
  selectedMemory: null,
  sending: false,
  paletteIndex: 0,
  paletteOpener: null,
  setupStep: 0,
  providers: null,
  providerModelBrowserQuery: "",
};

const $ = (id) => document.getElementById(id);
const conversation = window.RapConversation.createStore();
const conversationView = window.RapConversation.createView({
  store: conversation, log: $("chatLog"), newMessages: $("newMessagesBtn"), live: $("conversationLive"), activity: $("workingNow"),
  inspect: (jobId) => {
    state.selectedAgentJobId = jobId;
    document.querySelector('[data-view="agents"]')?.click();
    renderAgentDetail();
    ensureJobLines(jobId);
  },
  decide: (action, token) => post(action, { token }),
  cancel: (jobId) => post("cancel_agent", { job_id: jobId }),
});
const uiShell = window.RapUiShell;
const ACTIVE_AGENT_STATUSES = new Set(["running", "waiting", "blocked"]);

function fmtSeconds(value) {
  return typeof value === "number" ? `${value.toFixed(2)}s` : "--";
}

function fmtClock(value) {
  const timestamp = Date.parse(value || "");
  return Number.isNaN(timestamp) ? "" : new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function compactText(value, fallback = "") {
  const text = String(value || fallback).replace(/\s+/g, " ").trim();
  return text.length > 150 ? `${text.slice(0, 147)}...` : text;
}

function agentIsActive(job) {
  return ACTIVE_AGENT_STATUSES.has(job?.status);
}

function agentStatusTone(status) {
  if (status === "done") return "status-success";
  if (["failed", "cancelled", "timeout"].includes(status)) return "status-error";
  if (ACTIVE_AGENT_STATUSES.has(status)) return "status-warning";
  return "";
}

function describeAgentMove(event) {
  if (event.event === "started") return compactText(event.action || event.task, "Started task");
  if (event.event === "output") return compactText(event.line, "Received output");
  if (event.event === "finished") return compactText(event.result || event.summary, "Finished");
  return compactText(event.action || event.last_completed_step || event.state || event.event, "Updated status");
}

function moveFromEvent(event) {
  const text = describeAgentMove(event);
  if (!text) return null;
  return {
    at: event.finished_at || event.started_at || new Date().toISOString(),
    event: event.event || "update",
    status: event.status || "",
    text,
    tool: event.tool || "",
    step: event.step || "",
    step_total: event.step_total || "",
  };
}

function fallbackAgentMoves(job) {
  const moves = [];
  if (job.started_at) moves.push({ at: job.started_at, event: "started", status: job.status, text: "Started task" });
  if (job.action || job.tool || job.step) {
    const step = job.step ? `Step ${job.step}${job.step_total ? `/${job.step_total}` : ""}` : "";
    moves.push({
      at: job.finished_at || job.started_at || "",
      event: agentIsActive(job) ? "progress" : "status",
      status: job.status,
      text: compactText([step, job.tool, job.action].filter(Boolean).join(" · "), job.state || "Updated status"),
      tool: job.tool || "",
      step: job.step || "",
      step_total: job.step_total || "",
    });
  }
  if (job.last_completed_step) {
    moves.push({ at: job.finished_at || job.started_at || "", event: "completed", status: job.status, text: compactText(job.last_completed_step) });
  }
  if (job.finished_at || job.result || job.summary) {
    moves.push({ at: job.finished_at || "", event: "finished", status: job.status, text: compactText(job.result || job.summary, "Finished") });
  }
  return moves;
}

function setPillTone(id, tone) {
  const pill = $(id)?.closest(".status-pill");
  if (!pill) return;
  pill.classList.remove("status-success", "status-warning", "status-error");
  if (tone) pill.classList.add(tone);
}

function healthTone(health) {
  if (health?.ok) return "status-success";
  return /check|start/i.test(health?.label || "") ? "status-warning" : "status-error";
}

function vramTone(percent) {
  if (percent >= 95) return "status-error";
  if (percent >= 85) return "status-warning";
  return "status-success";
}

function wakeLabel(phase) {
  return {
    idle: "Wake word idle",
    loading_detector: "Loading detector",
    waiting_for_wake_word: "Listening for wake word",
    wake_word_detected: "Wake word detected",
    listening_for_command: "Listening for command",
    transcribing: "Transcribing",
    agent_responding: "Agent responding",
    follow_up_window: "Follow-up window",
    returning_to_passive: "Returning to wake-word mode",
    passive: "Listening for wake word",
    error: "Wake word error",
  }[phase] || "Wake word idle";
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Session-Token": window.__CSRF_TOKEN__ || "",
    },
    body: JSON.stringify(payload),
  });
  let data;
  try {
    data = await response.json();
  } catch (_error) {
    throw new Error(`RAP returned HTTP ${response.status} without JSON.`);
  }
  if (!response.ok) throw new Error(data.error || `RAP returned HTTP ${response.status}.`);
  return data;
}

async function post(action, payload = {}) {
  const data = await postJson("/api/action", { action, ...payload });
  if (data.status) {
    // Same merge as the poll: an action response carries live state only, so
    // assigning it raw would drop the cached catalogs the UI renders from.
    state.status = mergeCatalogs(data.status);
    await refreshCatalogsIfStale();
    renderStatus();
  }
  if (data.providers) {
    state.providers = data.providers;
    renderProviders();
  }
  return data;
}

// -- Task 9: unified conversation-hub transcript and controls ---------------

let historyView = null;

function ensureHistoryPanel() {
  if (historyView || !window.RapConversation) return historyView;
  const workbench = document.querySelector(".conversation-workbench");
  if (!workbench) return null;
  const panel = document.createElement("details");
  panel.id = "conversationHistoryPanel";
  panel.className = "conversation-history-panel";
  panel.append(Object.assign(document.createElement("summary"), { textContent: "Full conversation history & channels" }));
  const controls = document.createElement("div");
  controls.className = "history-controls";
  const select = document.createElement("select");
  select.id = "conversationChannelFilter";
  select.setAttribute("aria-label", "Filter conversation history by channel");
  const search = document.createElement("input");
  search.id = "conversationHistorySearch";
  search.type = "search";
  search.placeholder = "Search conversation history";
  search.setAttribute("aria-label", "Search conversation history");
  controls.append(select, search);
  const actions = document.createElement("div");
  actions.id = "conversationChannelActions";
  actions.className = "history-channel-actions-row";
  const list = document.createElement("div");
  list.id = "conversationHistoryList";
  list.className = "history-list";
  panel.append(controls, actions, list);
  workbench.append(panel);

  historyView = window.RapConversation.createHistoryView({
    list,
    channelSelect: select,
    search,
    actions,
    onAction: runConversationControl,
    onMemoryClick: openHubMemory,
  });
  select.addEventListener("change", refreshConversationHistory);
  let searchTimer = null;
  search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(refreshConversationHistory, 250);
  });
  return historyView;
}

async function refreshConversationChannels() {
  const view = ensureHistoryPanel();
  if (!view) return;
  try {
    const response = await fetch("/api/conversation-channels");
    if (!response.ok) return;
    const data = await response.json();
    view.setChannels(data.channels || []);
  } catch (_error) {
    // Best-effort: the live activity feed above still works without this.
  }
}

async function refreshConversationHistory() {
  const view = ensureHistoryPanel();
  if (!view) return;
  try {
    const params = new URLSearchParams();
    if (view.channelId) params.set("channel_id", view.channelId);
    if (view.query) params.set("query", view.query);
    const response = await fetch(`/api/conversation-history?${params}`);
    if (!response.ok) return;
    const data = await response.json();
    view.render(data.entries || []);
  } catch (_error) {
    // Best-effort: the live activity feed above still works without this.
  }
}

async function postConversationControl(action, payload = {}) {
  return postJson("/api/conversation-control", { action, ...payload });
}

async function runConversationControl(action, channelId) {
  if (action === "session_reset" && !confirm("Reset this agent's physical session? The conversation history is kept.")) {
    return;
  }
  try {
    await postConversationControl(action, { channel_id: channelId });
    await Promise.all([refreshConversationChannels(), refreshConversationHistory()]);
  } catch (error) {
    $("conversationLive").textContent = error.message;
  }
}

async function openHubMemory(memoryId) {
  document.querySelector('[data-view="memory"]')?.click();
  try {
    const response = await fetch(`/api/conversation-memory?memory_id=${encodeURIComponent(memoryId)}`);
    if (!response.ok) return;
    const memory = await response.json();
    state.memories.hub = memory;
    state.selectedMemory = { ...memory, source: "hub" };
    renderMemory();
  } catch (_error) {
    // Best-effort: the memory tab still opens even if this fetch fails.
  }
}

async function forgetHubMemory(memoryId) {
  if (!confirm("Forget this fact? This clears its whole correction history, including any earlier corrected values.")) {
    return;
  }
  try {
    const result = await postConversationControl("forget_memory", { memory_id: memoryId });
    state.memories.hub = result.memory;
    state.selectedMemory = { ...result.memory, source: "hub" };
    renderMemory();
  } catch (error) {
    $("conversationLive").textContent = error.message;
  }
}

function renderInputControlState(view) {
  for (const id of ["muteBtn", "modeBtn", "pttBtn", "settingsMuteBtn", "settingsVoiceModeSelect"]) {
    const control = $(id);
    if (control) control.disabled = view.disabled;
  }
  const notice = $("inputControlStatus");
  if (!notice) return;
  notice.hidden = view.hidden;
  notice.className = `input-control-status ${view.tone || ""}`.trim();
  notice.textContent = view.text;
  $("muteBtn")?.setAttribute("aria-busy", String(Boolean(view.disabled)));
  $("modeBtn")?.setAttribute("aria-busy", String(Boolean(view.disabled)));
}

const pttControl = uiShell.createMomentaryControl((active) => {
  $("pttBtn").classList.toggle("active", active);
  $("pttBtn").setAttribute("aria-pressed", String(active));
  if (!state.connectionLost) post("ptt", { active });
});

const inputControls = window.RapInputControls.createInputControlCoordinator({
  request: post,
  getStatus: () => state.status,
  setStatus: (value) => { state.status = value; },
  getConnectionLost: () => state.connectionLost,
  setConnectionLost: (value) => { state.connectionLost = value; },
  render: renderInputControlState,
});

// Personas, models, voices and TTS options are 96% of what the status payload
// used to carry, and they change only when the operator changes them. The poll
// carries a version instead; these keep the cached copy attached to
// state.status so every render path stays exactly as it was.
function mergeCatalogs(status) {
  if (!status) return status;
  return { ...state.catalogs, ...status };
}

async function refreshCatalogsIfStale() {
  const version = state.status?.catalogVersion;
  if (version === undefined || version === state.catalogVersion) return;
  const response = await fetch("/api/catalogs");
  if (!response.ok) return;
  const data = await response.json();
  state.catalogVersion = data.version;
  state.catalogs = {
    personas: data.personas,
    models: data.models,
    voices: data.voices,
    tts: data.tts,
  };
  state.status = { ...state.catalogs, ...state.status };
}

// -- Phase C0: model providers and role assignment --------------------------

const PROVIDER_ROLES = ["butler", "intent", "orchestration", "narration"];
const PROVIDER_ROLE_LABELS = { butler: "Butler", intent: "Intent", orchestration: "Orchestration", narration: "Narration" };

async function refreshProviders() {
  try {
    const response = await fetch("/api/providers");
    if (!response.ok) return;
    state.providers = await response.json();
    renderProviders();
  } catch (_error) {
    // Best-effort: the rest of settings still works without this.
  }
}

function providerById(providerId) {
  return (state.providers?.providers || []).find((provider) => provider.id === providerId) || null;
}

function lastTestBadge(results) {
  if (!results || !results.length) return { dot: "status-warning", text: "not tested" };
  const last = results[results.length - 1];
  return { dot: last.ok ? "status-success" : "status-error", text: `${last.stage}: ${last.ok ? "ok" : (last.detail || "failed")}` };
}

function renderProviders() {
  const data = state.providers;
  if (!data) return;
  $("providerEnvImportBanner").hidden = !data.envImportAvailable;
  renderProviderPresetOptions(data.presets || {});
  renderProvidersList(data);
  renderModelBrowser(data);
  renderRoleAssignment(data);
}

function renderProviderPresetOptions(presets) {
  const select = $("providerPresetSelect");
  if (!select) return;
  const previous = select.value;
  select.replaceChildren(...Object.values(presets).map((preset) => {
    const option = document.createElement("option");
    option.value = preset.id;
    option.textContent = preset.verified === false ? `${preset.label} (unverified)` : preset.label;
    return option;
  }));
  if (previous && presets[previous]) select.value = previous;
}

function renderProvidersList(data) {
  const container = $("providersList");
  if (!container) return;
  const providers = data.providers || [];
  if (!providers.length) {
    container.innerHTML = '<p class="muted">No providers yet. Add one below.</p>';
    return;
  }
  container.replaceChildren(...providers.map((provider) => {
    const catalog = (data.catalogs || {})[provider.id] || { count: 0 };
    const badge = lastTestBadge((data.providerTests || {})[provider.id]);
    const card = document.createElement("article");
    card.className = "provider-card";
    card.innerHTML = `
      <header><strong>${escapeHtml(provider.label)}</strong><span class="muted">${escapeHtml(provider.preset)}</span></header>
      <p class="provider-base-url muted">${escapeHtml(provider.base_url)}</p>
      <p class="provider-meta"><span class="presence-dot ${badge.dot}"></span> ${escapeHtml(badge.text)} · ${catalog.count} model(s) · key ${provider.hasKey ? escapeHtml(provider.keyMasked) : "none"}${provider.enabled ? "" : " · disabled"}</p>
      <div class="provider-card-actions">
        <button class="button quiet" type="button" data-provider-action="test" data-provider-id="${provider.id}">Test</button>
        <button class="button quiet" type="button" data-provider-action="refresh" data-provider-id="${provider.id}">Refresh models</button>
        <button class="button quiet" type="button" data-provider-action="edit" data-provider-id="${provider.id}">Edit</button>
        <button class="button destructive" type="button" data-provider-action="delete" data-provider-id="${provider.id}">Delete</button>
      </div>`;
    return card;
  }));
}

function beginEditProvider(providerId) {
  const provider = providerById(providerId);
  if (!provider) return;
  const form = $("providerForm");
  form.dataset.editingId = providerId;
  $("providerPresetSelect").value = provider.preset;
  $("providerLabelInput").value = provider.label;
  $("providerBaseUrlInput").value = provider.base_url;
  $("providerApiKeyInput").value = "";
  $("providerEnabledCheckbox").checked = provider.enabled;
  $("providerCancelEditBtn").hidden = false;
  $("providerSaveBtn").textContent = "Save changes";
}

function cancelEditProvider() {
  const form = $("providerForm");
  form.dataset.editingId = "";
  form.reset();
  $("providerCancelEditBtn").hidden = true;
  $("providerSaveBtn").textContent = "Save & test";
}

async function submitProviderForm(event) {
  event.preventDefault();
  const form = $("providerForm");
  const editingId = form.dataset.editingId || "";
  const payload = {
    id: editingId,
    preset: $("providerPresetSelect").value,
    label: $("providerLabelInput").value.trim(),
    base_url: $("providerBaseUrlInput").value.trim(),
    api_key: $("providerApiKeyInput").value,
    enabled: $("providerEnabledCheckbox").checked,
  };
  const notice = $("providersNotice");
  try {
    const result = await post("provider_save", payload);
    notice.hidden = false;
    if (!result.ok) {
      notice.className = "persona-notice status-error";
      notice.textContent = result.error || "Could not save this provider.";
      return;
    }
    notice.className = "persona-notice";
    notice.textContent = result.message || "Saved.";
    cancelEditProvider();
    if (!editingId && result.id) await post("provider_test", { id: result.id });
  } catch (error) {
    notice.hidden = false;
    notice.className = "persona-notice status-error";
    notice.textContent = error.message;
  }
}

async function handleProviderCardAction(event) {
  const button = event.target.closest("[data-provider-action]");
  if (!button) return;
  const providerId = button.dataset.providerId;
  const action = button.dataset.providerAction;
  if (action === "edit") return beginEditProvider(providerId);
  if (action === "delete") {
    const provider = providerById(providerId);
    if (!confirm(`Delete ${provider ? provider.label : providerId}? This also removes its stored key.`)) return;
    const result = await post("provider_delete", { id: providerId });
    if (!result.ok) alert(result.error || "Could not delete this provider.");
    return;
  }
  if (action === "test") return post("provider_test", { id: providerId });
  if (action === "refresh") return post("provider_refresh_models", { id: providerId });
}

function renderModelBrowser(data) {
  const select = $("modelBrowserProviderSelect");
  if (!select) return;
  const providers = data.providers || [];
  const previous = select.value;
  select.replaceChildren(...providers.map((provider) => {
    const option = document.createElement("option");
    option.value = provider.id;
    option.textContent = provider.label;
    return option;
  }));
  if (previous && providers.some((provider) => provider.id === previous)) select.value = previous;
  renderModelBrowserList(data);
}

function renderModelBrowserList(data) {
  const container = $("modelBrowserList");
  if (!container) return;
  const providerId = $("modelBrowserProviderSelect")?.value;
  const catalog = (data.catalogs || {})[providerId];
  const rows = catalog?.models || [];
  const query = state.providerModelBrowserQuery.toLowerCase();
  const filtered = rows.filter((model) => model.toLowerCase().includes(query));
  if (!providerId) {
    container.innerHTML = '<p class="muted">Add a provider to browse its models.</p>';
    return;
  }
  if (!catalog || !catalog.count) {
    container.innerHTML = '<p class="muted">No cached models. Use Refresh models on the provider card, or enter a model ID manually below.</p>';
  } else if (!filtered.length) {
    container.innerHTML = '<p class="muted">No models match that search.</p>';
  } else {
    container.replaceChildren(...filtered.slice(0, 200).map((model) => {
      const tests = (data.modelTests || {})[providerId]?.[model];
      const badge = lastTestBadge(tests);
      const row = document.createElement("div");
      row.className = "model-browser-row";
      row.innerHTML = `<span class="model-id">${escapeHtml(model)}</span><span class="presence-dot ${badge.dot}"></span><span class="muted">${escapeHtml(badge.text)}</span><button class="button quiet" type="button" data-model-test-provider="${providerId}" data-model-test-model="${escapeHtml(model)}">Test</button>`;
      return row;
    }));
  }
}

function renderRoleAssignment(data) {
  const container = $("roleAssignmentList");
  if (!container) return;
  container.replaceChildren(...PROVIDER_ROLES.map((role) => {
    const chain = (data.roles || {})[role] || [];
    const row = document.createElement("div");
    row.className = "role-assignment-row";
    const chips = chain.map((entry, index) => {
      const label = `${providerById(entry.provider_id)?.label || entry.provider_id}: ${entry.model}`;
      const earlier = index > 0 ? `<button type="button" class="icon-button" data-role="${role}" data-move-index="${index}" data-move-by="-1" aria-label="Try ${escapeHtml(label)} earlier">&lsaquo;</button>` : "";
      const later = index < chain.length - 1 ? `<button type="button" class="icon-button" data-role="${role}" data-move-index="${index}" data-move-by="1" aria-label="Try ${escapeHtml(label)} later">&rsaquo;</button>` : "";
      return `<span class="role-chain-chip">${earlier}<span>${index + 1}. ${escapeHtml(label)}</span>${later}<button type="button" class="icon-button" data-role="${role}" data-remove-index="${index}" aria-label="Remove ${escapeHtml(label)}">&times;</button></span>`;
    }).join("");
    const answered = (data.lastAnswers || {})[role];
    const answeredLine = answered ? `<small class="muted role-last-answer">Last answered by ${escapeHtml(answered.label)} (${escapeHtml(answered.model)}) at ${escapeHtml(fmtClock(answered.at))}</small>` : "";
    row.innerHTML = `<strong>${PROVIDER_ROLE_LABELS[role]}</strong>${answeredLine}<div class="role-chain-chips">${chips || '<span class="muted">Unassigned -- falls back to the local model.</span>'}</div>
      <div class="role-chain-add"><select data-role-add-provider="${role}"></select><input type="text" placeholder="model id" data-role-add-model="${role}" /><button class="button quiet" type="button" data-role-add-btn="${role}">Add</button></div>`;
    const providerSelect = row.querySelector(`[data-role-add-provider="${role}"]`);
    providerSelect.replaceChildren(...(data.providers || []).filter((p) => p.enabled).map((provider) => {
      const option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label;
      return option;
    }));
    return row;
  }));
}

async function addRoleChainEntry(role) {
  const container = $("roleAssignmentList");
  const providerSelect = container.querySelector(`[data-role-add-provider="${role}"]`);
  const modelInput = container.querySelector(`[data-role-add-model="${role}"]`);
  const model = modelInput.value.trim();
  if (!providerSelect.value || !model) return;
  const existing = ((state.providers?.roles || {})[role] || []).map((entry) => ({ provider_id: entry.provider_id, model: entry.model }));
  existing.push({ provider_id: providerSelect.value, model });
  const result = await post("role_assign", { role, chain: existing });
  if (!result.ok) alert(result.error || "Could not update this role.");
}

async function moveRoleChainEntry(role, index, by) {
  const existing = ((state.providers?.roles || {})[role] || []).map((entry) => ({ provider_id: entry.provider_id, model: entry.model }));
  const target = index + by;
  if (target < 0 || target >= existing.length) return;
  [existing[index], existing[target]] = [existing[target], existing[index]];
  const result = await post("role_assign", { role, chain: existing });
  if (!result.ok) alert(result.error || "Could not reorder this role.");
}

async function removeRoleChainEntry(role, index) {
  const existing = ((state.providers?.roles || {})[role] || []).map((entry) => ({ provider_id: entry.provider_id, model: entry.model }));
  existing.splice(index, 1);
  const result = await post("role_assign", { role, chain: existing });
  if (!result.ok) alert(result.error || "Could not update this role.");
}

function bindProviderSettings() {
  $("providerForm")?.addEventListener("submit", submitProviderForm);
  $("providerCancelEditBtn")?.addEventListener("click", cancelEditProvider);
  $("providersList")?.addEventListener("click", handleProviderCardAction);
  $("providerEnvImportBtn")?.addEventListener("click", async () => {
    const result = await post("import_env");
    const notice = $("providersNotice");
    notice.hidden = false;
    notice.className = result.ok ? "persona-notice" : "persona-notice status-error";
    notice.textContent = result.ok ? result.message : (result.error || "Could not import from .env.");
  });
  $("modelBrowserProviderSelect")?.addEventListener("change", () => renderModelBrowserList(state.providers || {}));
  $("modelBrowserSearch")?.addEventListener("input", (event) => {
    state.providerModelBrowserQuery = event.target.value;
    renderModelBrowserList(state.providers || {});
  });
  $("modelBrowserList")?.addEventListener("click", (event) => {
    const testButton = event.target.closest("[data-model-test-provider]");
    if (testButton) {
      post("model_test", { provider_id: testButton.dataset.modelTestProvider, model: testButton.dataset.modelTestModel });
      return;
    }
  });
  $("modelBrowserManualTestBtn")?.addEventListener("click", () => {
    const providerId = $("modelBrowserProviderSelect").value;
    const model = $("modelBrowserManualInput").value.trim();
    if (providerId && model) post("model_test", { provider_id: providerId, model });
  });
  $("roleAssignmentList")?.addEventListener("click", (event) => {
    const addButton = event.target.closest("[data-role-add-btn]");
    if (addButton) return addRoleChainEntry(addButton.dataset.roleAddBtn);
    const moveButton = event.target.closest("[data-move-index]");
    if (moveButton) return moveRoleChainEntry(moveButton.dataset.role, Number(moveButton.dataset.moveIndex), Number(moveButton.dataset.moveBy));
    const removeButton = event.target.closest("[data-remove-index]");
    if (removeButton) return removeRoleChainEntry(removeButton.dataset.role, Number(removeButton.dataset.removeIndex));
  });
}

async function poll() {
  try {
    const response = await fetch(`/api/events?after=${state.latest}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    const restored = state.connectionLost;
    if (data.conversation) {
      conversation.restore(data.conversation);
      $("conversationHistoryNotice").hidden = !data.conversation.truncated;
      conversationView.render({ announce: false });
    }
    state.latest = data.latest;
    state.status = mergeCatalogs(data.status);
    await refreshCatalogsIfStale();
    if (restored) {
      addMessage("sys", "System", "UI connection restored.");
      inputControls.connected();
    }
    data.events.forEach(event => handleEvent({ ...event, replayed_snapshot: Boolean(data.conversation) }));
    renderStatus();
  } catch (error) {
    if (!state.connectionLost) {
      state.connectionLost = true;
      pttControl.cancel();
      addMessage("sys", "System", `UI connection lost: ${error.message}`);
      inputControls.render();
      renderCompactHealth();
      syncAvatarRuntime();
    }
  } finally {
    setTimeout(poll, state.connectionLost ? 2000 : 450);
  }
}

function handleEvent(event) {
  if (event.type === "conversation_reset" && !event.replayed_snapshot) {
    conversation.clear(event.conversation_epoch);
    $("conversationHistoryNotice").hidden = true;
    renderChat();
  }
  if (!event.replayed_snapshot && event.conversation_row && conversation.apply(event.conversation_row)) renderChat();
  if (["transcript", "draft_voice", "turn", "speaking", "wake", "agent_job", "agent_confirm", "agent_control"].includes(event.type)) {
    state.avatar.lastActivityAt = Date.now();
  }
  state.avatar.speech = uiShell.spokenMessage(state.avatar.speech, state.avatar.speechTexts, event);
  // Playback updates carry no text; they must not blank the caption.
  if (event.type === "transcript" && event.role !== "user" && typeof event.text === "string" && !event.playback_update) {
    state.avatar.latestAssistantText = event.text;
  }
  if (event.type === "speaking") state.avatar.speaking = Boolean(event.value);
  if (event.type === "turn" && event.event === "user_started") state.avatar.userSpeaking = true;
  if (event.type === "turn" && event.event === "user_stopped") state.avatar.userSpeaking = false;
  if (event.type === "agent_job" && event.event === "finished" && event.status === "done") state.avatar.completedAt = Date.now();
  if (event.type === "agent_job" && ["failed", "timeout", "cancelled"].includes(event.status)) state.avatar.failedAt = Date.now();

  if (event.type === "transcript") {
    if (!event.conversation_processed) addMessage(event.role || "assistant", event.speaker_name || (event.role === "user" ? "You" : "Assistant (unknown)"), event.text || "");
  } else if (event.type === "draft_voice") {
    state.voiceDraft = event.text || "";
    $("voiceDraftLabel").textContent = state.voiceDraft ? `Voice draft: ${state.voiceDraft}` : "Voice transcript appears here when context is held.";
    if (event.intent === "send") sendMessage();
  } else if (event.type === "sys") {
    if (!event.conversation_processed) addMessage("sys", "System", event.text || "");
  } else if (event.type === "agent_job") {
    storeAgentEvent(event);
    renderAgentEvent(event);
  } else if (event.type === "agent_conversation" && event.event === "conversation_room_turn") {
    refreshConversationHistory();
  } else if (event.type === "agent_control") {
    renderAgentControlEvent(event);
  } else if (event.type === "memory") {
    state.memories[event.scope === "semantic" ? "semantic" : "short"] = (event.rows || []).map((row) => normalizeMemoryRow(row, event.scope));
    renderMemory();
  } else if (event.type === "agent_confirm") {
    state.activeConfirm = event;
    renderConfirm();
  } else if (event.type === "agent_confirm_resolved") {
    if (state.activeConfirm?.token === event.token) state.activeConfirm = null;
    renderConfirm();
  } else if (event.type === "session") {
    $("chatState").textContent = event.state || "session";
  } else if (event.type === "speaking") {
    $("chatState").textContent = event.value ? "speaking" : "listening";
  } else if (event.type === "turn") {
    if (event.event === "user_started") updateWakePhase("listening_for_command");
    if (event.event === "user_stopped") updateWakePhase("transcribing");
  } else if (event.type === "wake") {
    state.wake = { ...(state.wake || {}), ...event, seen_at: Date.now() };
    if (event.remaining_secs || event.window_secs) {
      state.wake.expires_at = Date.now() + 1000 * (event.remaining_secs || event.window_secs);
    }
    if (event.phase === "wake_word_detected") playWakeChime();
    renderWakeStatus();
  } else if (event.type === "butler_timing") {
    state.butlerTiming = { ...event, receivedAt: Date.now(), replayed: Boolean(event.replayed_snapshot) };
    renderStageTelemetry();
  } else if (["provider_test_result", "model_test_result", "model_assignment"].includes(event.type)) {
    refreshProviders();
  }
  syncAvatarRuntime();
  renderStageCaption();
}

function updateWakePhase(phase) {
  if (state.status?.voiceMode !== "wake_word" || !state.wake) return;
  state.wake.phase = phase;
  renderWakeStatus();
}

function playWakeChime() {
  if (state.status?.muted || !window.AudioContext) return;
  const context = new AudioContext();
  const oscillator = context.createOscillator();
  const gain = context.createGain();
  oscillator.type = "sine";
  oscillator.frequency.value = 660;
  gain.gain.setValueAtTime(0.0001, context.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.035, context.currentTime + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + 0.18);
  oscillator.connect(gain).connect(context.destination);
  oscillator.start();
  oscillator.stop(context.currentTime + 0.2);
}

function currentPersona() {
  return state.status?.persona || "Assistant";
}

function avatarRuntimeSnapshot() {
  const s = state.status || {};
  const wake = currentWake();
  return {
    persona: s.persona,
    session: s.session,
    speaking: state.avatar.speaking,
    userSpeaking: state.avatar.userSpeaking,
    thinking: wake.phase === "transcribing" || wake.phase === "agent_responding",
    wakePhase: wake.phase,
    activeAgentCount: s.activeAgentCount || 0,
    pendingConfirmation: Boolean(state.activeConfirm || s.pendingConfirms?.length),
    completedAt: state.avatar.completedAt,
    sleeping: Date.now() - state.avatar.lastActivityAt > 120_000
      && !state.avatar.speaking
      && !state.avatar.userSpeaking
      && (s.activeAgentCount || 0) === 0,
    error: s.session === "failed" || Boolean(state.avatar.failedAt && Date.now() - state.avatar.failedAt < 5000),
    connectionLost: Boolean(state.connectionLost),
    latestAssistantText: state.avatar.latestAssistantText,
    speechId: state.avatar.speech.id,
    speechText: state.avatar.speech.text,
  };
}

function syncAvatarRuntime() {
  const api = window.remoteAgentAvatar;
  if (!api || !state.status?.avatar) return;
  api.updateSettings(state.status.avatar);
  api.updateRuntime(avatarRuntimeSnapshot());
}

function populateAvatarSettings(avatar = {}) {
  if (!$('avatarSettingEnabled')) return;
  $('avatarSettingEnabled').value = String(avatar.enabled ?? true);
  $('avatarSettingAvatar').value = avatar.avatarId || 'persona';
  $('avatarSettingQuality').value = avatar.quality || 'high';
  $('avatarSettingLipSync').value = String(avatar.lipSync ?? true);
  $('avatarSettingGaze').value = String(avatar.gaze ?? true);
  $('avatarSettingIdle').value = String(avatar.idleMotion ?? true);
  $('avatarSettingIntensity').value = String(avatar.expressionIntensity ?? 0.62);
  $('avatarSettingShowState').value = String(avatar.showState ?? true);
  $('avatarSettingCollapsed').value = String(avatar.panelCollapsed ?? false);
  $('avatarSettingMotion').value = avatar.reducedMotion === null || avatar.reducedMotion === undefined
    ? 'system'
    : avatar.reducedMotion ? 'reduced' : 'normal';
}

function avatarSettingsPayload(overrides = {}) {
  const motion = $('avatarSettingMotion').value;
  return {
    enabled: $('avatarSettingEnabled').value === 'true',
    avatarId: $('avatarSettingAvatar').value,
    quality: $('avatarSettingQuality').value,
    lipSync: $('avatarSettingLipSync').value === 'true',
    gaze: $('avatarSettingGaze').value === 'true',
    idleMotion: $('avatarSettingIdle').value === 'true',
    expressionIntensity: Number($('avatarSettingIntensity').value),
    reducedMotion: motion === 'system' ? null : motion === 'reduced',
    showState: $('avatarSettingShowState').value === 'true',
    panelCollapsed: $('avatarSettingCollapsed').value === 'true',
    ...overrides,
  };
}

async function saveAvatarSettings(overrides = {}) {
  const result = await post('avatar_settings', { settings: avatarSettingsPayload(overrides) });
  const notice = $('avatarSettingsNotice');
  notice.textContent = result.ok ? 'Avatar settings saved.' : result.error;
  notice.classList.remove('hidden');
}

function addMessage(role, name, text) {
  if (!text) return;
  const key = `local:${crypto.randomUUID()}`;
  conversation.apply({ key, id: Date.now(), type: role === "sys" ? "sys" : "transcript",
    role, speaker_name: name, text, final: true, delivery: "text_only" });
  renderChat();
}

function renderChat() {
  conversationView.render();
  $("conversationHistoryNotice").hidden = !conversation.truncated;
}

// Brain mode moves the microphone and speakers into an external realtime
// frontend. The local audio controls still exist but cannot do anything here,
// so label them for what they are rather than showing a live-looking mic on a
// process that never opens one.
//
// Controls disabled here are the ones BrainSessionAdapter genuinely drops on
// the floor. Mute and voice selection are not among them: they cross to the
// frontend as files it polls, so they keep working. Nothing is hidden, so the
// layout does not shift when the mode changes.
const BRAIN_INERT = [
  ["pttBtn", "Hold-to-talk is owned by the realtime frontend."],
  ["memoryPinBtn", "Semantic memory writes need the full local session."],
  ["memoryPinInput", "Semantic memory writes need the full local session."],
];

function applyBrainMode(s) {
  const brain = s.mode === "brain";
  document.body.classList.toggle("brain-mode", brain);
  for (const [id, why] of BRAIN_INERT) {
    const el = $(id);
    if (!el) continue;
    el.disabled = brain;
    el.title = brain ? `Brain mode: audio is external. ${why}` : "";
  }
  if (!brain) return;
  const external = "audio is external";
  $("muteBtn").textContent = s.muted ? "Mic muted (external)" : "Mic live (external)";
  $("ttsPill").textContent = "external frontend";
  setPillTone("ttsPill", "status-warning");
  $("chatState").textContent = external;
}

function renderCompactHealth() {
  const cluster = $("healthCluster");
  if (!cluster) return;
  const summary = uiShell.healthSummary(state.status, state.connectionLost);
  cluster.classList.remove("status-success", "status-warning", "status-error");
  cluster.classList.add(summary.tone);
  $("healthSummaryContent").textContent = summary.label;
  cluster.title = state.connectionLost ? "Connection lost" : summary.label;
  if (state.connectionLost) {
    $("sessionPill").textContent = "connection lost";
    $("ollamaPill").textContent = "unconfirmed";
    $("ttsPill").textContent = "unconfirmed";
    setPillTone("sessionPill", "status-error");
    setPillTone("ollamaPill", "status-warning");
    setPillTone("ttsPill", "status-warning");
  }
}

// -- Stage / Console layout ---------------------------------------------------
// Stage makes the avatar the centerpiece with the chat in a drawer; Console is
// the chat-first layout. The avatar panel element itself is moved between the
// two slots, so its renderer keeps running through a switch.

const LAYOUT_STORAGE_KEY = "rap.uiLayout";
let serverLayoutApplied = false;

function storedLayout() {
  try {
    return localStorage.getItem(LAYOUT_STORAGE_KEY);
  } catch (_error) {
    return null;
  }
}

function currentLayout() {
  return document.querySelector(".app-shell")?.dataset.layout || "stage";
}

function applyLayout(mode, { persist = false } = {}) {
  const next = uiShell.normalizeLayout(mode);
  const shell = document.querySelector(".app-shell");
  if (shell) shell.dataset.layout = next;
  const panel = $("avatarPanel");
  const slot = document.getElementById(uiShell.slotFor(next));
  if (panel && slot && panel.parentElement !== slot) slot.appendChild(panel);
  document.querySelectorAll("[data-layout-mode]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.layoutMode === next));
  });
  try {
    localStorage.setItem(LAYOUT_STORAGE_KEY, next);
  } catch (_error) {
    // Only speeds up first paint; the server keeps the real choice.
  }
  if (persist) post("set_ui_layout", { mode: next });
}

function toggleLayout() {
  serverLayoutApplied = true;
  applyLayout(uiShell.nextLayout(currentLayout()), { persist: true });
}

// The saved choice arrives with the first status payload; after that the
// operator's own toggles win.
function syncLayoutFromStatus(status) {
  if (serverLayoutApplied || !status?.uiLayout) return;
  serverLayoutApplied = true;
  const next = uiShell.layoutFromState(status.uiLayout, storedLayout());
  if (next !== currentLayout()) applyLayout(next);
}

function renderStageCaption() {
  const caption = $("stageCaption");
  if (!caption) return;
  caption.textContent = state.avatar.latestAssistantText || "";
  caption.classList.toggle("speaking", Boolean(state.avatar.speaking));
}

let stageTelemetryTimer = null;

function renderStageTelemetry() {
  const view = window.RapStageTelemetry?.timelineView(state.butlerTiming, Date.now());
  const turn = $("stageTurn");
  if (!turn) return;
  turn.hidden = !view;
  if (view) {
    $("stageTurnTotal").textContent = view.stalled ? `${view.total} (no update)` : view.total;
    $("stageSteps").innerHTML = view.steps.map((step) => `<li class="stage-step ${step.kind}${step.active ? " active" : ""}"><span>${escapeHtml(step.label)}</span><strong>${step.secs}</strong></li>`).join("");
  }
  const live = Boolean(view?.live);
  if (live && !stageTelemetryTimer) stageTelemetryTimer = setInterval(renderStageTelemetry, 100);
  if (!live && stageTelemetryTimer) {
    clearInterval(stageTelemetryTimer);
    stageTelemetryTimer = null;
  }
}

function renderStatus() {
  const s = state.status;
  if (!s) return;
  syncLayoutFromStatus(s);
  $("appShellTitle").textContent = s.appName;
  $("personaName").textContent = s.persona;
  $("personaBlurb").textContent = s.personaBlurb || "";
  $("heroPersona").textContent = s.persona;
  $("heroBlurb").textContent = s.personaBlurb || s.subtitle;
  $("sessionPill").textContent = s.session;
  $("ollamaPill").textContent = s.health?.label || "checking";
  $("ttsPill").textContent = s.ttsHealth?.label || "checking";
  setPillTone("sessionPill", s.session === "ready" ? "status-success" : (["failed", "stopped"].includes(s.session) ? "status-error" : "status-warning"));
  setPillTone("ollamaPill", healthTone(s.health));
  setPillTone("ttsPill", healthTone(s.ttsHealth));
  $("vramPillRow").hidden = !s.vram?.available;
  if (s.vram?.available) {
    $("vramPill").textContent = s.vram.label;
    setPillTone("vramPill", vramTone(s.vram.percent));
  }
  const activeAgents = s.activeAgentCount || 0;
  $("agentsPill").textContent = activeAgents ? `${activeAgents} active` : "idle";
  $("agentsPill").closest(".status-pill").classList.toggle("busy", activeAgents > 0);
  renderCompactHealth();
  const runtimeConnected = !state.connectionLost;
  $("topologyState").textContent = runtimeConnected ? "Live service topology" : "Runtime disconnected";
  $("topologyStateDetail").textContent = runtimeConnected
    ? "Dependencies, resources and active routing."
    : "Live service data is unavailable until RAP reconnects.";
  $("runtimeExecutionState").textContent = runtimeConnected ? "Local runtime" : "Unknown";
  $("runtimeInputState").textContent = runtimeConnected ? "Voice and text" : "Unavailable";
  $("runtimeInspectionState").textContent = runtimeConnected ? "Real-time" : "Waiting";
  $("runtimeFooterState").innerHTML = runtimeConnected
    ? '<i class="presence-dot"></i> Runtime connected'
    : '<i class="presence-dot"></i> Runtime disconnected';
  $("runtimeFooterState").classList.toggle("disconnected", !runtimeConnected);
  document.querySelector(".assistant-transceiver")?.classList.toggle("disconnected", !runtimeConnected);
  $("muteBtn").textContent = runtimeConnected ? (s.muted ? "Mic muted" : "Mic live") : "Mic unavailable";
  $("muteBtn").classList.toggle("status-error", !runtimeConnected || s.muted);
  $("muteBtn").classList.toggle("status-success", runtimeConnected && !s.muted);
  applyBrainMode(s);
  if (!runtimeConnected) $("muteBtn").textContent = "Mic unavailable";
  $("modeBtn").textContent = labelMode(s.voiceMode);
  $("modeCard").textContent = labelMode(s.voiceMode);
  $("modelCard").textContent = s.model || "--";
  $("serverCard").textContent = s.health?.label || "checking";
  $("memoryCard").textContent = s.semanticMemoryEnabled ? "Short + semantic" : "Short term";
  $("latStt").textContent = fmtSeconds(s.latency?.stt);
  $("latLlm").textContent = fmtSeconds(s.latency?.llm);
  $("latTts").textContent = fmtSeconds(s.latency?.tts);
  $("latTotal").textContent = fmtSeconds(s.latency?.total);
  $("stageLatStt").textContent = fmtSeconds(s.latency?.stt);
  $("stageLatLlm").textContent = fmtSeconds(s.latency?.llm);
  $("stageLatTts").textContent = fmtSeconds(s.latency?.tts);
  $("stageLatTotal").textContent = fmtSeconds(s.latency?.total);
  $("settingsPersona").textContent = s.persona;
  $("settingsVoice").textContent = s.voice;
  $("settingsTtsProvider").textContent = s.tts?.provider || "--";
  const coquiSelected = s.tts?.provider === "coqui";
  $("settingsCoquiGroup").classList.toggle("hidden", !coquiSelected);
  $("settingsCoquiRefreshBtn").hidden = !coquiSelected;
  $("settingsCoquiStatus").textContent = s.tts?.coqui?.label || s.tts?.coqui?.error || "--";
  $("settingsCoquiDevice").textContent = s.tts?.coqui?.device || "--";
  $("setupCoquiStatus").textContent = s.tts?.coqui?.available ? "Installed" : "Missing";
  $("setupCoquiStatus").className = s.tts?.coqui?.available ? "status-success" : "status-error";
  $("setupCoquiModel").textContent = s.tts?.coqui?.selectedModel || "--";
  $("settingsModel").textContent = s.model || "--";
  $("settingsAgent").textContent = s.toolUser;
  $("settingsVersion").textContent = s.appVersion || "--";
  $("settingsAgentRoom").textContent = s.agentRoom || "--";
  $("settingsMode").textContent = labelMode(s.voiceMode);
  state.wake = state.wake || s.wake;
  renderWakeStatus();
  syncSelects(s);
  renderPersonaPage(s);
  renderAgents(s);
  renderAgentsPage();
  renderStatusDashboard(s);
  populateAvatarSettings(s.avatar);
  inputControls.render();
  syncAvatarRuntime();
  if (!state.activeConfirm && s.pendingConfirms?.length) {
    state.activeConfirm = s.pendingConfirms[0];
    renderConfirm();
  }
}

function currentWake() {
  return state.status?.wake || state.wake || {};
}

function wakeRemaining(wake) {
  if (!wake?.expires_at) return wake?.remaining_secs || 0;
  return Math.max(0, (wake.expires_at - Date.now()) / 1000);
}

function renderWakeStatus() {
  const wake = currentWake();
  if (!wake || !$("settingsWake")) return;
  const remaining = wakeRemaining(wake);
  let phase = state.status?.voiceMode === "wake_word" ? wake.phase : "idle";
  if (["wake_word_detected", "listening_for_command", "follow_up_window"].includes(phase) && remaining <= 0) {
    phase = "returning_to_passive";
  }
  const model = wake.model || "none";
  const path = wake.model_path || "built-in/cache";
  $("settingsWake").textContent = state.status?.voiceMode === "wake_word" ? wakeLabel(phase) : "Disabled";
  $("settingsWakeWord").textContent = wake.persona || model;
  $("settingsWakeModel").textContent = model;
  $("settingsWakeFile").textContent = path;
  $("settingsWakeDetector").textContent = wake.detector_loaded ? "Loaded" : (wake.error || "Not loaded");
  $("settingsWakePassive").textContent = wake.passive ? "Passive listening" : "Responsive";
  $("settingsWakeCountdown").textContent = remaining > 0 ? `${remaining.toFixed(1)}s` : "--";
  if (state.status?.mode === "brain" && state.status?.voiceMode === "wake_word") {
    $("chatState").textContent = wakeLabel(phase);
  }
  $("chatState").classList.toggle("accent-agent-label", phase === "wake_word_detected" || phase === "follow_up_window");
}

function coquiModelRows() {
  const models = state.status?.tts?.coqui?.models || [];
  return models.map((m) => [m.id, `${m.id}${m.installed ? " · installed" : ""}`]);
}

function coquiSpeakerRows() {
  const speakers = state.status?.tts?.coqui?.speakers || [];
  return [["", speakers.length ? "Auto speaker" : "No speaker list loaded"], ...speakers.map((v) => [v, v])];
}

function coquiLanguageRows() {
  const languages = state.status?.tts?.coqui?.languages || [];
  return [["", languages.length ? "Auto language" : "No language list loaded"], ...languages.map((v) => [v, v])];
}

function coquiDeviceRows() {
  return ["cpu", "cuda", "mps"].map((v) => [v, v.toUpperCase()]);
}

function syncSelects(s) {
  fillSelect($("personaSelect"), s.personas.map((p) => [p.name, p.name]), s.persona);
  fillSelect($("toolSelect"), s.agentBackends.map((b) => [b, b]), s.toolUser);
  fillSelect($("modelSelect"), s.models.map((m) => [m, m]), s.model);
  fillSelect($("voiceSelect"), s.voices.map((v) => [v.value, v.label]), s.voice);
  fillSelect($("settingsPersonaSelect"), s.personas.map((p) => [p.name, p.name]), s.persona);
  fillSelect($("settingsToolSelect"), s.agentBackends.map((b) => [b, b]), s.toolUser);
  fillSelect($("settingsVoiceModeSelect"), voiceModeRows(s.mode), s.voiceMode);
  fillSelect($("settingsModelSelect"), s.models.map((m) => [m, m]), s.model);
  fillSelect($("settingsVoiceSelect"), s.voices.map((v) => [v.value, v.label]), s.voice);
  fillSelect($("settingsTtsProviderSelect"), (s.tts?.providers || []).map((p) => [p.id, p.label]), s.tts?.provider || "kokoro");
  fillSelect($("settingsCoquiModelSelect"), coquiModelRows(), s.tts?.coqui?.selectedModel || "");
  fillSelect($("settingsCoquiSpeakerSelect"), coquiSpeakerRows(), s.tts?.coqui?.speaker || "");
  fillSelect($("settingsCoquiLanguageSelect"), coquiLanguageRows(), s.tts?.coqui?.language || "");
  fillSelect($("settingsCoquiDeviceSelect"), coquiDeviceRows(), s.tts?.coqui?.device || "cpu");
}

function selectedPersonaRecord() {
  const personas = state.status?.personas || [];
  const selected = state.selectedPersona || state.status?.persona;
  return personas.find((persona) => persona.name === selected) || personas[0];
}

function renderPersonaPage(s) {
  const personaActions = ["duplicatePersonaBtn", "deletePersonaBtn", "revertPersonaBtn", "savePersonaBtn"];
  const editorFields = document.querySelectorAll(".persona-editor-panel input, .persona-editor-panel textarea, .persona-editor-panel select");
  if (!s.personas?.length) {
    renderPersonaList({ personas: [] });
    personaActions.forEach((id) => { $(id).disabled = true; });
    editorFields.forEach((field) => { field.disabled = true; });
    $("personaNotice").textContent = "No persona selected. Create a persona to begin editing.";
    $("personaNotice").className = "persona-notice status-warning";
    return;
  }
  personaActions.forEach((id) => { $(id).disabled = false; });
  editorFields.forEach((field) => { field.disabled = field.id === "personaTone"; });
  $("personaNotice").textContent = "";
  $("personaNotice").className = "persona-notice";
  if (!state.selectedPersona || !s.personas.some((p) => p.name === state.selectedPersona)) {
    state.selectedPersona = s.persona;
  }
  renderPersonaList(s);
  loadPersonaEditor(selectedPersonaRecord(), { keepDirty: document.activeElement?.closest("#personasView") });
}

function renderPersonaList(s) {
  const query = ($("personaSearch")?.value || "").trim().toLowerCase();
  const list = $("personaList");
  if (!list) return;
  list.innerHTML = "";
  s.personas
    .filter((persona) => !query || `${persona.name} ${persona.description}`.toLowerCase().includes(query))
    .forEach((persona) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `persona-row${persona.name === state.selectedPersona ? " active" : ""}`;
      button.innerHTML = `<strong>${escapeHtml(persona.name)}</strong><span>${escapeHtml(persona.description || persona.effectiveModel || "")}</span>${persona.name === s.persona ? '<b>Active</b>' : ""}`;
      button.addEventListener("click", async () => {
        state.selectedPersona = persona.name;
        state.personaOriginal = null;
        loadPersonaEditor(persona);
        await post("persona", { name: persona.name });
      });
      list.appendChild(button);
    });
  if (!list.children.length) {
    list.innerHTML = query
      ? '<div class="empty-state"><strong>No matching personas.</strong><span>Clear or change the search to show the full list.</span></div>'
      : '<div class="empty-state"><strong>No personas yet.</strong><span>Create your first persona to begin editing.</span></div>';
  }
}

function loadPersonaEditor(persona, options = {}) {
  if (!persona || !$("personaEditName")) return;
  if (options.keepDirty && state.personaOriginal === persona.name) return;
  state.personaOriginal = persona.name;
  $("personaEditName").value = persona.name;
  $("personaEditName").disabled = Boolean(persona.builtin);
  $("personaEditDescription").value = persona.description || "";
  $("personaEditPrompt").value = persona.systemPrompt || "";
  $("personaTone").value = persona.toneStyle || "";
  const localModelRows = (state.status?.localModels || []).map((m) => [m, m]);
  fillSelect($("personaEditModel"), [["", "App default"], ...localModelRows], persona.model || "");
  const cloudGroup = $("personaCloudModelGroup");
  if (cloudGroup) cloudGroup.hidden = !persona.cloudOnly;
  if ($("personaCloudModel")) $("personaCloudModel").textContent = persona.cloudModel || persona.effectiveModel || "--";
  fillSelect($("personaEditVoice"), (state.status?.voices || []).map((v) => [v.value, v.label]), persona.voice);
  fillSelect($("personaEditVoiceBackend"), (state.status?.tts?.providers || []).map((p) => [p.id, p.label]), persona.voiceBackend || "kokoro");
  fillSelect($("personaEditVoiceModel"), [["", "Provider default"], ...coquiModelRows()], persona.voiceModel || "");
  fillSelect($("personaEditCoquiSpeaker"), coquiSpeakerRows(), persona.ttsOptions?.speaker || "");
  fillSelect($("personaEditCoquiLanguage"), coquiLanguageRows(), persona.ttsOptions?.language || "");
  fillSelect($("personaEditCoquiDevice"), coquiDeviceRows(), persona.ttsOptions?.device || "cpu");
  fillSelect($("personaEditToolUser"), [["", "App default"], ...(state.status?.agentBackends || []).map((b) => [b, b])], persona.toolUser || "");
  $("personaMemoryMode").textContent = persona.memory?.mode || "--";
  $("personaCanWrite").textContent = persona.memory?.canWrite ? "Yes" : "No";
  $("personaCanRetrieve").textContent = persona.memory?.canRetrieve ? "Yes" : "No";
  $("personaContextHandling").textContent = persona.advanced?.contextHandling || "--";
  $("personaRouting").textContent = persona.routing?.defaultAgent || "App default";
  $("personaVoiceDefault").textContent = labelMode(persona.voiceDefaults?.mode);
  $("personaTools").textContent = (state.status?.agentBackends || []).join(", ") || "None";
  $("personaSafety").textContent = persona.advanced?.safety || "--";
  $("personaResponseFormat").textContent = persona.advanced?.responseFormat || "--";
  renderPersonaPreview();
}

function personaFormPayload() {
  return {
    originalName: state.personaOriginal,
    name: $("personaEditName").value.trim(),
    description: $("personaEditDescription").value.trim(),
    systemPrompt: $("personaEditPrompt").value.trim(),
    model: $("personaEditModel").value,
    voice: $("personaEditVoice").value,
    voiceBackend: $("personaEditVoiceBackend").value,
    voiceModel: $("personaEditVoiceModel").value,
    coquiSpeaker: $("personaEditCoquiSpeaker").value,
    coquiLanguage: $("personaEditCoquiLanguage").value,
    coquiDevice: $("personaEditCoquiDevice").value,
    toolUser: $("personaEditToolUser").value,
  };
}

function renderPersonaPreview() {
  const payload = personaFormPayload();
  document.querySelectorAll(".persona-coqui-field").forEach((field) => {
    field.hidden = payload.voiceBackend !== "coqui";
  });
  $("personaPreviewName").textContent = payload.name || "--";
  $("personaPreviewDescription").textContent = payload.description || "No description set.";
  $("personaPreviewModel").textContent = state.status?.modelRuntime?.cloudOnly
    ? (state.status?.model || "Cloud default")
    : (payload.model || state.status?.model || "App default");
  $("personaPreviewVoice").textContent = payload.voiceBackend === "coqui"
    ? `Coqui · ${payload.coquiSpeaker || "auto"}`
    : (payload.voice || "--");
  $("personaPreviewTool").textContent = payload.toolUser || state.status?.toolUser || "App default";
  $("personaPreviewMemory").textContent = $("personaMemoryMode").textContent;
  const warnings = [];
  if (!payload.name) warnings.push("Name is required.");
  if (!payload.systemPrompt) warnings.push("System prompt is required.");
  $("personaWarnings").innerHTML = warnings.map((warning) => `<p>${escapeHtml(warning)}</p>`).join("");
}

function showPersonaNotice(text, ok = true) {
  const notice = $("personaNotice");
  notice.textContent = text;
  notice.className = `persona-notice ${ok ? "status-success" : "status-error"}`;
}

async function savePersona() {
  renderPersonaPreview();
  const payload = personaFormPayload();
  if (!payload.name || !payload.systemPrompt) {
    showPersonaNotice("Name and system prompt are required.", false);
    return;
  }
  const data = await post("persona_save", payload);
  showPersonaNotice(data.message || data.error || "Saved.", Boolean(data.ok));
  if (data.ok) state.selectedPersona = data.status?.persona || payload.name;
}

function fillSelect(select, rows, value) {
  if (select.dataset.loaded === JSON.stringify(rows) && select.value === value) return;
  const marker = JSON.stringify(rows);
  if (select.dataset.loaded !== marker) {
    select.innerHTML = "";
    rows.forEach(([val, label]) => {
      const option = document.createElement("option");
      option.value = val;
      option.textContent = label;
      select.appendChild(option);
    });
    select.dataset.loaded = marker;
  }
  select.value = value || rows[0]?.[0] || "";
}

function labelMode(mode) {
  return { wake_word: "Wake Word", free_talk: "Free Talk", push_to_talk: "Push To Talk" }[mode] || "Free Talk";
}

function voiceModeRows(appMode = "full") {
  const modes = [
    ["free_talk", "Free Talk"],
    ["wake_word", "Wake Word"],
  ];
  if (appMode !== "brain") modes.push(["push_to_talk", "Push To Talk"]);
  return modes;
}

function nextMode(mode, appMode = "full") {
  const modes = voiceModeRows(appMode).map(([value]) => value);
  return modes[(modes.indexOf(mode) + 1) % modes.length] || "free_talk";
}

function renderAgents(s) {
  const strip = $("agentStrip");
  strip.innerHTML = "";
  s.agentBackends.forEach((backend) => {
    const eventJob = Object.values(state.agentJobs)
      .filter((job) => job.agent === backend && agentIsActive(job))
      .sort((left, right) => Date.parse(right.started_at || 0) - Date.parse(left.started_at || 0))[0];
    const job = eventJob || s.agentStates?.[backend];
    const control = s.agentControl?.[backend]?.snapshot?.observation;
    const active = agentIsActive(job);
    const detail = active ? (job.action || job.state || job.status) : (control ? `${control.presence} / ${control.health}` : "unknown");
    const chip = document.createElement("button");
    chip.type = "button";
    chip.title = `Address the next message to ${backend}`;
    chip.className = `agent-chip${active ? " active" : ""}`;
    chip.innerHTML = `<strong>${escapeHtml(backend)}</strong><span>${escapeHtml(s.agentMachines[backend] || "local")} / ${escapeHtml(detail)}</span>`;
    chip.addEventListener("click", () => addressAgent(backend));
    strip.appendChild(chip);
  });
}

// "@agent " at the start of the draft sends the message straight to that agent.
function addressAgent(backend) {
  const input = $("messageInput");
  input.value = `@${backend} ${input.value.replace(/^@\S+\s*/, "")}`;
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function renderAgentEvent(event) {
  if (event.conversation_processed) return;
  const label = event.action || event.state || event.event || "agent update";
  if (event.event === "progress") addMessage("agent", event.agent || "Agent", label);
  if (event.event === "finished") {
    const result = event.result || event.summary || "No answer returned.";
    addMessage("agent", event.agent || "Agent", result);
  }
}

function renderAgentControlEvent(event) {
  // Probe events only establish registry evidence. Rendering them as chat rows
  // makes "Contacting" / "Adapter returned current evidence" look like an
  // agent answer even though the fixed-response check is the real outcome.
  renderAgents(state.status || { agentBackends: [], agentStates: {} });
  renderAgentsPage();
}

function storeAgentEvent(event) {
  const jobId = event.job_id;
  if (!jobId) return;
  const old = state.agentJobs[jobId] || {};
  let lines = Array.isArray(old.lines) ? [...old.lines] : [];
  if (event.event === "output" && event.line) {
    lines.push(event.line);
    lines = lines.slice(-250);
  } else if (Array.isArray(event.lines)) {
    lines = event.lines.slice(-250);
  }
  let moves = Array.isArray(old.moves) ? [...old.moves] : [];
  const move = moveFromEvent(event);
  if (move) moves = [...moves, move].slice(-80);
  state.agentJobs[jobId] = { ...old, ...event, lines, moves };
  state.selectedAgentJobId = state.selectedAgentJobId || jobId;
  renderAgents(state.status || { agentBackends: [], agentStates: {} });
  renderAgentsPage();
}

async function loadAgentsPage() {
  const response = await fetch("/api/agents");
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const data = await response.json();
  state.status = data.status ? mergeCatalogs(data.status) : state.status;
  await refreshCatalogsIfStale();
  state.agentHistory = data.history || [];
  state.agentPrompts = data.prompts || state.agentPrompts;
  state.confirmHistory = data.confirmHistory || [];
  state.remoteHosts = data.remoteHosts || [];
  (data.jobs || []).forEach((job) => {
    if (!job.job_id) return;
    const old = state.agentJobs[job.job_id] || {};
    state.agentJobs[job.job_id] = {
      ...old,
      ...job,
      lines: Array.isArray(job.lines) ? job.lines : old.lines || [],
      moves: Array.isArray(old.moves) ? old.moves : fallbackAgentMoves(job),
    };
  });
  renderStatus();
  renderAgentsPage({ forcePrompts: true });
}

// Jobs and history arrive without their output lines -- 377 KB of one recorded
// history was raw agent chatter nobody was looking at. The selected job's lines
// are fetched once and cached here.
async function ensureJobLines(jobId) {
  if (!jobId || state.jobLines[jobId]) return;
  const job = allAgentJobs().find((row) => row.job_id === jobId);
  if (!job || Array.isArray(job.lines) || !job.lineCount) return;
  try {
    const response = await fetch(`/api/agent-lines?job=${encodeURIComponent(jobId)}`);
    if (!response.ok) return;
    const data = await response.json();
    state.jobLines[jobId] = data.lines || [];
    renderAgentDetail();
  } catch {
    // A failed fetch just leaves the log empty; the rest of the panel stands.
  }
}

function allAgentJobs() {
  const rows = new Map();
  state.agentHistory.forEach((job, index) => {
    const id = job.job_id || `history-${index}`;
    rows.set(id, { ...job, job_id: id, source: "history" });
  });
  Object.values(state.agentJobs).forEach((job) => {
    if (!job.job_id) return;
    rows.set(job.job_id, { ...(rows.get(job.job_id) || {}), ...job, source: "live" });
  });
  return [...rows.values()].sort((a, b) => (
    Date.parse(b.started_at || b.finished_at || 0) - Date.parse(a.started_at || a.finished_at || 0)
  ));
}

function renderAgentsPage(options = {}) {
  if (!$("agentsView")) return;
  renderAgentRoster();
  renderAgentMachines();
  renderAgentJobList();
  renderAgentDetail();
  renderAgentPrompts(Boolean(options.forcePrompts));
  renderConfirmHistory();
}

function renderConfirmHistory() {
  const list = $("confirmHistoryList");
  if (!list) return;
  const rows = state.confirmHistory || [];
  $("confirmHistoryCount").textContent = `${rows.length} resolved`;
  if (!rows.length) {
    list.innerHTML = '<div class="empty-state"><strong>No confirmations resolved yet.</strong><span>Held delegations you approve or deny will show up here with the reason they were held.</span></div>';
    return;
  }
  list.innerHTML = rows.map((row) => {
    const decisionTone = row.decision === "approve" ? "status-success" : "status-error";
    const decisionLabel = row.decision === "approve" ? "Approved" : "Denied";
    return `<article class="confirm-history-row"><div class="confirm-history-head"><strong>${escapeHtml(row.agent || "agent")}</strong><b class="${decisionTone}">${decisionLabel}</b><time>${escapeHtml(fmtClock(row.resolvedAt))}</time></div><p>${escapeHtml(compactText(row.task))}</p><p class="muted">${escapeHtml(row.reason || "")}</p></article>`;
  }).join("");
}

function renderAgentRoster() {
  const roster = $("agentRoster");
  if (!roster || !state.status) return;
  roster.innerHTML = "";
  state.status.agentBackends.forEach((backend) => {
    const live = Object.values(state.agentJobs).find((job) => job.agent === backend && agentIsActive(job));
    const control = state.status.agentControl?.[backend]?.snapshot?.observation;
    const status = live?.status || control?.activity || "unknown";
    const detail = live
      ? compactText(live.action || live.state || live.task, "Working")
      : (control
        ? `${control.presence} · ${control.health} · ${control.machine || "local"}`
        : (state.status.agentMachines?.[backend] || "local"));
    const row = document.createElement("article");
    row.className = `agent-roster-row ${status}`;
    const label = backend === state.status.toolUser ? `${backend} · Default` : backend;
    row.innerHTML = `<strong>${escapeHtml(label)}</strong><span>${escapeHtml(detail)}</span><b>${escapeHtml(status)}</b>`;
    roster.appendChild(row);
  });
  if (!state.status.agentBackends.length) {
    roster.innerHTML = '<div class="empty-state"><strong>No agent backends.</strong><span>Configure an agent backend to delegate work.</span></div>';
  }
}

// Remote hosts are only interesting when there are any: an operator with
// no second machine should not be shown an empty section about them.
function renderAgentMachines() {
  const panel = $("agentMachinesPanel");
  const list = $("agentMachines");
  if (!panel || !list) return;
  const hosts = state.remoteHosts || [];
  panel.hidden = hosts.length === 0;
  list.innerHTML = hosts.map((host) => {
    const tone = host.online ? "status-success" : "status-error";
    const label = host.online ? "online" : "offline";
    const detail = host.online
      ? `${host.agents.length} agent${host.agents.length === 1 ? "" : "s"}${host.activeJobs ? ` · ${host.activeJobs} running` : ""}`
      : (host.error || "not answering");
    return `<article class="agent-machine-row"><strong>${escapeHtml(host.machine || host.name)}</strong><span>${escapeHtml(detail)}</span><b class="${tone}">${label}</b></article>`;
  }).join("");
}

function renderAgentJobList() {
  const list = $("agentJobList");
  if (!list) return;
  const jobs = allAgentJobs();
  $("agentJobCount").textContent = `${jobs.length} job${jobs.length === 1 ? "" : "s"}`;
  list.innerHTML = "";
  if (!jobs.length) {
    list.innerHTML = '<div class="empty-state"><strong>No agent jobs yet.</strong><span>Delegated work will appear here with raw output and results.</span></div>';
    return;
  }
  if (!state.selectedAgentJobId || !jobs.some((job) => job.job_id === state.selectedAgentJobId)) {
    state.selectedAgentJobId = jobs[0].job_id;
    // Opening the page selects the newest job; fetch its log too, not just the
    // logs of jobs the operator clicks.
    ensureJobLines(state.selectedAgentJobId);
  }
  jobs.forEach((job) => {
    const button = document.createElement("button");
    button.type = "button";
    const active = agentIsActive(job);
    button.className = `agent-job-row ${job.job_id === state.selectedAgentJobId ? "active" : ""} ${active ? "running" : ""}`;
    const moves = Array.isArray(job.moves) ? job.moves : fallbackAgentMoves(job);
    const current = moves.at(-1)?.text || job.action || job.state || "No moves yet";
    const title = job.task || job.summary || "Agent task";
    // answered_model is best-effort (parsed from the harness's own output,
    // e.g. Hermes's session banner) -- absent whenever a harness doesn't
    // print it, so this never fabricates a model name.
    const modelBadge = job.answered_model ? `<u title="Model that actually answered">${escapeHtml(job.answered_model)}</u>` : "";
    button.innerHTML = `<strong>${escapeHtml(job.agent || "Agent")}</strong><b>${escapeHtml(job.status || job.state || "unknown")}</b><span>${escapeHtml(title)}</span><em>${escapeHtml(current)}</em>${modelBadge}<time>${escapeHtml(fmtClock(job.started_at || job.finished_at))}</time>`;
    button.addEventListener("click", () => {
      state.selectedAgentJobId = job.job_id;
      renderAgentJobList();
      renderAgentDetail();
      ensureJobLines(job.job_id);
    });
    list.appendChild(button);
  });
}

function selectedAgentJob() {
  return allAgentJobs().find((job) => job.job_id === state.selectedAgentJobId);
}

function renderAgentDetail() {
  if (!$("agentDetail")) return;
  const job = selectedAgentJob();
  $("agentDetailPanel")?.classList.toggle("has-job", Boolean(job));
  if (!job) {
    $("agentDetailTitle").textContent = "No job selected";
    $("agentDetailStatus").textContent = "idle";
    $("agentDetailAgent").textContent = "--";
    $("agentDetailMachine").textContent = "--";
    $("agentDetailState").textContent = "--";
    $("agentDetailElapsed").textContent = "--";
    $("agentDetailTask").value = "";
    $("agentDetailResult").value = "";
    $("agentLineCount").textContent = "0 lines";
    $("agentMoveCount").textContent = "0 moves";
    $("agentDetailNow").innerHTML = '<span>Current move</span><strong>Nothing running.</strong><p class="muted">Select a live job to see what the agent is doing now.</p>';
    $("agentMoveTimeline").innerHTML = "";
    $("agentDetail").textContent = "Select a job to inspect its output.";
    return;
  }
  const lines = Array.isArray(job.lines) ? job.lines : state.jobLines[job.job_id] || [];
  const moves = Array.isArray(job.moves) && job.moves.length ? job.moves : fallbackAgentMoves(job);
  const currentMove = moves.at(-1);
  $("agentDetailTitle").textContent = job.task || job.action || "Agent task";
  $("agentDetailStatus").textContent = job.status || job.state || "unknown";
  $("agentDetailStatus").className = `accent-agent-label ${agentStatusTone(job.status)}`;
  $("agentDetailAgent").textContent = job.agent || "--";
  $("agentDetailMachine").textContent = job.machine || "--";
  $("agentDetailState").textContent = job.state || job.status || "--";
  $("agentDetailElapsed").textContent = typeof job.elapsed_secs === "number" ? fmtSeconds(job.elapsed_secs) : fmtSeconds(job.secs);
  $("agentDetailTask").value = job.task || "";
  $("agentDetailResult").value = job.result || job.summary || job.failure_detail || "";
  $("agentLineCount").textContent = `${lines.length} line${lines.length === 1 ? "" : "s"}`;
  $("agentMoveCount").textContent = `${moves.length} move${moves.length === 1 ? "" : "s"}`;
  const nowMeta = [
    job.tool ? `Tool: ${job.tool}` : "",
    job.step ? `Step: ${job.step}${job.step_total ? `/${job.step_total}` : ""}` : "",
    job.last_completed_step ? `Last done: ${job.last_completed_step}` : "",
  ].filter(Boolean).join(" · ");
  $("agentDetailNow").innerHTML = `<span>${agentIsActive(job) ? "Current move" : "Final move"}</span><strong>${escapeHtml(currentMove?.text || job.action || job.state || "No move reported.")}</strong><p class="muted">${escapeHtml(nowMeta || job.answered_model || job.model_label || job.failure_kind || "No extra status reported.")}</p>`;
  $("agentMoveTimeline").innerHTML = moves.map((move) => (
    `<li class="${escapeHtml(move.status || "")}"><time>${escapeHtml(fmtClock(move.at))}</time><div><strong>${escapeHtml(move.event || "update")}</strong><p>${escapeHtml(move.text)}</p>${move.tool || move.step ? `<span>${escapeHtml([move.tool, move.step ? `step ${move.step}${move.step_total ? `/${move.step_total}` : ""}` : ""].filter(Boolean).join(" · "))}</span>` : ""}</div></li>`
  )).join("");
  $("agentDetail").textContent = lines.length ? lines.join("\n") : "No raw output captured for this job.";
}

function renderAgentPrompts(force = false) {
  const host = $("agentPromptEditors");
  if (!host || !state.agentPrompts) return;
  if (!force && document.activeElement?.closest("#agentPromptEditors")) return;
  host.innerHTML = "";
  Object.values(state.agentPrompts).forEach((prompt) => {
    const row = document.createElement("label");
    row.className = "prompt-editor";
    row.innerHTML = `<span><strong>${escapeHtml(prompt.label)}</strong><em>${escapeHtml(prompt.help || "")}</em></span><textarea id="promptEditor_${prompt.key}" rows="${prompt.key === "statusProtocol" ? 12 : 7}"></textarea><small>${prompt.custom ? "Custom" : "Default"}${prompt.required?.length ? ` · requires ${escapeHtml(prompt.required.join(", "))}` : ""}</small>`;
    row.querySelector("textarea").value = prompt.value || "";
    host.appendChild(row);
  });
}

function showAgentPromptNotice(text, ok = true) {
  const notice = $("agentPromptNotice");
  if (!notice) return;
  notice.textContent = text;
  notice.className = `persona-notice ${ok ? "status-success" : "status-error"}`;
}

async function saveAgentPrompts() {
  const prompts = {};
  Object.keys(state.agentPrompts || {}).forEach((key) => {
    prompts[key] = $(`promptEditor_${key}`)?.value || "";
  });
  const data = await post("agent_prompts_save", { prompts });
  if (data.prompts) state.agentPrompts = data.prompts;
  showAgentPromptNotice(data.message || data.error || "Saved.", Boolean(data.ok));
  renderAgentPrompts(true);
}

function renderConfirm() {
  const bar = $("confirmBar");
  if (!state.activeConfirm) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  $("confirmTitle").textContent = `${state.activeConfirm.agent} on ${state.activeConfirm.machine || "local"}`;
  $("confirmText").textContent = `${state.activeConfirm.task || ""} ${state.activeConfirm.reason || ""}`.trim();
}

function renderStatusDashboard(s) {
  const cloudOnly = Boolean(s.modelRuntime?.cloudOnly);
  const inferenceService = cloudOnly
    ? ["Cloud LLM", `${s.model || "--"} · cloud-only`, "success", "Hosted conversation model"]
    : ["Ollama", s.health?.label || "checking", s.health?.ok ? "success" : "error", "Local inference"];
  const coreServices = [
    ["Session", s.session, s.session === "ready" ? "success" : "warning", "Runtime entry point"],
    ["Voice input", labelMode(s.voiceMode), "info", "Capture and wake routing"],
    inferenceService,
    ["TTS", s.ttsHealth?.label || "checking", s.ttsHealth?.ok ? "success" : "error", "Speech synthesis"],
    ["Memory", s.semanticMemoryEnabled ? "Semantic enabled" : "Short term only", s.memoryEnabled ? "success" : "warning", "Recall and persistence"],
  ];
  const resources = [["Default agent", s.toolUser, "info"]];
  if (s.vram?.available) {
    resources.push(["VRAM", s.vram.label, vramTone(s.vram.percent).replace("status-", "")]);
  }
  const runtimeConnected = !state.connectionLost;
  if (!runtimeConnected) {
    coreServices.forEach((service) => {
      service[1] = "Unconfirmed";
      service[2] = service[0] === "Session" ? "error" : "warning";
    });
  }
  const incidents = coreServices.filter(([, , tone]) => tone === "error" || tone === "warning");
  const serviceNodes = coreServices.map(([label, value, tone, role]) => (
    `<article class="status-service-node"><span class="status-icon">${window.RapIcons.svg(({ Session: "power", "Voice input": "mic", Ollama: "cpu", "Cloud LLM": "cloud", TTS: "speaker", Memory: "memory" })[label])}</span><div><small>${escapeHtml(role)}</small><strong>${escapeHtml(label)}</strong><p>${escapeHtml(value)}</p></div><b class="status-${tone}">${tone}</b></article>`
  )).join("");
  const resourceCards = resources.map(([label, value, tone]) => (
    `<article${label === "Default agent" ? ' data-actor="harness"' : ""}><span>${escapeHtml(label)}</span><strong>${escapeHtml(value || "--")}</strong><i class="status-${tone}">${tone}</i></article>`
  )).join("");
  const incidentBody = incidents.length
    ? incidents.map(([label, value, tone]) => `<p><i class="status-${tone}"></i><span><strong>${escapeHtml(label)}</strong>${escapeHtml(value)}</span></p>`).join("")
    : '<div class="status-clear"><span class="presence-dot"></span><strong>No active incidents</strong><small>Core dependencies are responding.</small></div>';

  $("statusDashboard").innerHTML = `
    <section class="status-flow" aria-label="Core service dependency chain">
      <header><span>Runtime chain</span><strong>Input → inference → speech → recall</strong></header>
      <div class="status-flow-list">${serviceNodes}</div>
    </section>
    <aside class="status-inspection" aria-label="Runtime incidents and resources">
      <section class="status-incidents"><header><span>Incidents</span><b>${incidents.length}</b></header>${incidentBody}</section>
      <section class="status-resource-stack"><header>Resources and routing</header>${resourceCards}</section>
      ${orchestrationPanelHtml(state.orchestration)}
      <!-- orchestration data is fetched separately; see maybeRefreshOrchestration -->
      <section class="status-timeline"><span>Latest snapshot</span><strong>${runtimeConnected ? "Live state received" : "Waiting for connection"}</strong><small>${runtimeConnected ? "Refresh or wait for the next runtime event." : "Displayed values are unconfirmed until RAP reconnects."}</small></section>
    </aside>`;
  bindOrchestrationControls();
  maybeRefreshOrchestration();
}

const ORCHESTRATION_MODES = ["local", "cloud", "hybrid"];
const QUOTA_STRATEGIES = ["economy", "balanced", "performance", "cloud_preferred"];

function orchestrationPanelHtml(o) {
  if (!o) {
    return '<section class="status-resource-stack" id="orchestrationPanel"><header>Delegation orchestration</header><p class="muted">Loading...</p></section>';
  }
  if (o.unavailable) {
    return `<section class="status-resource-stack" id="orchestrationPanel">
      <header>Delegation orchestration</header>
      <article>
        <span>Orchestration status</span>
        <strong class="status-error">unavailable</strong>
      </article>
      <p class="muted">${escapeHtml(o.unavailable)}</p>
    </section>`;
  }
  const modeButtons = ORCHESTRATION_MODES.map((mode) => (
    `<button type="button" class="chip-toggle${mode === o.mode ? " active" : ""}" data-orch-mode="${mode}">${escapeHtml(mode)}</button>`
  )).join("");
  const quotaOptions = QUOTA_STRATEGIES.map((strategy) => (
    `<option value="${strategy}"${strategy === o.quota_strategy ? " selected" : ""}>${escapeHtml(strategy.replace("_", " "))}</option>`
  )).join("");
  const cloud = o.cloud_status || {};
  const local = o.local_status || {};
  // Three explicit states, never a hidden/blank one: Connected (reachable and
  // authenticated), Not connected (reachable but rejected/unauthenticated),
  // Unavailable (SDK/CLI missing or unreachable), plus "not checked yet".
  let authTone = "warning";
  let authLabel = "not checked yet";
  if (cloud.available === true && cloud.authenticated === true) {
    authTone = "success";
    authLabel = "connected";
  } else if (cloud.available === false && cloud.authenticated === false) {
    authTone = "error";
    authLabel = "not connected";
  } else if (cloud.available === false) {
    authTone = "error";
    authLabel = "unavailable";
  }
  const localTone = local.available === true ? "success" : local.available === false ? "error" : "warning";
  const localLabel = local.available === null || local.available === undefined
    ? "not checked yet"
    : local.available ? "reachable" : "unavailable";
  const models = Array.isArray(cloud.models) ? cloud.models : [];
  const modelLabel = cloud.reasoning_model
    ? `${cloud.reasoning_model}${models.length ? ` (${models.length} available)` : ""}`
    : (models.length ? `${models.length} available` : "unavailable");
  const telemetry = o.telemetry || {};
  const statRow = (label, value) => (
    `<article><span>${escapeHtml(label)}</span><strong>${value === null || value === undefined ? "--" : `${value}%`}</strong></article>`
  );
  return `
    <section class="status-resource-stack" id="orchestrationPanel">
      <header>Delegation orchestration</header>
      <article>
        <span>Delegation route</span>
        <strong>${escapeHtml(o.mode || "--")}</strong>
      </article>
      <div class="orchestration-modes">${modeButtons}</div>
      <article>
        <span>Quota strategy</span>
        <select id="orchQuotaSelect">${quotaOptions}</select>
      </article>
      <p class="muted">These controls route background harness decisions through Copilot. They do not select the assistant's OpenRouter conversation model.</p>
      <article>
        <span>Copilot (${escapeHtml(o.cloud_provider || "copilot")})</span>
        <strong>${escapeHtml(authLabel)}</strong>
        <i class="status-${authTone}">${escapeHtml(authTone)}</i>
        <button type="button" id="orchCheckAuthBtn" class="link-button">Check now</button>
      </article>
      <article>
        <span>Cloud model</span>
        <strong>${escapeHtml(modelLabel)}</strong>
      </article>
      <article>
        <span>Local provider (${escapeHtml(o.local_provider || "local")})</span>
        <strong>${escapeHtml(localLabel)}</strong>
        <i class="status-${localTone}">${escapeHtml(localTone)}</i>
      </article>
      <div class="orchestration-stats">
        ${statRow("Local resolution", telemetry.local_resolution_pct)}
        ${statRow("Cloud escalation", telemetry.cloud_escalation_pct)}
        ${statRow("Routing failures", telemetry.routing_failure_pct)}
        ${statRow("Fallback rate", telemetry.fallback_pct)}
      </div>
      <details class="orchestration-events" open>
        <summary>Recent routing decisions</summary>
        ${orchestrationEventsHtml(o.recent_events)}
      </details>
    </section>`;
}

// The status view re-renders on every poll, but the orchestration payload has
// its own endpoint -- without this the panel would only ever load when the
// Status nav button was clicked, so arriving there by page reload (or just
// sitting on it) left it stuck on "Loading...".
let orchestrationLoadedAt = 0;
let orchestrationLoading = false;
const ORCHESTRATION_REFRESH_MS = 5000;

function maybeRefreshOrchestration() {
  if (orchestrationLoading) return;
  const statusVisible = !$("statusView")?.hidden;
  if (!statusVisible) return;
  const stale = Date.now() - orchestrationLoadedAt > ORCHESTRATION_REFRESH_MS;
  if (!state.orchestration || stale) loadOrchestrationStatus();
}

function orchestrationEventsHtml(events) {
  if (!events || !events.length) {
    return '<p class="muted">No routing decisions recorded yet.</p>';
  }
  const rows = events.map((e) => {
    const when = e.timestamp ? new Date(e.timestamp * 1000).toLocaleTimeString() : "";
    if (e.stage === "route") {
      const harnessChange = e.original_harness && e.original_harness !== e.harness
        ? `${escapeHtml(e.original_harness)} &rarr; ${escapeHtml(e.harness)}`
        : escapeHtml(e.harness || "--");
      const risk = typeof e.risk_score === "number" ? e.risk_score.toFixed(2) : "--";
      const routeLatency = typeof e.route_latency_ms === "number" ? `${Math.round(e.route_latency_ms)}ms` : "--";
      return `<li class="orch-event orch-event-route">
        <span class="orch-event-time">${when}</span>
        <span class="status-pill agent-state${e.route === "cloud" ? " busy" : ""}"><span></span><em>${escapeHtml(e.route || "?")}</em></span>
        <strong>${harnessChange}</strong>
        <span class="muted">risk ${risk} &middot; ${routeLatency}</span>
        ${e.reason ? `<p class="orch-event-reason" title="${escapeHtml(e.reason)}">${escapeHtml(e.reason)}</p>` : ""}
      </li>`;
    }
    const outcomeTone = e.outcome === "success" ? "success" : e.outcome === "failed" ? "error" : "warning";
    return `<li class="orch-event orch-event-outcome">
      <span class="orch-event-time">${when}</span>
      <b class="status-${outcomeTone}">${escapeHtml(e.outcome || "?")}</b>
      <strong>${escapeHtml(e.harness || "--")}</strong>
      <span class="muted">${e.route ? `via ${escapeHtml(e.route)}` : ""}${e.fallback ? " (fallback)" : ""}</span>
    </li>`;
  }).join("");
  return `<ul class="orchestration-event-list">${rows}</ul>`;
}

function bindOrchestrationControls() {
  document.querySelectorAll("[data-orch-mode]").forEach((button) => {
    button.addEventListener("click", async () => {
      await post("set_orchestration_mode", { mode: button.dataset.orchMode });
      await loadOrchestrationStatus();
    });
  });
  // Dynamically rendered (no static placeholder in index.html), so looked up
  // via getElementById directly rather than the $() shorthand reserved for
  // static ids (see tests/test_web_layout_v3.py).
  const quotaSelect = document.getElementById("orchQuotaSelect");
  if (quotaSelect) {
    quotaSelect.addEventListener("change", async () => {
      await post("set_quota_strategy", { strategy: quotaSelect.value });
      await loadOrchestrationStatus();
    });
  }
  const checkAuthBtn = document.getElementById("orchCheckAuthBtn");
  if (checkAuthBtn) {
    checkAuthBtn.addEventListener("click", async () => {
      checkAuthBtn.disabled = true;
      try {
        await post("check_copilot_auth");
        // The probe runs on the session loop; give it a moment before polling.
        setTimeout(() => loadOrchestrationStatus(), 1500);
      } finally {
        checkAuthBtn.disabled = false;
      }
    });
  }
}

async function loadOrchestrationStatus() {
  orchestrationLoading = true;
  try {
    const response = await fetch("/api/orchestration");
    if (!response.ok) {
      // Never leave the panel on "Loading..." -- a silent return here is what
      // made a 500 look like an endless load. Show what actually happened.
      let detail = `HTTP ${response.status}`;
      try {
        const body = await response.json();
        if (body?.error?.message) detail = `${detail}: ${body.error.message}`;
      } catch (_ignored) { /* non-JSON error body */ }
      state.orchestration = { unavailable: detail };
    } else {
      state.orchestration = await response.json();
    }
  } catch (error) {
    state.orchestration = { unavailable: error?.message || "request failed" };
  }
  orchestrationLoading = false;
  orchestrationLoadedAt = Date.now();
  renderStatusDashboard(state.status || {});
}

function renderMemory() {
  const rows = currentMemoryRows();
  $("diaryCount").textContent = state.memories.short.length;
  $("nodeCount").textContent = state.memories.semantic.length;
  const list = $("memoryList");
  list.innerHTML = "";
  if (
    state.selectedMemory &&
    state.selectedMemory.source !== "hub" &&
    !rows.some((row) => row.id === state.selectedMemory?.id && row.scope === state.selectedMemory?.scope)
  ) {
    state.selectedMemory = null;
  }
  $("memoryLayout")?.classList.toggle("has-selection", Boolean(state.selectedMemory));
  renderMemoryDetail();
  if (!rows.length) {
    list.innerHTML = '<div class="empty-state"><strong>No memories match.</strong><span>Change tab, tree filter, or search text.</span></div>';
    return;
  }
  rows.forEach((row) => {
    const card = document.createElement("button");
    card.type = "button";
    const selected = state.selectedMemory?.id === row.id && state.selectedMemory?.scope === row.scope;
    card.className = `memory-card${selected ? " active" : ""}`;
    card.setAttribute("aria-pressed", String(selected));
    card.innerHTML = `<h4>${escapeHtml(memoryTitle(row))}</h4><p>${escapeHtml(row.text)}</p><div class="tag-row"><span class="tag">${escapeHtml(memoryScopeLabel(row))}</span><span class="tag">${escapeHtml(memoryScore(row))}</span></div>`;
    card.addEventListener("click", () => {
      state.selectedMemory = row;
      renderMemory();
      $("memoryList").querySelector(".memory-card.active")?.focus();
    });
    list.appendChild(card);
  });
}

function currentMemoryRows() {
  const active = document.querySelector(".tab.active")?.dataset.memoryTab || "transcript";
  const filter = document.querySelector(".tree-item.active")?.dataset.memoryFilter || "all";
  const query = ($("memorySearch")?.value || "").trim().toLowerCase();
  let rows = active === "knowledge" || active === "pinned" ? state.memories.semantic : state.memories.short;
  if (active === "pinned") rows = rows.filter(isPinnedMemory);
  if (filter === "short") rows = rows.filter((row) => row.scope === "short");
  if (filter === "semantic") rows = rows.filter((row) => row.scope === "semantic");
  if (filter === "pinned") rows = rows.filter(isPinnedMemory);
  if (query) rows = rows.filter((row) => `${row.label || ""} ${row.text || ""} ${row.source || ""}`.toLowerCase().includes(query));
  return rows;
}

function normalizeMemoryRow(row, scope) {
  if (typeof row === "string") {
    return { id: row, scope: scope === "semantic" ? "semantic" : "short", source: scope === "semantic" ? "semantic" : "transcript", label: scope === "semantic" ? "Memory" : "Transcript", text: row, score: null };
  }
  const source = row.source || row.metadata?.source || (scope === "semantic" ? "semantic" : "transcript");
  return {
    id: row.id || row.memory_id || `${scope || "memory"}-${row.text || row.content || row.summary || ""}`,
    scope: row.scope || (scope === "semantic" ? "semantic" : "short"),
    source,
    role: row.role || "",
    label: row.label || row.role || row.id || "",
    text: String(row.text || row.memory || row.content || row.summary || ""),
    score: row.score ?? null,
    metadata: row.metadata || {},
  };
}

function isPinnedMemory(row) {
  return ["manual_gui", "multimodal_prompt"].includes(row.source);
}

function memoryTitle(row) {
  if (row.scope === "short") return row.label || "Transcript";
  return row.label || row.id || "Semantic memory";
}

function memoryScopeLabel(row) {
  if (row.scope === "short") return "Transcript";
  if (isPinnedMemory(row)) return "Pinned fact";
  return row.source === "session" ? "Unavailable" : "Knowledge";
}

function memoryScore(row) {
  return typeof row.score === "number" ? row.score.toFixed(2) : "local";
}

let hubForgetButton = null;

function ensureHubForgetButton() {
  if (!hubForgetButton) {
    hubForgetButton = document.createElement("button");
    hubForgetButton.type = "button";
    hubForgetButton.className = "button destructive hub-memory-forget";
    hubForgetButton.textContent = "Forget (clears full correction history)";
    $("memoryDetailText")?.insertAdjacentElement("afterend", hubForgetButton);
  }
  return hubForgetButton;
}

function renderMemoryDetail() {
  const hubForgetBtn = ensureHubForgetButton();
  if (state.selectedMemory?.source === "hub") {
    const memory = state.selectedMemory;
    $("memoryDetailTitle").textContent = memory.subject || "Memory";
    const nodes = [document.createTextNode(memory.value || "(no value recorded -- forgotten)")];
    for (const [label, value] of window.RapConversation.memoryDetailFields(memory)) {
      nodes.push(document.createElement("br"));
      const field = document.createElement("span");
      field.textContent = `${label}: ${value}`;
      nodes.push(field);
    }
    $("memoryDetailText").replaceChildren(...nodes);
    $("memoryDeleteBtn").disabled = true;
    hubForgetBtn.hidden = false;
    hubForgetBtn.disabled = memory.status === "forgotten";
    hubForgetBtn.onclick = () => forgetHubMemory(memory.memory_id);
    return;
  }
  hubForgetBtn.hidden = true;
  if (!state.selectedMemory) {
    $("memoryDetailTitle").textContent = "Memory";
    $("memoryDetailText").textContent = "Select a row to inspect its source, scope, and text.";
    $("memoryDeleteBtn").disabled = true;
    return;
  }
  const row = state.selectedMemory;
  $("memoryDetailTitle").textContent = memoryTitle(row);
  $("memoryDetailText").textContent = `${row.text}\n\nScope: ${memoryScopeLabel(row)}\nSource: ${row.source || "local"}${row.id ? `\nID: ${row.id}` : ""}`;
  $("memoryDeleteBtn").disabled = row.scope !== "semantic" || !row.id;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}

function sendPayload() {
  return {
    prompt: $("messageInput").value,
    notes: $("notesInput").value,
    voiceDraft: state.voiceDraft,
    attachments: state.attachments,
  };
}

function clearComposer() {
  $("messageInput").value = "";
  $("notesInput").value = "";
  state.voiceDraft = "";
  $("voiceDraftLabel").textContent = "Voice transcript appears here when context is held.";
  state.attachments = [];
  renderAttachments();
  post("context_active", { active: false });
}

async function sendMessage() {
  if (state.sending) return;
  const payload = sendPayload();
  if (!payload.prompt.trim() && !payload.notes.trim() && !payload.voiceDraft.trim() && !payload.attachments.length) return;
  state.sending = true;
  $("sendBtn").disabled = true;
  try {
    await post("send", payload);
    clearComposer();
  } finally {
    state.sending = false;
    $("sendBtn").disabled = false;
  }
}

function delegateMessage() {
  const payload = sendPayload();
  if (!payload.prompt.trim() && !payload.notes.trim() && !payload.voiceDraft.trim() && !payload.attachments.length) return;
  post("delegate", payload);
  clearComposer();
}

function ttsSettingsPayload() {
  return {
    provider: $("settingsTtsProviderSelect").value,
    voice: $("settingsVoiceSelect").value,
    model: $("settingsCoquiModelSelect").value,
    speaker: $("settingsCoquiSpeakerSelect").value,
    language: $("settingsCoquiLanguageSelect").value,
    device: $("settingsCoquiDeviceSelect").value,
  };
}

function applyTtsSettings() {
  post("tts", ttsSettingsPayload());
}

function renderAttachments() {
  const list = $("attachmentList");
  list.innerHTML = "";
  state.attachments.forEach((item, index) => {
    const pill = document.createElement("span");
    pill.className = "attachment-pill";
    pill.innerHTML = `<span>${escapeHtml(item.reference)}</span><button type="button" aria-label="Remove attachment">x</button>`;
    pill.querySelector("button").addEventListener("click", () => {
      state.attachments.splice(index, 1);
      renderAttachments();
      post("context_active", { active: hasContextDraft() });
    });
    list.appendChild(pill);
  });
}

function hasContextDraft() {
  return Boolean($("messageInput").value.trim() || $("notesInput").value.trim() || state.attachments.length);
}

async function fetchCliDiagnostics() {
  const codex = $("setupCodexStatus");
  const claude = $("setupClaudeStatus");
  if (!codex || !claude) return;
  codex.textContent = "Checking...";
  claude.textContent = "Checking...";
  codex.className = "status-warning";
  claude.className = "status-warning";
  try {
    const response = await fetch('/api/cli-diagnostics');
    const data = await response.json();
    
    const codexData = data.cli_agents["codex"];
    if (codexData && codexData.status.available) {
        if (codexData.status.auth_ok) {
            codex.textContent = `Ready (${codexData.status.version})`;
            codex.className = "status-success";
        } else {
            codex.textContent = codexData.status.error || "Auth failed";
            codex.className = "status-error";
        }
    } else {
        codex.textContent = codexData?.status?.error || "Not found";
        codex.className = "status-error";
    }

    const claudeData = data.cli_agents["claude-code"];
    if (claudeData && claudeData.status.available) {
        if (claudeData.status.auth_ok) {
            claude.textContent = `Ready (${claudeData.status.version})`;
            claude.className = "status-success";
        } else {
            claude.textContent = claudeData.status.error || "Auth failed";
            claude.className = "status-error";
        }
    } else {
        claude.textContent = claudeData?.status?.error || "Not found";
        claude.className = "status-error";
    }
  } catch (e) {
    codex.textContent = "Error";
    codex.className = "status-error";
    claude.textContent = "Error";
    claude.className = "status-error";
  }
}

function navigateTo(view) {
  document.querySelector(`.nav-link[data-view="${view}"]`)?.click();
}

function commandPaletteItems() {
  const items = [];

  [
    ["control", "Control Center"],
    ["agents", "Agents"],
    ["personas", "Personas"],
    ["memory", "Memory"],
    ["setup", "Setup"],
    ["status", "Status"],
    ["settings", "Settings"],
  ].forEach(([view, label]) => {
    items.push({ id: `nav:${view}`, group: "Navigate", label, hint: "Open panel", action: () => navigateTo(view) });
  });

  items.push(
    { id: "action:focus-message", group: "Actions", label: "Focus message", hint: "Ctrl L", action: () => $("messageInput").focus() },
    { id: "action:toggle-mic", group: "Actions", label: "Toggle mic", hint: "Ctrl M", action: () => inputControls.run("mute", { muted: !state.status?.muted }) },
    { id: "action:toggle-layout", group: "Actions", label: "Switch to Stage/Console layout", hint: "Ctrl Shift A", action: toggleLayout },
    { id: "action:cycle-voice-mode", group: "Actions", label: "Cycle voice mode", hint: "", action: () => inputControls.run("voice_mode", { mode: nextMode(state.status?.voiceMode, state.status?.mode) }) },
    { id: "action:new-chat", group: "Actions", label: "New chat", hint: "", action: () => { post("restart_chat"); } },
    { id: "action:refresh-memory", group: "Actions", label: "Refresh memory", hint: "", action: () => { navigateTo("memory"); post("refresh_memory", { query: $("memorySearch").value }); } },
    { id: "action:export-diagnostics", group: "Actions", label: "Export diagnostics", hint: "", action: () => post("export_diagnostics") },
    { id: "action:start-ollama", group: "Actions", label: "Start Ollama", hint: "", action: () => post("start_ollama") },
    { id: "action:free-vram", group: "Actions", label: "Free VRAM", hint: "", action: () => post("free_vram") },
    { id: "action:open-providers", group: "Actions", label: "Open models & providers", hint: "", action: () => { navigateTo("settings"); document.querySelector('[data-settings-section="providers"]')?.click(); } },
    { id: "action:test-providers", group: "Actions", label: "Test providers", hint: "", action: () => { navigateTo("settings"); document.querySelector('[data-settings-section="providers"]')?.click(); (state.providers?.providers || []).forEach((provider) => post("provider_test", { id: provider.id })); } },
  );

  (state.status?.personas || []).forEach((persona) => {
    items.push({
      id: `persona:${persona.name}`,
      group: "Personas",
      label: persona.name,
      hint: compactText(persona.description || persona.effectiveModel || "", "Persona"),
      action: () => {
        navigateTo("personas");
        state.selectedPersona = persona.name;
        state.personaOriginal = null;
        loadPersonaEditor(persona);
        post("persona", { name: persona.name });
      },
    });
  });

  allAgentJobs().slice(0, 20).forEach((job) => {
    items.push({
      id: `agent-job:${job.job_id}`,
      group: "Agent Jobs",
      label: compactText(job.task || job.summary || job.agent || "Agent job", "Agent job"),
      hint: `${job.agent || "agent"} · ${job.status || job.state || "unknown"}`,
      action: () => {
        navigateTo("agents");
        state.selectedAgentJobId = job.job_id;
        renderAgentJobList();
        renderAgentDetail();
      },
    });
  });

  [...state.memories.short, ...state.memories.semantic].slice(0, 20).forEach((row, index) => {
    const label = compactText(row.text || row.label || "", "Memory");
    if (!label) return;
    items.push({
      id: `memory:${row.scope || "short"}:${row.id ?? index}`,
      group: "Memory",
      label,
      hint: row.scope === "semantic" ? "Semantic memory" : "Short-term memory",
      action: () => {
        navigateTo("memory");
        const query = (row.label || row.text || "").slice(0, 60);
        $("memorySearch").value = query;
        renderMemory();
        post("refresh_memory", { query });
      },
    });
  });

  return items;
}

function filteredPaletteItems() {
  const query = ($("paletteInput")?.value || "").trim().toLowerCase();
  const items = commandPaletteItems();
  if (!query) return items;
  return items.filter((item) => `${item.label} ${item.hint || ""} ${item.group}`.toLowerCase().includes(query));
}

function renderCommandPalette() {
  const results = $("paletteResults");
  if (!results) return;
  const items = filteredPaletteItems();
  if (state.paletteIndex >= items.length) state.paletteIndex = Math.max(0, items.length - 1);
  results.innerHTML = "";
  if (!items.length) {
    $("paletteInput").removeAttribute("aria-activedescendant");
    results.innerHTML = '<div class="empty-state"><strong>No matches.</strong><span>Try a different search.</span></div>';
    return;
  }
  let currentGroup = null;
  items.forEach((item, index) => {
    if (item.group !== currentGroup) {
      currentGroup = item.group;
      const heading = document.createElement("p");
      heading.className = "palette-group";
      heading.setAttribute("role", "presentation");
      heading.textContent = currentGroup;
      results.appendChild(heading);
    }
    const button = document.createElement("button");
    button.type = "button";
    button.id = `paletteOption${index}`;
    button.tabIndex = -1;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(index === state.paletteIndex));
    button.className = `palette-result${index === state.paletteIndex ? " active" : ""}`;
    button.innerHTML = `<span>${escapeHtml(item.label)}</span>${item.hint ? `<em>${escapeHtml(item.hint)}</em>` : ""}`;
    if (item.group === "Personas") button.dataset.actor = "persona";
    if (item.group === "Agent Jobs") button.dataset.actor = "harness";
    const navigationIcon = { control: "home", agents: "agents", personas: "persona", memory: "memory", setup: "terminal", status: "activity", settings: "settings" }[item.id.replace("nav:", "")];
    button.prepend(window.RapIcons.node(navigationIcon || ({ Personas: "persona", "Agent Jobs": "agents", Memory: "memory" })[item.group] || "terminal"));
    button.addEventListener("mouseenter", () => {
      state.paletteIndex = index;
      results.querySelectorAll(".palette-result").forEach((option, optionIndex) => {
        option.classList.toggle("active", optionIndex === index);
        option.setAttribute("aria-selected", String(optionIndex === index));
      });
      $("paletteInput").setAttribute("aria-activedescendant", button.id);
    });
    button.addEventListener("click", () => runPaletteItem(item));
    results.appendChild(button);
  });
  $("paletteInput").setAttribute("aria-activedescendant", `paletteOption${state.paletteIndex}`);
}

function runPaletteItem(item) {
  closeCommandPalette();
  item.action();
}

function openCommandPalette(initialQuery = "") {
  const palette = $("commandPalette");
  if (!palette) return;
  state.paletteOpener = document.activeElement instanceof HTMLElement ? document.activeElement : $("paletteOpenBtn");
  palette.classList.remove("hidden");
  palette.setAttribute("aria-hidden", "false");
  $("paletteInput").setAttribute("aria-expanded", "true");
  uiShell.setModalState({ shell: document.querySelector(".app-shell"), body: document.body, open: true, opener: state.paletteOpener });
  state.paletteIndex = 0;
  $("paletteInput").value = initialQuery;
  renderCommandPalette();
  $("paletteInput").focus();
}

function closeCommandPalette() {
  const palette = $("commandPalette");
  if (!palette || palette.classList.contains("hidden")) return;
  palette.classList.add("hidden");
  palette.setAttribute("aria-hidden", "true");
  $("paletteInput").setAttribute("aria-expanded", "false");
  uiShell.setModalState({ shell: document.querySelector(".app-shell"), body: document.body, open: false, opener: state.paletteOpener || $("paletteOpenBtn") });
  state.paletteOpener = null;
}

function isCommandPaletteOpen() {
  return !$("commandPalette")?.classList.contains("hidden");
}

const SETUP_MODEL_SUMMARIES = [
  "Tiny · ~75MB · ~1GB VRAM · fastest",
  "Base · ~145MB · ~1GB VRAM · balanced",
  "Small · ~465MB · ~2GB VRAM · accurate",
  "Medium · ~1.5GB · ~5GB VRAM · highest accuracy",
];
let responsiveDisclosureModes = { health: null, activity: null };

function renderSetupStep(index) {
  const steps = [...document.querySelectorAll(".wizard-step")];
  state.setupStep = Math.max(0, Math.min(index, steps.length - 1));
  steps.forEach((step, stepIndex) => { step.open = stepIndex === state.setupStep; });
  $("setupBackBtn").disabled = state.setupStep === 0;
  $("setupNextBtn").textContent = state.setupStep === steps.length - 1 ? "Finish" : "Next";
  $("setupProgress").textContent = state.setupStep === steps.length - 1 ? "Ready to finish review" : `Step ${state.setupStep + 1} of ${steps.length}`;
}

function selectSetupLanguage(multilingual) {
  $("setupEnglishBtn").classList.toggle("selected", !multilingual);
  $("setupMultilingualBtn").classList.toggle("selected", multilingual);
  $("setupEnglishBtn").setAttribute("aria-pressed", String(!multilingual));
  $("setupMultilingualBtn").setAttribute("aria-pressed", String(multilingual));
}

function syncResponsiveDisclosures() {
  responsiveDisclosureModes = uiShell.applyResponsiveDisclosures({
    width: window.innerWidth,
    health: $("healthCluster"),
    activity: document.querySelector(".activity-panel"),
    previous: responsiveDisclosureModes,
  });
}

function bind() {
  window.addEventListener("rap:avatar-ready", syncAvatarRuntime);
  window.addEventListener("resize", syncResponsiveDisclosures);
  window.addEventListener("pageshow", syncResponsiveDisclosures);
  syncResponsiveDisclosures();
  requestAnimationFrame(syncResponsiveDisclosures);
  window.addEventListener("rap:avatar-collapse", (event) => {
    const collapsed = Boolean(event.detail?.collapsed);
    $('avatarSettingCollapsed').value = String(collapsed);
    void saveAvatarSettings({ panelCollapsed: collapsed });
  });
  $('avatarSettingsSaveBtn').addEventListener('click', () => void saveAvatarSettings());
  document.querySelectorAll(".nav-link").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".nav-link").forEach((item) => {
        item.classList.remove("active");
        item.removeAttribute("aria-current");
      });
      document.querySelectorAll(".view").forEach((item) => {
        item.classList.remove("active");
        item.hidden = true;
      });
      button.classList.add("active");
      button.setAttribute("aria-current", "page");
      const activeView = $(`${button.dataset.view}View`);
      activeView.hidden = false;
      activeView.classList.add("active");
      $("appTitle").textContent = uiShell.viewTitle(button.dataset.view);
      if (button.dataset.view === "memory") post("refresh_memory", { query: $("memorySearch").value });
      if (button.dataset.view === "agents") loadAgentsPage().catch((error) => showAgentPromptNotice(`Agents refresh failed: ${error.message}`, false));
      if (button.dataset.view === "status") loadOrchestrationStatus();
    });
  });
  $("muteBtn").addEventListener("click", () => inputControls.run("mute", { muted: !state.status?.muted }));
  $("modeBtn").addEventListener("click", () => inputControls.run("voice_mode", {
    mode: nextMode(state.status?.voiceMode, state.status?.mode),
  }));
  $("pttBtn").addEventListener("pointerdown", (event) => {
    event.currentTarget.setPointerCapture?.(event.pointerId);
    pttControl.start();
  });
  $("pttBtn").addEventListener("pointerup", pttControl.stop);
  $("pttBtn").addEventListener("pointercancel", pttControl.cancel);
  $("pttBtn").addEventListener("lostpointercapture", pttControl.cancel);
  $("pttBtn").addEventListener("keydown", pttControl.keyDown);
  $("pttBtn").addEventListener("keyup", pttControl.keyUp);
  window.addEventListener("blur", pttControl.cancel);
  $("personaSelect").addEventListener("change", (event) => post("persona", { name: event.target.value }));
  $("toolSelect").addEventListener("change", (event) => post("tool_user", { backend: event.target.value }));
  $("modelSelect").addEventListener("change", (event) => post("model", { model: event.target.value }));
  $("voiceSelect").addEventListener("change", (event) => post("voice", { voice: event.target.value }));
  $("settingsPersonaSelect").addEventListener("change", (event) => post("persona", { name: event.target.value }));
  $("settingsToolSelect").addEventListener("change", (event) => post("tool_user", { backend: event.target.value }));
  $("settingsVoiceModeSelect").addEventListener("change", (event) => {
    const requested = event.target.value;
    event.target.value = state.status?.voiceMode || "free_talk";
    inputControls.run("voice_mode", { mode: requested });
  });
  $("settingsModelSelect").addEventListener("change", (event) => post("model", { model: event.target.value }));
  $("settingsVoiceSelect").addEventListener("change", applyTtsSettings);
  ["settingsTtsProviderSelect", "settingsCoquiModelSelect", "settingsCoquiSpeakerSelect", "settingsCoquiLanguageSelect", "settingsCoquiDeviceSelect"].forEach((id) => {
    $(id).addEventListener("change", applyTtsSettings);
  });
  $("settingsCoquiRefreshBtn").addEventListener("click", () => post("tts_refresh"));
  // Previews carry the picked voice rather than the saved one, so a voice can
  // be heard before it is committed anywhere.
  $("settingsTestVoiceBtn").addEventListener("click", () => post("tts_test", ttsSettingsPayload()));
  $("voiceTestBtn").addEventListener("click", () => post("tts_test", { voice: $("voiceSelect").value }));
  $("personaTestVoiceBtn").addEventListener("click", async () => {
    const persona = personaFormPayload();
    const data = await post("tts_test", {
      provider: persona.voiceBackend,
      voice: persona.voice,
      model: persona.voiceModel,
      speaker: persona.coquiSpeaker,
      language: persona.coquiLanguage,
      device: persona.coquiDevice,
    });
    showPersonaNotice(data.message || data.error || "Test voice queued.", data.ok !== false);
  });
  $("sendBtn").addEventListener("click", sendMessage);
  $("delegateBtn").addEventListener("click", delegateMessage);
  $("stopAllBtn").addEventListener("click", async () => {
    $("stopAllBtn").disabled = true;
    try { await post("cancel_all_agents"); }
    finally { $("stopAllBtn").disabled = false; }
  });
  $("messageInput").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      sendMessage();
    }
  });
  ["messageInput", "notesInput"].forEach((id) => $(id).addEventListener("input", () => post("context_active", { active: hasContextDraft() })));
  $("contextToggle").addEventListener("click", () => $("contextDrawer").classList.toggle("hidden"));
  $("addAttachmentBtn").addEventListener("click", () => {
    const reference = $("attachmentRef").value.trim();
    if (!reference) return;
    state.attachments.push({ reference, note: $("attachmentNote").value.trim() });
    $("attachmentRef").value = "";
    $("attachmentNote").value = "";
    renderAttachments();
    post("context_active", { active: true });
  });
  $("approveBtn").addEventListener("click", () => {
    if (state.activeConfirm) post("approve", { token: state.activeConfirm.token });
    state.activeConfirm = null;
    renderConfirm();
  });
  $("denyBtn").addEventListener("click", () => {
    if (state.activeConfirm) post("deny", { token: state.activeConfirm.token });
    state.activeConfirm = null;
    renderConfirm();
  });
  $("restartChatBtn").addEventListener("click", () => { post("restart_chat"); });
  $("freeVramBtn").addEventListener("click", () => post("free_vram"));
  $("startOllamaBtn").addEventListener("click", () => post("start_ollama"));
  $("diagnosticsBtn").addEventListener("click", () => post("export_diagnostics"));
  $("rebootBtn").addEventListener("click", () => post("reboot_session"));
  $("operationsDisclosure").addEventListener("toggle", (event) => {
    event.currentTarget.querySelector("summary")?.setAttribute(
      "aria-expanded", String(event.currentTarget.open)
    );
  });
  $("settingsMuteBtn").addEventListener("click", () => inputControls.run("mute", { muted: !state.status?.muted }));
  $("settingsRestartBtn").addEventListener("click", () => { post("restart_chat"); });
  $("settingsMemoryBtn").addEventListener("click", () => post("refresh_memory", { query: $("memorySearch").value }));
  $("settingsDiagnosticsBtn").addEventListener("click", () => post("export_diagnostics"));
  $("settingsOllamaBtn").addEventListener("click", () => post("start_ollama"));
  $("settingsVramBtn").addEventListener("click", () => post("free_vram"));
  $("settingsRebootBtn").addEventListener("click", () => post("reboot_session"));
  $("agentRefreshBtn").addEventListener("click", () => loadAgentsPage().catch((error) => showAgentPromptNotice(`Agents refresh failed: ${error.message}`, false)));
  $("agentMachinesCheckBtn")?.addEventListener("click", async () => {
    const button = $("agentMachinesCheckBtn");
    button.disabled = true;
    button.textContent = "Checking...";
    try {
      const data = await post("check_machines");
      // Discovery runs on the session loop; give a sleeping host a moment to
      // answer before showing what changed.
      await new Promise((resolve) => setTimeout(resolve, 2500));
      await loadAgentsPage();
      if (data.error) showAgentPromptNotice(data.error, false);
    } catch (error) {
      showAgentPromptNotice(`Machine check failed: ${error.message}`, false);
    } finally {
      button.disabled = false;
      button.textContent = "Check now";
    }
  });
  $("agentPromptSaveBtn").addEventListener("click", saveAgentPrompts);
  $("refreshCliBtn").addEventListener("click", fetchCliDiagnostics);
  $("statusRefreshBtn").addEventListener("click", () => { renderStatus(); fetchCliDiagnostics(); });
  $("setupEnglishBtn").addEventListener("click", () => selectSetupLanguage(false));
  $("setupMultilingualBtn").addEventListener("click", () => selectSetupLanguage(true));
  selectSetupLanguage(false);
  document.querySelectorAll(".wizard-step").forEach((step, index) => {
    step.querySelector("summary").addEventListener("click", (event) => {
      event.preventDefault();
      renderSetupStep(index);
    });
  });
  $("setupModelRange").addEventListener("input", (event) => {
    $("setupModelSummary").textContent = SETUP_MODEL_SUMMARIES[Number(event.target.value)] || SETUP_MODEL_SUMMARIES[0];
  });
  $("setupBackBtn").addEventListener("click", () => renderSetupStep(state.setupStep - 1));
  $("setupNextBtn").addEventListener("click", () => {
    const finalStep = document.querySelectorAll(".wizard-step").length - 1;
    if (state.setupStep < finalStep) renderSetupStep(state.setupStep + 1);
    else $("setupProgress").textContent = "Review complete · no changes applied";
  });
  renderSetupStep(0);
  renderMemory();
  renderPersonaPage({ personas: [] });

  $("memorySearch").addEventListener("input", (event) => { renderMemory(); post("refresh_memory", { query: event.target.value }); });
  $("memoryPinBtn").addEventListener("click", async () => {
    const text = $("memoryPinInput").value.trim();
    if (!text) return;
    $("memoryPinInput").value = "";
    await post("memory_add", { text });
  });
  $("memoryPinInput").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      $("memoryPinBtn").click();
    }
  });
  $("memoryDeleteBtn").addEventListener("click", () => {
    if (state.selectedMemory?.scope === "semantic" && state.selectedMemory.id && confirm("Delete selected semantic memory?")) {
      post("memory_delete", { id: state.selectedMemory.id });
      state.selectedMemory = null;
      renderMemory();
    }
  });
  $("memoryForgetShortBtn").addEventListener("click", () => {
    if (confirm("Clear short-term transcript memory?")) post("memory_forget_short");
  });
  $("memoryForgetSemanticBtn").addEventListener("click", () => {
    if (confirm("Delete all semantic memories?")) post("memory_forget_semantic");
  });
  $("personaSearch").addEventListener("input", () => renderPersonaList(state.status || { personas: [] }));
  ["personaEditName", "personaEditDescription", "personaEditPrompt", "personaEditModel", "personaEditVoice", "personaEditVoiceBackend", "personaEditVoiceModel", "personaEditCoquiSpeaker", "personaEditCoquiLanguage", "personaEditCoquiDevice", "personaEditToolUser"].forEach((id) => {
    $(id).addEventListener("input", renderPersonaPreview);
    $(id).addEventListener("change", renderPersonaPreview);
  });
  $("newPersonaBtn").addEventListener("click", async () => {
    const data = await post("persona_create", { source: state.selectedPersona || state.status?.persona });
    showPersonaNotice(data.message || data.error || "Created.", Boolean(data.ok));
    if (data.ok) state.selectedPersona = data.status?.persona;
  });
  $("duplicatePersonaBtn").addEventListener("click", async () => {
    const data = await post("persona_duplicate", { name: state.selectedPersona || state.status?.persona });
    showPersonaNotice(data.message || data.error || "Duplicated.", Boolean(data.ok));
    if (data.ok) state.selectedPersona = data.status?.persona;
  });
  $("deletePersonaBtn").addEventListener("click", async () => {
    const name = state.selectedPersona || state.status?.persona;
    if (!name || !confirm(`Delete or reset ${name}?`)) return;
    const data = await post("persona_delete", { name });
    showPersonaNotice(data.message || data.error || "Deleted.", Boolean(data.ok));
    if (data.ok) state.selectedPersona = data.status?.persona;
  });
  $("revertPersonaBtn").addEventListener("click", () => loadPersonaEditor(selectedPersonaRecord()));
  $("savePersonaBtn").addEventListener("click", savePersona);
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((item) => {
        item.classList.remove("active");
        item.setAttribute("aria-pressed", "false");
      });
      tab.classList.add("active");
      tab.setAttribute("aria-pressed", "true");
      if (tab.dataset.memoryTab === "transcript") {
        document.querySelector('.tree-item[data-memory-filter="short"]')?.click();
      } else if (tab.dataset.memoryTab === "pinned") {
        document.querySelector('.tree-item[data-memory-filter="pinned"]')?.click();
      } else {
        document.querySelector('.tree-item[data-memory-filter="semantic"]')?.click();
      }
      state.selectedMemory = null;
      renderMemory();
    });
  });
  document.querySelectorAll(".tree-item").forEach((item) => {
    item.addEventListener("click", () => {
      document.querySelectorAll(".tree-item").forEach((row) => {
        row.classList.remove("active");
        row.setAttribute("aria-pressed", "false");
      });
      item.classList.add("active");
      item.setAttribute("aria-pressed", "true");
      state.selectedMemory = null;
      renderMemory();
    });
  });
  $("paletteOpenBtn").addEventListener("click", () => openCommandPalette());
  $("paletteCloseBtn").addEventListener("click", closeCommandPalette);
  $("paletteInput").addEventListener("input", () => { state.paletteIndex = 0; renderCommandPalette(); });
  $("commandPalette").addEventListener("click", (event) => {
    if (event.target === $("commandPalette")) closeCommandPalette();
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      isCommandPaletteOpen() ? closeCommandPalette() : openCommandPalette();
      return;
    }
    if ($("operationsDisclosure")?.open && event.key === "Escape") {
      event.preventDefault();
      $("operationsDisclosure").open = false;
      $("operationsDisclosure").querySelector("summary")?.focus();
      return;
    }
    if (isCommandPaletteOpen()) {
      if (uiShell.trapModalTab(event, $("commandPalette"))) return;
      if (event.key === "Escape") { event.preventDefault(); closeCommandPalette(); return; }
      if (event.key === "ArrowDown") { event.preventDefault(); state.paletteIndex += 1; renderCommandPalette(); return; }
      if (event.key === "ArrowUp") { event.preventDefault(); state.paletteIndex = Math.max(0, state.paletteIndex - 1); renderCommandPalette(); return; }
      if (event.key === "Enter") {
        event.preventDefault();
        const item = filteredPaletteItems()[state.paletteIndex];
        if (item) runPaletteItem(item);
        return;
      }
      return;
    }
    if (event.ctrlKey && event.shiftKey && event.key.toLowerCase() === "a") {
      event.preventDefault();
      toggleLayout();
      return;
    }
    if (event.ctrlKey && event.key.toLowerCase() === "l") $("messageInput").focus();
    if (event.ctrlKey && event.key.toLowerCase() === "m") inputControls.run("mute", { muted: !state.status?.muted });
  });
  bindProviderSettings();
  document.querySelectorAll("[data-layout-mode]").forEach((button) => {
    button.addEventListener("click", () => {
      serverLayoutApplied = true;
      if (button.dataset.layoutMode !== currentLayout()) {
        applyLayout(button.dataset.layoutMode, { persist: true });
      }
    });
  });
}

applyLayout(uiShell.layoutFromState(undefined, storedLayout()));
bind();
poll();
refreshProviders();
refreshConversationChannels();
refreshConversationHistory();
setInterval(renderWakeStatus, 250);
fetchCliDiagnostics();
