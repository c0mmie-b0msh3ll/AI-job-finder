# FreshApply Vietnam MVP

FreshApply is a local-first workflow for **Job Radar -> Grounded Resume -> Assisted Apply**. It is tuned for internship, fresher, and junior AI/ML, AIOps/Cloud, and Python/SWE roles in Ho Chi Minh City, Da Nang, or remote roles that explicitly recruit in Vietnam.

The outcome is a qualified application ready for Nam to review and submit. FreshApply never mass-submits, bypasses login/CAPTCHA, reads account cookies, or clicks Submit.

## Included

- Public Greenhouse, Lever, Ashby, Workday, JSON-LD page, RSS/Atom, ITviec, and TopDev adapters
- `SourceFetchResult` completeness, retry/`Retry-After`, run health, and two-complete-scan closure protection
- Unicode/city normalization, requirement-only experience parsing, entry/stretch/reject seniority, 100-point ranking, and A/B/C buckets
- Stable canonical entities, source/version history, conservative dedup, and fuzzy `suspected_duplicate` flags
- User-supplied CSV/JSON/JSONL/text/link ingest for restricted boards and social sources
- Telegram A alerts, B digests, and inbound job links without scraping restricted pages
- Three evidence profiles, optional OpenAI-compatible rewrite proposals, per-fact review, and one-page ATS PDF rendering through local Chrome/Edge
- A loopback-only application API and Manifest V3 extension that fills empty known fields, pauses on unknown/sensitive questions, and records submission only after explicit confirmation

## Setup

```powershell
Copy-Item config.example.json config.json
Copy-Item career_vault.example.json career_vault.json
python -m pip install -e .
python -m unittest discover -s tests -v
```

Runtime data and secrets stay outside Git. `config.json`, `career_vault.json`, and `.freshapply/` are ignored. The migration runner creates a timestamped SQLite backup before the first V2 migration.

## Radar and review

```powershell
freshapply scan --config config.json
freshapply list --config config.json --min-score 65
freshapply source health --config config.json
freshapply review ent_... --config config.json
freshapply dedupe --config config.json
freshapply entity merge ent_keep ent_duplicate --config config.json
freshapply entity split ent_cluster greenhouse:board:job-id --config config.json
```

Bucket A is `>=80` with no blocker; bucket B is `65-79` or a stretch; C is audit-only. Direct sources close only on an explicit deadline or after absence from two complete scans. Partial, failed, and 429 scans never close jobs.

Import content that you chose to share:

```powershell
freshapply ingest --config config.json --path linkedin_jobs.csv --source linkedin
freshapply ingest --config config.json --text "AI Intern`nhttps://employer.example/jobs/123" --source facebook
```

TopCV, CareerViet, JobsGO, Glints, Cake, VietnamWorks, LinkedIn, Facebook, and SwinEmploy belong in this inbound workflow. Do not configure a logged-in scraper.

## Telegram and daemon

Set the bot token in the process environment; never place it in JSON or SQLite:

```powershell
$env:FRESHAPPLY_TELEGRAM_BOT_TOKEN = "..."
freshapply daemon --config config.json
```

Enable Telegram and set `telegram.chat_id` in `config.json`. A alerts are version-idempotent and immediate; B alerts wait for the 08:00/18:00 local digest. The daemon also starts the local API on `127.0.0.1`.

Optional Windows login task:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
```

## Evidence-backed resume

The cloud model is optional. Without it—or after two invalid responses—FreshApply uses exact approved facts without rewrites.

```powershell
$env:FRESHAPPLY_LLM_BASE_URL = "https://provider.example/v1"
$env:FRESHAPPLY_LLM_API_KEY = "..."
$env:FRESHAPPLY_LLM_MODEL = "model-name"

freshapply resume prepare ent_... --config config.json
freshapply resume decide res_... --accept project-face-attendance --reject intern-platform-exposure
freshapply resume render res_... --config config.json
```

Only the filtered JD and evidence facts go to the model. Contact details remain local. The validator rejects introduced skills, numbers, employers, dates, achievements, or uncited claims. `AI_ML_EDGE` uses only the existing Facial Attendance project as Edge AI evidence.

## Chrome extension

1. Start `freshapply daemon` and open `.freshapply/session-token` locally.
2. Open `chrome://extensions`, enable Developer mode, and load the `extension/` directory unpacked.
3. Navigate to the employer application, open FreshApply, paste the entity ID and session token, then choose **Review and fill empty fields**.
4. Resolve every pause and upload the prepared PDF yourself. Review and click the site's Submit button yourself.
5. Only afterward choose **Confirm submitted** so FreshApply records the URL, timestamp, resume hash, and answer snapshot.

The extension requests only `activeTab`, `scripting`, and `http://127.0.0.1/*`. It has no cookie, history, password, storage, or broad site permission and contains no submit-click path.

See [docs/PRODUCT.md](docs/PRODUCT.md) for architecture and safety invariants.
