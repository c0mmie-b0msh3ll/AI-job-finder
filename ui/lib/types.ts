export type ViewName = "today" | "radar" | "income" | "applications" | "evidence" | "system";

export type ScoreComponents = {
  skills: number;
  role: number;
  seniority: number;
  location: number;
  freshness: number;
  friction: number;
};

export type Job = {
  entity_id: string;
  company: string;
  title: string;
  location: string;
  city_id?: string | null;
  role_family?: string | null;
  source: string;
  score: number;
  bucket: "A" | "B" | "C";
  eligible: boolean;
  freshness: string;
  first_seen_at?: string;
  deadline?: string | null;
  work_mode?: string | null;
  employment_type?: string | null;
  apply_channel?: string | null;
  experience_min?: number | null;
  experience_max?: number | null;
  url: string;
  reasons: string[];
  blockers: string[];
  matched_skills: string[];
  components: ScoreComponents;
  status?: string;
  fit_explanation?: FitExplanation;
  description_excerpt?: string;
  description_length?: number;
  jd_sections?: JobDescriptionSections;
};

export type JobDescriptionSections = {
  summary: string;
  responsibilities: string[];
  requirements: string[];
  preferred: string[];
  benefits: string[];
  must_have_tags: string[];
  application: string[];
  description_length: number;
};

export type FitExplanation = {
  summary: string;
  evidence_points: Array<{ evidence_id: string; explanation: string }>;
  caution: string;
  provider: "groq" | "local_fallback";
  model?: string | null;
};

export type SourceState = {
  id: string;
  name: string;
  tier: "official" | "specialist" | "inbox";
  status: "idle" | "running" | "complete" | "partial" | "failed" | "unscanned";
  fetched: number;
  canonical: number;
  complete: boolean;
  last_run?: string | null;
  warning?: string | null;
};

export type Task = {
  task_id: string;
  kind: string;
  status: string;
  phase: string;
  progress?: { mode: "none" | "indeterminate" | "determinate"; completed?: number; total?: number; unit?: string };
  updated_at: string;
};

export type ProfileTarget = {
  roles: string[];
  locations: string[];
  level: string;
};

export type OnboardingFact = {
  id: string;
  section: string;
  heading?: string | null;
  text: string;
  tags?: string[];
  provenance?: { source?: string; chunk?: number };
};

export type OnboardingSession = {
  session_id: string;
  input_kind: "prompt" | "cv";
  status: "needs_clarification" | "review_ready" | "confirmed";
  source_name?: string | null;
  extracted: {
    identity?: { name?: string; email?: string; phone?: string };
    target: ProfileTarget;
    summary?: string;
    facts: OnboardingFact[];
    skills?: string[];
  };
  missing_fields: Array<keyof ProfileTarget>;
  questions: string[];
  messages: Array<{ role: "user" | "assistant" | "system"; content: string; created_at: string }>;
};

export type Application = {
  application_id: string;
  entity_id: string;
  company: string;
  title: string;
  state: string;
  updated_at: string;
};

export type VaultFact = { id: string; text: string; tags?: string[] };

export type IncomeOpportunity = {
  opportunity_id: string;
  source: string;
  external_id: string;
  platform: string;
  opportunity_type: string;
  title: string;
  location: string;
  description: string;
  url: string;
  status: "active" | "blocked" | "closed";
  compensation_text?: string | null;
  payout_days_min?: number | null;
  payout_days_max?: number | null;
  payment_methods: string[];
  kyc_required: boolean;
  qualification_required: boolean;
  region_eligible: "vietnam" | "global" | "needs_verification";
  trust_level: "official" | "user_shared" | "unknown";
  risk_flags: string[];
  matched_skills: string[];
  reasons: string[];
  score: number;
  bucket: "A" | "B" | "C";
  action_state?: string | null;
};

export type IncomeData = {
  counts: { total: number; safe: number; fast: number; blocked: number };
  opportunities: IncomeOpportunity[];
  sources: Array<{ id: string; name: string; status: string; last_run?: string | null; warning?: string | null }>;
  restricted_import_sources: string[];
  service_offers: Array<{ title: string; delivery: string; starter_price: string; evidence: string[] }>;
  disclaimer: string;
};

export type Bootstrap = {
  user: { first_name: string };
  backend_connected: boolean;
  legacy_count: number;
  counts: { total: number; a: number; b: number; applications: number };
  next_action: { kind: string; label: string; reason: string; eta: string; entity_id?: string | null };
  jobs: Job[];
  sources: SourceState[];
  tasks: Task[];
  applications: Application[];
  income: IncomeData;
  vault_facts: VaultFact[];
  integrations: { llm: boolean; telegram: boolean; extension: boolean };
  member_profile?: { user_id: string; display_name?: string | null; onboarding_status: string; profile_version: number; target: ProfileTarget };
};

export type TaskEvent = {
  event_id: number;
  task_id: string;
  event_type: string;
  occurred_at: string;
  payload: Record<string, unknown>;
};
