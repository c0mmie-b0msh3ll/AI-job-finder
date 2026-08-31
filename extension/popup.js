const API = "http://127.0.0.1:8765";
const statusBox = document.getElementById("status");
const pairing = document.getElementById("pairing");
const ready = document.getElementById("ready");
const fillButton = document.getElementById("fill");
const confirmButton = document.getElementById("confirm");
let token = localStorage.getItem("freshapply-pair-token");
let context = null;

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !tab.url) throw new Error("Không thấy tab ứng tuyển hiện tại");
  return tab;
}

async function request(path, options = {}, authToken = token) {
  const response = await fetch(API + path, {
    ...options,
    headers: { "Authorization": `Bearer ${authToken || ""}`, "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail?.code || body.error?.message || `HTTP ${response.status}`);
  return body.data || body;
}

async function resolvePage() {
  pairing.classList.add("hidden");
  ready.classList.remove("hidden");
  try {
    const tab = await activeTab();
    const resolution = await request(`/v1/context/resolve?url=${encodeURIComponent(tab.url)}`);
    const entityId = resolution.entity_id || (resolution.candidates || [])[0];
    if (!entityId || resolution.ambiguous) throw new Error("Mở job từ FreshApply để nhận đúng context");
    const profile = await request(`/v1/entity/${encodeURIComponent(entityId)}/application-profile`);
    if (!profile.resume.artifact_id || !profile.resume.content_hash) throw new Error("CV chưa được Nam duyệt");
    context = { entityId, profile, tab };
    document.getElementById("job-title").textContent = "Đã nhận diện đúng job";
    document.getElementById("job-company").textContent = new URL(tab.url).hostname;
    document.getElementById("match").textContent = "Ready";
    fillButton.disabled = false;
    statusBox.textContent = "Chỉ điền trường trống có dữ liệu đã duyệt.";
  } catch (error) {
    statusBox.textContent = `Paused · ${error.message}`;
    statusBox.className = "danger";
  }
}

document.getElementById("pair").addEventListener("click", async () => {
  try {
    const phrase = document.getElementById("pair-code").value.trim();
    const separator = phrase.lastIndexOf(":");
    if (separator < 1) throw new Error("Mã pair chưa đúng");
    const result = await request("/v1/pairing/redeem", {
      method: "POST",
      body: JSON.stringify({ challenge_id: phrase.slice(0, separator), code: phrase.slice(separator + 1) }),
    }, "");
    token = result.token;
    localStorage.setItem("freshapply-pair-token", token);
    await resolvePage();
  } catch (error) { statusBox.textContent = `Chưa pair · ${error.message}`; }
});

fillButton.addEventListener("click", async () => {
  try {
    if (!context) throw new Error("Chưa có apply context");
    const started = await request("/v1/application/start", { method: "POST", body: JSON.stringify({ entity_id: context.entityId, resume_artifact_id: context.profile.resume.artifact_id, url: context.tab.url }) });
    await chrome.scripting.executeScript({ target: { tabId: context.tab.id }, files: ["content.js"] });
    const result = await chrome.tabs.sendMessage(context.tab.id, { type: "FRESHAPPLY_FILL", profile: context.profile });
    context = { ...context, applicationId: started.application_id, result };
    confirmButton.classList.remove("hidden");
    statusBox.textContent = `${result.filled.length} trường đã điền · ${result.paused.length} trường cần Nam`;
  } catch (error) { statusBox.textContent = `Paused · ${error.message}`; }
});

confirmButton.addEventListener("click", async () => {
  try {
    if (!context?.applicationId) throw new Error("Hãy Fill trước");
    const tab = await activeTab();
    await request("/v1/application/confirm-submitted", { method: "POST", body: JSON.stringify({ confirmed: true, entity_id: context.entityId, application_id: context.applicationId, receipt: { url: tab.url, timestamp: new Date().toISOString(), resume_hash: context.profile.resume.content_hash, answer_snapshot: context.result.filled } }) });
    statusBox.textContent = "Đã ghi receipt sau xác nhận của Nam.";
  } catch (error) { statusBox.textContent = `Chưa ghi receipt · ${error.message}`; }
});

if (token) void resolvePage(); else { pairing.classList.remove("hidden"); statusBox.textContent = "Pair một lần, không cần token hay entity ID nữa."; }
