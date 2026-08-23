const statusBox = document.getElementById("status");
let current = null;

function apiBase() {
  const port = Number(document.getElementById("port").value || 8765);
  return `http://127.0.0.1:${port}`;
}

async function request(path, options = {}) {
  const token = document.getElementById("token").value.trim();
  const response = await fetch(apiBase() + path, {
    ...options,
    headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json", ...(options.headers || {})}
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab || !tab.id) throw new Error("No active application tab");
  return tab;
}

document.getElementById("fill").addEventListener("click", async () => {
  try {
    const entity = document.getElementById("entity").value.trim();
    if (!entity) throw new Error("Entity ID is required");
    const profile = await request(`/v1/entity/${encodeURIComponent(entity)}/application-profile`);
    if (!profile.resume.artifact_id || !profile.resume.content_hash) {
      throw new Error("Prepare and approve an evidence-backed resume before assisted fill");
    }
    const tab = await activeTab();
    const started = await request("/v1/application/start", {
      method: "POST",
      body: JSON.stringify({entity_id: entity, resume_artifact_id: profile.resume.artifact_id, url: tab.url})
    });
    await chrome.scripting.executeScript({target: {tabId: tab.id}, files: ["content.js"]});
    const result = await chrome.tabs.sendMessage(tab.id, {type: "FRESHAPPLY_FILL", profile});
    current = {entity, profile, applicationId: started.application_id, result, url: tab.url};
    statusBox.textContent = JSON.stringify(result, null, 2);
  } catch (error) {
    statusBox.textContent = `Paused: ${error.message}`;
  }
});

document.getElementById("confirm").addEventListener("click", async () => {
  try {
    if (!current) throw new Error("Run assisted fill in this popup session first");
    const tab = await activeTab();
    const receipt = {
      url: tab.url,
      timestamp: new Date().toISOString(),
      resume_hash: current.profile.resume.content_hash,
      answer_snapshot: current.result.filled
    };
    const result = await request("/v1/application/confirm-submitted", {
      method: "POST",
      body: JSON.stringify({
        confirmed: true,
        entity_id: current.entity,
        application_id: current.applicationId,
        receipt
      })
    });
    statusBox.textContent = `Recorded only after your confirmation.\n${JSON.stringify(result, null, 2)}`;
  } catch (error) {
    statusBox.textContent = `Not recorded: ${error.message}`;
  }
});
