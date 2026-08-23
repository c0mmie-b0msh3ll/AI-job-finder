(() => {
  if (globalThis.__freshapplyInstalled) return;
  globalThis.__freshapplyInstalled = true;

  const restrictedHosts = [
    "linkedin.com", "facebook.com", "topcv.vn", "careerviet.vn", "jobsgo.vn",
    "glints.com", "vietnamworks.com", "itviec.com", "topdev.vn", "cake.me"
  ];
  const sensitive = [
    "salary", "compensation", "authorization", "visa", "sponsorship", "legal",
    "gender", "race", "ethnicity", "disability", "veteran", "relocation",
    "notice period", "demographic", "knockout"
  ];

  function adapterName() {
    const host = location.hostname.toLowerCase();
    if (restrictedHosts.some(value => host === value || host.endsWith(`.${value}`))) return "manual-only";
    if (host.includes("greenhouse.io")) return "greenhouse";
    if (host.includes("lever.co")) return "lever";
    if (host.includes("ashbyhq.com")) return "ashby";
    if (host.includes("myworkdayjobs.com")) return "workday";
    return "generic";
  }

  function labelFor(field) {
    const explicit = field.labels && field.labels.length ? Array.from(field.labels).map(item => item.innerText).join(" ") : "";
    const aria = field.getAttribute("aria-label") || "";
    const placeholder = field.getAttribute("placeholder") || "";
    return `${explicit} ${aria} ${placeholder} ${field.name || ""} ${field.id || ""}`.trim().toLowerCase();
  }

  function keyFor(label) {
    if (/first.?name/.test(label)) return "first_name";
    if (/last.?name|surname/.test(label)) return "last_name";
    if (/full.?name|your name|candidate name/.test(label)) return "full_name";
    if (/e.?mail/.test(label)) return "email";
    if (/phone|mobile|telephone/.test(label)) return "phone";
    if (/linkedin/.test(label)) return "linkedin";
    if (/github|portfolio|website/.test(label)) return "github";
    if (/location|city|address/.test(label)) return "location";
    return null;
  }

  function splitName(fullName) {
    const parts = String(fullName || "").trim().split(/\s+/);
    return {first_name: parts.slice(0, -1).join(" ") || parts[0] || "", last_name: parts.slice(-1).join(" ")};
  }

  function setValue(field, value) {
    if (field.dataset.freshapplyFilled === "1" || String(field.value || "").trim()) return false;
    if (field.tagName === "SELECT") {
      const option = Array.from(field.options).find(item => item.text.trim().toLowerCase() === String(value).trim().toLowerCase());
      if (!option) return false;
      field.value = option.value;
    } else {
      const setter = Object.getOwnPropertyDescriptor(field instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, "value")?.set;
      setter ? setter.call(field, String(value)) : (field.value = String(value));
    }
    field.dataset.freshapplyFilled = "1";
    field.dispatchEvent(new Event("input", {bubbles: true}));
    field.dispatchEvent(new Event("change", {bubbles: true}));
    return true;
  }

  function fill(profile) {
    const adapter = adapterName();
    if (adapter === "manual-only") {
      return {adapter, filled: {}, paused: ["Restricted/social source: FreshApply only opens the link or prepares a draft."], outreach_path: profile.resume.outreach_path};
    }
    const fields = {...splitName(profile.fields.full_name), ...profile.fields};
    const filled = {};
    const paused = [];
    const uploads = [];
    for (const field of document.querySelectorAll("input, textarea, select")) {
      if (field.disabled || field.type === "hidden" || field.type === "submit" || field.type === "button") continue;
      const label = labelFor(field);
      if (field.type === "file") {
        uploads.push({label, resume_path: profile.resume.pdf_path, action: "user_must_choose_file"});
        continue;
      }
      if (sensitive.some(marker => label.includes(marker))) {
        paused.push(label || "sensitive field");
        continue;
      }
      const key = keyFor(label);
      let value = key ? fields[key] : profile.approved_answers[label];
      if (field.tagName === "TEXTAREA" && value === undefined) {
        paused.push(label || "unapproved free-text field");
        continue;
      }
      if (value === undefined || value === null || value === "") {
        if (field.required) paused.push(label || "unknown required field");
        continue;
      }
      if (setValue(field, value)) filled[label || key] = String(value);
    }
    return {adapter, filled, paused: Array.from(new Set(paused)), uploads};
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message.type === "FRESHAPPLY_FILL") sendResponse(fill(message.profile));
  });
})();
