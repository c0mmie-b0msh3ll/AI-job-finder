# FreshApply Vietnam MVP architecture

## Product boundary

FreshApply optimizes detection lag, shortlist precision, application completion, replies, and interviews—not crawl volume or applications per day. Nam remains the decision maker for resume changes, account access, CAPTCHA, sensitive answers, file upload, and final submission.

## Data flow

```text
Public ATS/feed or user inbox
  -> SourceFetchResult(complete, warnings, stats)
  -> JobPosting V2 normalization and ranking
  -> stable JobEntity + source/version ledger
  -> Telegram A alert or B digest
  -> evidence matrix + profile + optional grounded rewrite
  -> per-fact review + one-page PDF
  -> user-triggered extension fill
  -> Nam submits and explicitly confirms receipt
  -> application/outcome events
```

SQLite migrations are transactional and recorded in `schema_migrations`. Existing databases are backed up before V2. `source_runs` preserves completeness so lifecycle decisions never infer closure from partial scans.

## Canonicalization

Exact source/external ID is the observation key. Cross-source canonicalization follows requisition/canonical apply URL, official URL, then company/title/city/content identity. Employer ATS is preferred over university sources, specialist boards, general boards, and imports. Fuzzy content matches are review flags and are not automatically merged.

Job text is NFC-normalized for display and diacritic-free only for matching. Ho Chi Minh aliases map to `ho_chi_minh`; Da Nang aliases map to `da_nang`. Experience is extracted only from title/requirements context so company-age numbers do not reject a role.

The initial employer watchlist is AvePoint, Hitachi Digital Services, VNG, VNPT AI, FPT Software/FPT Academy, TMA, Viettel/Viettel Digital Talent, Viettel IDC, Motorola Solutions, Intel, Bosch, Axon, KMS Technology, NashTech, NAVER Vietnam, CMC Global, Rikkeisoft, Sun*, mgm technology partners, and TechX/xBrain. Speechify is disabled. Public detail-page seeds for the five validated August 2026 examples are included but disabled until their JSON-LD health is checked locally.

## Resume grounding

Profiles are `AI_ML_EDGE`, `AIOPS_CLOUD`, and `PYTHON_SWE`. Every rendered fact has an evidence ID, and every displayed skill has selected evidence. The model receives no identity/contact block. Invalid JSON or transport failure gets one retry, then exact fact selection is used.

The PDF renderer is local headless Chrome/Edge. It rejects output that is not exactly one A4 page or is not text-readable. Artifacts store PDF/HTML/manifest paths, content hash, profile, evidence IDs, and review status.

## Assisted apply invariants

- Local API listens only on `127.0.0.1` and requires a random bearer session token.
- The extension fills only empty fields after a user action and marks them for idempotent retry.
- Salary, authorization, legal declarations, demographics, relocation, notice period, knockout, and unapproved free-text questions always pause.
- Restricted/local boards and social sites are manual-only.
- There is no endpoint or extension code to submit an application, send email, or send a DM.
- A receipt is written only through `confirm-submitted` with explicit confirmation and a complete receipt snapshot.
