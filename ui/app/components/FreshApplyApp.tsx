"use client";

import {
  Activity, ArrowRight, BriefcaseBusiness, Check, ChevronRight, CircleAlert, Clock3,
  DollarSign, ExternalLink, FileCheck2, FileText, Globe2, HeartPulse, Inbox, Link2, MapPin, MoreHorizontal,
  Pause, Play, Radar, RefreshCw, Search, Settings2, ShieldCheck, Sparkles,
  ShieldAlert, Target, Upload, WandSparkles, X, Zap,
} from "lucide-react";
import { AnimatePresence, LazyMotion, MotionConfig } from "motion/react";
import * as m from "motion/react-m";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Bootstrap, FitExplanation, IncomeOpportunity, Job, SourceState, TaskEvent, ViewName } from "../../lib/types";

const NAV: Array<{ id: ViewName; label: string; href: string; icon: typeof Radar }> = [
  { id: "today", label: "Hôm nay", href: "/", icon: Sparkles },
  { id: "radar", label: "Radar", href: "/jobs", icon: Radar },
  { id: "income", label: "Remote / MMO", href: "/income", icon: DollarSign },
  { id: "applications", label: "Ứng tuyển", href: "/applications", icon: BriefcaseBusiness },
  { id: "evidence", label: "Bằng chứng", href: "/profile", icon: ShieldCheck },
  { id: "system", label: "Hệ thống", href: "/system", icon: Settings2 },
];
const loadMotionFeatures = () => import("../motion-features").then((module) => module.default);

type MotionMode = "system" | "reduced" | "off";
const fitExplanationCache = new Map<string, FitExplanation>();

export function FreshApplyApp({ initialView, initialEntityId, initialResume = false }: { initialView: ViewName; initialEntityId?: string; initialResume?: boolean }) {
  const [accessReady, setAccessReady] = useState(false);
  const [data, setData] = useState<Bootstrap | null>(null);
  const [view, setView] = useState<ViewName>(initialView);
  const [selected, setSelected] = useState<Job | null>(null);
  const [resumeOpen, setResumeOpen] = useState(initialResume);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [capture, setCapture] = useState("");
  const [incomeCapture, setIncomeCapture] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [motionMode, setMotionMode] = useState<MotionMode>("system");
  const refreshTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  const fitBatchKey = useRef("");

  const refresh = useCallback(async () => {
    const response = await fetch("/api/bootstrap", { cache: "no-store" });
    const body = (await response.json()) as Bootstrap;
    setData(body);
    setSelected((current) => current
      ? body.jobs.find((job) => job.entity_id === current.entity_id) ?? current
      : body.jobs.find((job) => job.entity_id === initialEntityId) ?? body.jobs[0] ?? null);
  }, [initialEntityId]);

  useEffect(() => {
    let active = true;
    const gate = async () => {
      try {
        const identity = await fetch("/api/auth/session", { cache: "no-store" }).then((response) => response.json());
        if (identity.configured && !identity.user) {
          location.replace(`/auth?next=${encodeURIComponent(location.pathname + location.search)}`);
          return;
        }
        if (identity.configured) {
          const profileResponse = await fetch("/api/onboarding", { cache: "no-store" });
          if (profileResponse.ok) {
            const envelope = await profileResponse.json();
            const profile = envelope.data || envelope;
            if (profile.onboarding_status !== "complete") {
              location.replace("/onboarding");
              return;
            }
          }
        }
        if (active) setAccessReady(true);
      } catch {
        // Local mode remains usable when cloud auth is intentionally not configured.
        if (active) setAccessReady(true);
      }
    };
    void gate();
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!accessReady) return;
    let active = true;
    const poll = async () => {
      try {
        await refresh();
      } catch {
        // Keep the last truthful snapshot and retry; never stack overlapping bootstrap requests.
      } finally {
        if (active) refreshTimer.current = setTimeout(() => void poll(), 8000);
      }
    };
    const kickoff = setTimeout(() => {
      void poll();
      const saved = localStorage.getItem("freshapply-motion") as MotionMode | null;
      if (saved) setMotionMode(saved);
    }, 0);
    return () => {
      active = false;
      clearTimeout(kickoff);
      if (refreshTimer.current) clearTimeout(refreshTimer.current);
    };
  }, [accessReady, refresh]);

  useEffect(() => {
    if (!data?.backend_connected) return;
    const entityIds = data.jobs.filter((job) => job.eligible && ["A", "B"].includes(job.bucket)).slice(0, 12).map((job) => job.entity_id);
    const key = entityIds.join("|");
    if (!key || fitBatchKey.current === key) return;
    fitBatchKey.current = key;
    void fetch("/api/fit-explanations", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entity_ids: entityIds }),
    }).catch(() => undefined);
  }, [data]);

  useEffect(() => {
    if (!accessReady) return;
    const stream = new EventSource("/api/events");
    stream.onmessage = (event) => {
      try {
        const next = JSON.parse(event.data) as TaskEvent;
        setEvents((current) => [...current.slice(-39), next]);
        void refresh();
      } catch { /* keep current truthful state */ }
    };
    return () => stream.close();
  }, [accessReady, refresh]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
      if (event.key === "Escape") {
        setPaletteOpen(false);
        setResumeOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const restoreRoute = () => {
      const path = window.location.pathname;
      setView(path.startsWith("/jobs") ? "radar" : path.startsWith("/income") ? "income" : path.startsWith("/applications") ? "applications" : path.startsWith("/profile") ? "evidence" : path.startsWith("/system") ? "system" : "today");
      setResumeOpen(path.endsWith("/resume"));
      const entityId = path.match(/^\/jobs\/([^/]+)/)?.[1];
      if (entityId) setSelected(data?.jobs.find((job) => job.entity_id === entityId) || null);
    };
    window.addEventListener("popstate", restoreRoute);
    return () => window.removeEventListener("popstate", restoreRoute);
  }, [data?.jobs]);

  const activeScan = data?.tasks.find((task) => task.kind === "scan" && ["queued", "running"].includes(task.status));
  const activeIncomeScan = data?.tasks.find((task) => task.kind === "income_scan" && ["queued", "running"].includes(task.status));
  const reduced = motionMode !== "system";

  const navigate = (next: ViewName, event: React.MouseEvent) => {
    event.preventDefault();
    setView(next);
    history.pushState({}, "", NAV.find((item) => item.id === next)?.href || "/");
    window.scrollTo({ top: 0 });
  };

  const startScan = async () => {
    if (!data?.backend_connected) {
      setToast("Daemon chưa kết nối — dữ liệu preview vẫn an toàn và không chạy loading giả.");
      return;
    }
    const response = await fetch("/api/scan", { method: "POST" });
    if (!response.ok) setToast("Chưa thể bắt đầu scan. FreshApply sẽ không giả tiến trình.");
    else {
      setToast("Radar đã bắt đầu quét nguồn thật.");
      await refresh();
    }
  };

  const ingest = async () => {
    const text = capture.trim();
    if (!text) return;
    const response = await fetch("/api/ingest", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, source: "ui_inbox" }),
    });
    setCapture("");
    setToast(response.ok ? "Đã đưa vào Inbox để normalize và dedup." : "Backend chưa kết nối; nội dung chưa được lưu.");
    if (response.ok) await refresh();
  };

  const startIncomeScan = async () => {
    if (!data?.backend_connected) {
      setToast("Income Radar cần backend thật; FreshApply không tạo cơ hội demo.");
      return;
    }
    const response = await fetch("/api/income/scan", { method: "POST" });
    setToast(response.ok ? "Đang đọc các nguồn kiếm tiền công khai và kiểm tra Scam Shield." : "Chưa thể chạy Income Radar.");
    if (response.ok) await refresh();
  };

  const importIncome = async () => {
    const text = incomeCapture.trim();
    if (!text) return;
    const response = await fetch("/api/income/import", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
    });
    const result = await response.json().catch(() => ({}));
    setIncomeCapture("");
    setToast(response.ok
      ? result.risk_flags?.length ? "Scam Shield đã chặn cơ hội có tín hiệu rủi ro." : "Đã nhập cơ hội riêng, không trộn vào job full-time."
      : "Chưa nhập được — hãy dán link kèm mô tả hoặc rate.");
    if (response.ok) await refresh();
  };

  const updateIncome = async (opportunity: IncomeOpportunity, state: string) => {
    const response = await fetch("/api/income/action", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ opportunity_id: opportunity.opportunity_id, state }),
    });
    setToast(response.ok ? "Đã cập nhật cơ hội kiếm tiền." : "Chưa lưu được trạng thái.");
    if (response.ok) await refresh();
  };

  const snooze = async (job: Job) => {
    const response = await fetch("/api/action", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entity_id: job.entity_id, action: "snooze", hours: 24 }) });
    setToast(response.ok ? "Đã để job sang ngày mai." : "Chưa thể để sau job này.");
    if (response.ok) await refresh();
  };

  if (!accessReady || !data) return <BootScreen />;

  return (
    <MotionConfig reducedMotion={motionMode === "system" ? "user" : motionMode === "off" ? "always" : "always"}>
      <LazyMotion features={loadMotionFeatures} strict>
        <div className={`app-shell motion-${motionMode}`}>
          <aside className="nav-rail">
            <button className="brand" onClick={() => { setView("today"); history.pushState({}, "", "/"); }} aria-label="FreshApply home">
              <span className="brand-mark"><Radar size={19} /></span>
              <span className="brand-word">fresh/apply</span>
            </button>
            <nav aria-label="Điều hướng chính">
              {NAV.map((item) => {
                const Icon = item.icon;
                return (
                  <a key={item.id} href={item.href} onClick={(event) => navigate(item.id, event)} className={view === item.id ? "active" : ""}>
                    {view === item.id && <m.span layoutId="nav-active" className="nav-active" />}
                    <Icon size={18} /><span>{item.label}</span>
                    {item.id === "radar" && <em>{data.counts.a + data.counts.b}</em>}
                    {item.id === "income" && <em>{data.income.counts.safe}</em>}
                  </a>
                );
              })}
            </nav>
            <div className="rail-bottom">
              <button className="connection-pill" onClick={() => setView("system")}>
                <span className={data.backend_connected ? "live-dot" : "offline-dot"} />
                {data.backend_connected ? "Radar đang canh" : "Preview local"}
              </button>
              <button className="avatar" aria-label="Hồ sơ của Nam">DN</button>
            </div>
          </aside>

          <main>
            <Topbar
              onPalette={() => setPaletteOpen(true)}
              motionMode={motionMode}
              onMotion={(mode) => { setMotionMode(mode); localStorage.setItem("freshapply-motion", mode); }}
            />
            <AnimatePresence mode="wait" initial={false}>
              <m.div key={view} className="view" initial={{ opacity: 0, y: reduced ? 0 : 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} transition={{ duration: 0.2 }}>
                {view === "today" && (
                  <TodayView
                    data={data} activeScan={activeScan} events={events} selected={selected}
                    onScan={startScan} onSelect={(job) => { setSelected(job); setView("radar"); history.pushState({}, "", `/jobs/${job.entity_id}`); window.scrollTo({ top: 0 }); }}
                    onResume={(job) => { setSelected(job); setResumeOpen(true); history.pushState({}, "", `/jobs/${job.entity_id}/resume`); }}
                    onSnooze={snooze} onAll={() => { setView("radar"); history.pushState({}, "", "/jobs"); window.scrollTo({ top: 0 }); }}
                    capture={capture} setCapture={setCapture} ingest={ingest}
                  />
                )}
                {view === "radar" && <RadarView data={data} selected={selected} onSelect={(job) => { setSelected(job); history.pushState({}, "", `/jobs/${job.entity_id}`); }} onResume={(job) => { setSelected(job); setResumeOpen(true); history.pushState({}, "", `/jobs/${job.entity_id}/resume`); }} />}
                {view === "income" && <IncomeView data={data} activeTask={activeIncomeScan} events={events} capture={incomeCapture} setCapture={setIncomeCapture} onScan={startIncomeScan} onImport={importIncome} onAction={updateIncome} />}
                {view === "applications" && <ApplicationsView data={data} />}
                {view === "evidence" && <EvidenceView data={data} />}
                {view === "system" && <SystemView data={data} motionMode={motionMode} onMotion={(mode) => { setMotionMode(mode); localStorage.setItem("freshapply-motion", mode); }} />}
              </m.div>
            </AnimatePresence>
          </main>

          <ActivityDock tasks={data.tasks} events={events} />
          <AnimatePresence>{resumeOpen && selected && <ResumeStudio job={selected} data={data} onClose={() => { setResumeOpen(false); history.pushState({}, "", `/jobs/${selected.entity_id}`); }} />}</AnimatePresence>
          <AnimatePresence>{paletteOpen && <CommandPalette data={data} onClose={() => setPaletteOpen(false)} onNavigate={(next) => { setView(next); setPaletteOpen(false); window.scrollTo({ top: 0 }); }} onJob={(job) => { setSelected(job); setView("radar"); setPaletteOpen(false); history.pushState({}, "", `/jobs/${job.entity_id}`); window.scrollTo({ top: 0 }); }} />}</AnimatePresence>
          <AnimatePresence>{toast && <m.button className="toast" aria-live="polite" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} onClick={() => setToast(null)}>{toast}<X size={15} /></m.button>}</AnimatePresence>
        </div>
      </LazyMotion>
    </MotionConfig>
  );
}

function BootScreen() {
  return <div className="boot"><div className="boot-orbit"><Radar size={27} /></div><p>Đang nối vào FreshApply…</p></div>;
}

function Topbar({ onPalette, motionMode, onMotion }: { onPalette: () => void; motionMode: MotionMode; onMotion: (mode: MotionMode) => void }) {
  return (
    <header className="topbar">
      <button className="command-trigger" onClick={onPalette}><Search size={16} /><span>Tìm job, cơ hội remote hoặc chạy lệnh…</span><kbd>Ctrl K</kbd></button>
      <div className="top-actions">
        <button className="icon-button" aria-label="Đổi motion" onClick={() => onMotion(motionMode === "system" ? "reduced" : motionMode === "reduced" ? "off" : "system")}>
          {motionMode === "system" ? <Sparkles size={17} /> : motionMode === "reduced" ? <Pause size={17} /> : <X size={17} />}
        </button>
        <button className="icon-button" aria-label="Thông báo"><Inbox size={17} /><span className="notification-dot" /></button>
      </div>
    </header>
  );
}

function TodayView({ data, activeScan, events, selected, onScan, onSelect, onResume, onSnooze, onAll, capture, setCapture, ingest }: {
  data: Bootstrap; activeScan?: Bootstrap["tasks"][number]; events: TaskEvent[]; selected: Job | null;
  onScan: () => void; onSelect: (job: Job) => void; onResume: (job: Job) => void;
  onSnooze: (job: Job) => void; onAll: () => void;
  capture: string; setCapture: (value: string) => void; ingest: () => void;
}) {
  const heroJob = data.jobs.find((job) => job.entity_id === data.next_action.entity_id) || data.jobs[0] || selected;
  return (
    <>
      <section className="page-heading today-heading"><div><p className="eyebrow">{data.legacy_count.toLocaleString("vi-VN")} JOB · HCM + ĐÀ NẴNG · KHÔNG MASS APPLY</p><h1>Quét đúng job.<br/><span>Vá đúng CV.</span></h1></div><p className="safety-copy"><ShieldCheck size={15} /> Radar tự tìm và chuẩn bị. Nam luôn duyệt và tự nộp.</p></section>

      <section className="today-grid">
        <div className="today-main">
          {heroJob && <NextActionCard job={heroJob} action={data.next_action} onResume={() => onResume(heroJob)} onInspect={() => onSelect(heroJob)} onSnooze={() => onSnooze(heroJob)} />}
          <MagicCapture value={capture} setValue={setCapture} onSubmit={ingest} />
          <div className="section-title"><div><p className="eyebrow">QUEUE THÔNG MINH</p><h2>Tiếp theo</h2></div><button onClick={onAll}>Xem toàn bộ <ArrowRight size={15} /></button></div>
          <div className="job-queue">
            {data.jobs.slice(1, 5).map((job, index) => <JobRow key={job.entity_id} job={job} index={index} onClick={() => onSelect(job)} />)}
          </div>
        </div>
        <aside className="today-side">
          <ScanRoom sources={data.sources} active={Boolean(activeScan)} task={activeScan} events={events} onScan={onScan} connected={data.backend_connected} />
          <div className="signal-card">
            <div><HeartPulse size={17} /><span>System pulse</span></div>
            <strong>{data.counts.a} A <i>·</i> {data.counts.b} B</strong>
            <p>{data.legacy_count ? `${data.legacy_count.toLocaleString("vi-VN")} job trong radar` : "Đang chờ lần scan đầu tiên"}</p>
          </div>
        </aside>
      </section>
    </>
  );
}

function NextActionCard({ job, action, onResume, onInspect, onSnooze }: { job: Job; action: Bootstrap["next_action"]; onResume: () => void; onInspect: () => void; onSnooze: () => void }) {
  return (
    <m.article className="next-action" layoutId={`job-${job.entity_id}`}>
      <div className="aurora" />
      <div className="next-top"><span><WandSparkles size={15} /> VIỆC NÊN LÀM TIẾP THEO</span></div>
      <div className="job-identity"><CompanyLogo job={job}/><div><p>{job.company}</p><h2>{job.title}</h2><span><MapPin size={14} /> {compactLocation(job.location)} · {job.freshness}</span></div></div>
      <div className="match-strip"><ScoreRing score={job.score} /><div className="match-copy"><strong>Rất phù hợp với profile của Nam</strong><p>{action.reason}</p><div>{job.matched_skills.slice(0, 3).map((skill) => <span key={skill}>{skill}</span>)}</div></div></div>
      <div className="next-footer"><button className="primary" onClick={onResume}>{action.label} <small>{action.eta}</small><ArrowRight size={17} /></button><button className="secondary" onClick={onInspect}>Vì sao job này?</button><button className="ghost" onClick={onSnooze}>Để sau</button></div>
    </m.article>
  );
}

function MagicCapture({ value, setValue, onSubmit }: { value: string; setValue: (value: string) => void; onSubmit: () => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const readFile = async (file?: File) => {
    if (!file || file.size > 1_000_000) return;
    setValue(await file.text());
  };
  return (
    <div className={`magic-capture ${dragging ? "dragging" : ""}`} onDragOver={(event) => { event.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={(event) => { event.preventDefault(); setDragging(false); void readFile(event.dataTransfer.files[0]); }}><span className="magic-icon"><Link2 size={17} /></span><input aria-label="Dán job" value={value} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => e.key === "Enter" && onSubmit()} placeholder="Dán link hoặc JD — FreshApply tự nhận diện, normalize và dedup"/><input ref={fileRef} type="file" hidden accept=".csv,.json,.jsonl,.txt,text/plain,application/json" onChange={(event) => void readFile(event.target.files?.[0])}/><button onClick={() => value ? onSubmit() : fileRef.current?.click()}>{value ? "Nhập job" : <><Upload size={15} /> Thả file</>}</button></div>
  );
}

function IncomeView({ data, activeTask, events, capture, setCapture, onScan, onImport, onAction }: {
  data: Bootstrap; activeTask?: Bootstrap["tasks"][number]; events: TaskEvent[];
  capture: string; setCapture: (value: string) => void; onScan: () => void; onImport: () => void;
  onAction: (opportunity: IncomeOpportunity, state: string) => void;
}) {
  const [quickOnly, setQuickOnly] = useState(false);
  const scanEvents = events.filter((event) => event.task_id === activeTask?.task_id && event.event_type === "income.candidate.observed");
  const liveCandidate = scanEvents.at(-1)?.payload.candidate as Partial<IncomeOpportunity> | undefined;
  const safe = data.income.opportunities.filter((item) => !item.risk_flags.length && item.status === "active");
  const visible = data.income.opportunities.filter((item) => !quickOnly || Boolean(item.payout_days_max && item.payout_days_max <= 7));
  const orbitItems = safe.slice(0, 8);
  const completed = Number(activeTask?.progress?.completed || 0);
  const total = Number(activeTask?.progress?.total || data.income.sources.length || 1);
  const percent = activeTask ? Math.min(100, Math.round((completed / Math.max(total, 1)) * 100)) : 100;
  return (
    <>
      <section className="page-heading income-heading">
        <div><p className="eyebrow">INCOME RADAR · TÁCH KHỎI JOB FULL-TIME</p><h1>Tìm đường ra tiền.<br/><span>Không bước vào bẫy.</span></h1></div>
        <p className="safety-copy"><ShieldAlert size={16}/> Không cọc trước, không nuôi tài khoản, không chuyển tiền hộ, không gambling/crypto signal.</p>
      </section>

      <section className="income-command-grid">
        <div className={`income-scanner ${activeTask ? "scanning" : ""}`}>
          <header><div><span className="live-dot"/><div><strong>{activeTask ? "Đang đọc nguồn thật" : "Income Radar"}</strong><p>{activeTask?.phase?.replaceAll("_", " ") || `${data.income.sources.length} nguồn official · marketplace qua import`}</p></div></div><button className="primary" onClick={onScan} disabled={Boolean(activeTask)}><RefreshCw size={14}/>{activeTask ? `${percent}%` : "Quét cơ hội"}</button></header>
          <div className="income-orbit-stage" aria-live="polite">
            <div className="income-orbit-ring ring-one"/><div className="income-orbit-ring ring-two"/>
            {orbitItems.map((item, index) => <span key={item.opportunity_id} className="income-orbit-item" style={{ "--orbit-index": index, "--orbit-angle": `${index * 45}deg`, "--orbit-angle-neg": `${index * -45}deg` } as React.CSSProperties}>{item.title}</span>)}
            <m.div key={liveCandidate?.opportunity_id || safe[0]?.opportunity_id || "income-core"} className="income-live-card" initial={{ opacity: 0, scale: .94 }} animate={{ opacity: 1, scale: 1 }}>
              <DollarSign size={18}/><small>{activeTask ? "VỪA ĐỌC ĐƯỢC" : "CƠ HỘI ƯU TIÊN"}</small>
              <strong>{liveCandidate?.title || safe[0]?.title || "Chưa có cơ hội thật"}</strong>
              <span>{liveCandidate?.platform || safe[0]?.platform || "Bấm Quét cơ hội để bắt đầu"}</span>
              {(liveCandidate?.compensation_text || safe[0]?.compensation_text) && <p>{liveCandidate?.compensation_text || safe[0]?.compensation_text}</p>}
            </m.div>
          </div>
          <footer><div className="income-progress"><span style={{ width: `${percent}%` }}/></div><small>Progress đi theo backend; đứng nguồn thì % cũng đứng.</small></footer>
        </div>

        <aside className="income-snapshot">
          <p className="eyebrow">TÍN HIỆU HIỆN TẠI</p>
          <div><strong>{data.income.counts.safe}</strong><span>cơ hội qua Scam Shield</span></div>
          <div><strong>{data.income.counts.fast}</strong><span>nguồn mô tả payout ≤ 7 ngày</span></div>
          <div className="blocked"><strong>{data.income.counts.blocked}</strong><span>đã chặn vì rủi ro</span></div>
          <p>Không có payout rõ ≠ scam, nhưng sẽ bị hạ điểm và yêu cầu xác minh trước khi làm.</p>
        </aside>
      </section>

      <section className="income-import">
        <div><Link2 size={18}/><div><strong>Dán cơ hội từ marketplace</strong><p>{data.income.restricted_import_sources.join(" · ")} — dán link kèm mô tả/rate, FreshApply không đăng nhập scrape hộ.</p></div></div>
        <textarea value={capture} onChange={(event) => setCapture(event.target.value)} placeholder="Dán link + mô tả công việc + mức tiền + lịch payout…" aria-label="Nhập cơ hội Remote/MMO"/>
        <button className="secondary" onClick={onImport} disabled={!capture.trim()}>Kiểm tra & nhập <ShieldCheck size={15}/></button>
      </section>

      <div className="section-title income-list-title"><div><p className="eyebrow">CƠ HỘI KHÔNG PHẢI JOB POSTING</p><h2>Remote / MMO đã xác minh nguồn</h2></div><button className={quickOnly ? "filter-active" : ""} onClick={() => setQuickOnly((value) => !value)}><Clock3 size={14}/> Payout ≤ 7 ngày</button></div>
      <section className="income-opportunity-grid">
        {visible.length ? visible.map((item) => <IncomeCard key={item.opportunity_id} opportunity={item} onAction={onAction}/>) : <div className="income-empty"><Globe2 size={24}/><strong>Chưa có cơ hội đạt bộ lọc này</strong><p>Không tạo card demo. Hãy quét lại hoặc tắt lọc payout nhanh.</p></div>}
      </section>

      <div className="section-title service-title"><div><p className="eyebrow">KHÔNG PHẢI CHỜ ĐƯỢC TUYỂN</p><h2>Dịch vụ Nam có thể tự bán</h2></div><small>{data.income.disclaimer}</small></div>
      <section className="service-offer-grid">
        {data.income.service_offers.map((offer) => <article key={offer.title}><DollarSign size={18}/><p className="eyebrow">GÓI KHỞI ĐẦU</p><h3>{offer.title}</h3><div><span>{offer.starter_price}</span><span>{offer.delivery}</span></div><footer>{offer.evidence.map((item) => <em key={item}>{item}</em>)}</footer></article>)}
      </section>
    </>
  );
}

function IncomeCard({ opportunity, onAction }: { opportunity: IncomeOpportunity; onAction: (opportunity: IncomeOpportunity, state: string) => void }) {
  const blocked = opportunity.risk_flags.length > 0 || opportunity.status === "blocked";
  const payout = opportunity.payout_days_max
    ? opportunity.payout_days_max <= 7 ? "≤ 7 ngày" : `≤ ${opportunity.payout_days_max} ngày`
    : "Chưa công khai";
  return (
    <article className={`income-card ${blocked ? "risk-blocked" : ""}`}>
      <header><div className="income-platform-mark">{initials(opportunity.platform)}</div><div><p>{opportunity.platform}</p><h3>{opportunity.title}</h3><span><Globe2 size={12}/>{opportunity.location}</span></div><div className={`income-score bucket-${opportunity.bucket}`}><strong>{opportunity.score}</strong><small>{opportunity.bucket}</small></div></header>
      <div className="income-money-row"><div><small>PAYOUT WINDOW</small><strong>{payout}</strong></div><div><small>RATE</small><strong>{opportunity.compensation_text || "Chưa rõ"}</strong></div></div>
      <p className="income-description">{opportunity.description}</p>
      {blocked ? <div className="income-risk"><ShieldAlert size={15}/><div><strong>Scam Shield đã chặn</strong><p>{opportunity.risk_flags.join(" · ")}</p></div></div> : <div className="income-reasons">{opportunity.reasons.slice(0, 3).map((reason) => <p key={reason}><Check size={13}/>{reason}</p>)}</div>}
      <div className="income-tags"><span>{opportunity.trust_level === "official" ? "OFFICIAL SOURCE" : "USER IMPORT"}</span>{opportunity.kyc_required && <span>KYC</span>}{opportunity.qualification_required && <span>SCREENING</span>}{opportunity.region_eligible === "needs_verification" && <span>CHECK VN</span>}{opportunity.matched_skills.slice(0, 3).map((skill) => <span key={skill}>{skill}</span>)}</div>
      <footer>{!blocked && opportunity.url && <a className="primary" href={opportunity.url} target="_blank" rel="noreferrer">Mở nguồn chính thức <ExternalLink size={14}/></a>}<button className="secondary" onClick={() => onAction(opportunity, "saved")}>{opportunity.action_state === "saved" ? "Đã lưu" : "Lưu"}</button><button className="ghost" onClick={() => onAction(opportunity, "dismissed")}>Ẩn</button></footer>
    </article>
  );
}

function ScanRoom({ sources, active, task, events, onScan, connected }: { sources: SourceState[]; active: boolean; task?: Bootstrap["tasks"][number]; events: TaskEvent[]; onScan: () => void; connected: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const scanEvents = events.filter((event) => !task || event.task_id === task.task_id);
  const completed = active ? Number(task?.progress?.completed || 0) : sources.filter((source) => ["complete", "partial", "failed"].includes(source.status)).length;
  const total = active ? Number(task?.progress?.total || sources.length) : sources.length;
  const recent = scanEvents.slice(-4).reverse();
  const liveSources = sources.map((source) => {
    const board = source.id.split(":").slice(1).join(":");
    const sourceEvents = scanEvents.filter((event) => String(event.payload.board || "") === board);
    const latest = sourceEvents.at(-1);
    if (!active || !latest) return source;
    const status = latest.event_type.endsWith("failed") ? "failed" : latest.event_type.endsWith("completed") ? (latest.payload.complete === false ? "partial" : "complete") : "running";
    return { ...source, status, fetched: Number(latest.payload.fetched || 0), complete: status === "complete" } as SourceState;
  });
  const displaySources = liveSources.slice(0, 7);
  const liveFetched = scanEvents.filter((event) => event.event_type === "scan.source.completed").reduce((sum, event) => sum + Number(event.payload.fetched || 0), 0);
  return (
    <m.section className={`scan-room ${active ? "scanning" : ""} ${expanded ? "expanded" : ""}`} layout>
      <div className="scan-header"><div><span className={active ? "live-dot" : connected ? "idle-dot" : "offline-dot"} /><div><strong>{active ? "Đang quét nguồn thật" : connected ? "Radar sẵn sàng" : "Chưa nối daemon"}</strong><p>{active ? `${task?.phase || "contacting_sources"} · ${completed}/${total} nguồn` : "Lần quét tiếp theo theo lịch nguồn"}</p></div></div><button onClick={() => setExpanded(!expanded)}>{expanded ? "Thu nhỏ" : "Scan Room"}<ChevronRight size={15} /></button></div>
      <div className="scan-progress" aria-label={`${completed} trên ${total} nguồn đã xử lý`}><i style={{ width: `${total ? Math.round((completed / total) * 100) : 0}%` }}/><span>{active ? `${completed}/${total} nguồn · ${liveFetched.toLocaleString("vi-VN")} job mới đọc` : `${total} nguồn trong lịch quét`}</span></div>
      <div className="radar-stage" aria-hidden="true">
        <div className="radar-ring ring-a"/><div className="radar-ring ring-b"/><div className="radar-ring ring-c"/>
        {active && <div className="radar-sweep" />}
        <div className="radar-core"><Target size={18}/><span>FA</span></div>
        <span className="city hcm">HCM</span><span className="city danang">ĐÀ NẴNG</span>
        {displaySources.map((source, index) => <SourceNode key={source.id} source={source} index={index} active={active} />)}
      </div>
      {expanded && <m.div className="scan-ledger" initial={{ opacity: 0 }} animate={{ opacity: 1 }}>
        <div className="pipeline"><span><b>{active ? liveFetched : sources.reduce((sum, source) => sum + source.fetched, 0)}</b> fetched</span><ChevronRight/><span><b>{active ? "—" : sources.reduce((sum, source) => sum + source.canonical, 0)}</b> canonical</span><ChevronRight/><span><b>{completed}</b> complete</span></div>
        <div className="event-list">{recent.length ? recent.map((event) => <div key={event.event_id}><Activity size={13}/><span>{eventLabel(event.event_type)}</span><time>{new Date(event.occurred_at).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" })}</time></div>) : <div><Radar size={13}/><span>Chưa có event scan mới</span><time>—</time></div>}</div>
      </m.div>}
      <div className="scan-footer"><button className="scan-button" onClick={onScan} disabled={active}>{active ? <><RefreshCw className="spin" size={15}/> Đang quét…</> : <><Play size={15}/> Quét ngay</>}</button><span>{connected ? "Không đóng job khi scan partial" : "Preview không chạy animation giả"}</span></div>
    </m.section>
  );
}

function SourceNode({ source, index, active }: { source: SourceState; index: number; active: boolean }) {
  const angles = [-82, -30, 24, 74, 132, 182, 232];
  const angle = angles[index] ?? index * 43;
  const radius = index % 2 ? 37 : 44;
  const x = 50 + Math.cos((angle * Math.PI) / 180) * radius;
  const y = 50 + Math.sin((angle * Math.PI) / 180) * radius;
  return <span className={`source-node ${source.status} ${active && source.status === "running" ? "node-active" : ""}`} style={{ left: `${x}%`, top: `${y}%` }} title={`${source.name}: ${source.status}`}><i>{initials(source.name)}</i><em>{source.name}</em></span>;
}

function RadarView({ data, selected, onSelect, onResume }: { data: Bootstrap; selected: Job | null; onSelect: (job: Job) => void; onResume: (job: Job) => void }) {
  const [query, setQuery] = useState("");
  const [bucket, setBucket] = useState("AB");
  const jobs = data.jobs.filter((job) => (bucket === "AB" ? job.bucket !== "C" : job.bucket === bucket) && `${job.company} ${job.title}`.toLowerCase().includes(query.toLowerCase()));
  const current = selected && jobs.some((job) => job.entity_id === selected.entity_id) ? selected : jobs[0];
  useEffect(() => {
    const navigateRows = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || !["j", "k"].includes(event.key.toLowerCase()) || !jobs.length) return;
      event.preventDefault();
      const index = Math.max(0, jobs.findIndex((job) => job.entity_id === current?.entity_id));
      const next = event.key.toLowerCase() === "j" ? Math.min(jobs.length - 1, index + 1) : Math.max(0, index - 1);
      onSelect(jobs[next]);
    };
    window.addEventListener("keydown", navigateRows);
    return () => window.removeEventListener("keydown", navigateRows);
  }, [current?.entity_id, jobs, onSelect]);
  return (
    <><section className="page-heading compact"><div><p className="eyebrow">JOB RADAR</p><h1>Tín hiệu đã được <span>lọc nhiễu.</span></h1></div><div className="radar-summary"><strong>{data.counts.a}</strong> A <i/> <strong>{data.counts.b}</strong> B</div></section>
    <section className="radar-workspace">
      <div className="job-list-pane"><div className="filterbar"><label><Search size={15}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Tìm company hoặc role"/></label><div><button onClick={() => setBucket("AB")} className={bucket === "AB" ? "active" : ""}>A + B</button><button onClick={() => setBucket("A")} className={bucket === "A" ? "active" : ""}>A</button><button onClick={() => setBucket("B")} className={bucket === "B" ? "active" : ""}>B</button></div></div>
        <div className="radar-list">{jobs.map((job) => <button key={job.entity_id} onClick={() => onSelect(job)} className={current?.entity_id === job.entity_id ? "selected" : ""}><CompanyLogo job={job} size="small"/><div className="radar-list-copy"><header><strong>{job.title}</strong><em>{job.score}</em></header><p>{job.company}</p><div className="radar-row-meta"><span><MapPin size={10}/>{compactLocation(job.location)}</span><span><Clock3 size={10}/>{job.freshness}</span><span>{roleLabel(job.role_family)}</span></div><small><Sparkles size={10}/>{job.reasons[0] || "Đang phân tích"}</small></div><span className={`bucket bucket-${job.bucket}`}>{job.bucket}</span></button>)}</div>
      </div>
      {current ? <JobDetail job={current} onResume={() => onResume(current)} /> : <div className="empty-panel"><Radar/><p>Không có job trong filter này.</p></div>}
    </section></>
  );
}

function JobDetail({ job, onResume }: { job: Job; onResume: () => void }) {
  const jd=job.jd_sections;
  return <m.article className="job-detail" layoutId={`job-${job.entity_id}`}><div className="detail-head"><CompanyLogo job={job} size="large"/><div><span>{job.company}</span><h2>{job.title}</h2><p><MapPin size={14}/> {compactLocation(job.location)} · {sourceLabel(job.source)}</p><div className="detail-meta"><span>{roleLabel(job.role_family)}</span><span>{employmentLabel(job)}</span><span>{job.freshness}</span></div></div><ScoreRing score={job.score}/></div><div className="detail-actions"><button className="primary" onClick={onResume}><WandSparkles size={16}/> Chuẩn bị hồ sơ</button><button className="secondary">Để sau</button><button className="ghost">Không phù hợp</button></div>{jd&&<section className="jd-card"><header><div><FileText size={15}/><p className="eyebrow">JD CHÍNH CHỦ ĐÃ ĐỌC</p></div><span>{job.description_length?.toLocaleString("vi-VN")} ký tự</span></header>{jd.summary&&<p className="jd-summary">{jd.summary}</p>}<div className="jd-columns"><div><strong>VIỆC SẼ LÀM</strong>{jd.responsibilities.slice(0,4).map(item=><p key={item}><Check size={11}/>{item}</p>)}</div><div><strong>YÊU CẦU</strong>{jd.requirements.slice(0,5).map(item=><p key={item}><Target size={11}/>{item}</p>)}</div></div>{jd.must_have_tags.length>0&&<div className="jd-tags">{jd.must_have_tags.map(tag=><span key={tag}>{tag}</span>)}</div>}</section>}<AiFitNarrative job={job}/><section className="why-fit"><p className="eyebrow">ĐIỂM SỐ CÓ THỂ KIỂM CHỨNG</p>{Object.entries(job.components).map(([key, value]) => <div key={key}><span>{componentLabel(key)}</span><i><b style={{ width: `${Math.min(100, (value / componentMax(key)) * 100)}%` }}/></i><strong>+{value}</strong></div>)}</section><section className="evidence-matrix"><div><p className="eyebrow mint">MATCHED</p>{job.matched_skills.length ? job.matched_skills.map((skill) => <span key={skill}><Check size={13}/>{skill}</span>) : <span>Chưa có skill match</span>}</div><div><p className="eyebrow amber">CẦN REVIEW</p>{job.blockers.length ? job.blockers.map((blocker) => <span key={blocker}><CircleAlert size={13}/>{blocker}</span>) : <span><Check size={13}/>Không có blocker</span>}</div></section><section className="source-proof"><ShieldCheck size={17}/><div><strong>Nguồn canonical</strong><p>{sourceLabel(job.source)} · {job.apply_channel || "web"} · URL chính chủ được ưu tiên</p></div><a href={job.url} target="_blank" rel="noreferrer">Mở JD đầy đủ <ArrowRight size={14}/></a></section></m.article>;
}

function AiFitNarrative({ job }: { job: Job }) {
  const [explanation, setExplanation] = useState<FitExplanation | null>(() => job.fit_explanation || fitExplanationCache.get(job.entity_id) || null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    const cached = job.fit_explanation || fitExplanationCache.get(job.entity_id);
    if (cached) {
      queueMicrotask(() => { if (alive) { setExplanation(cached); setFailed(false); } });
      return () => { alive = false; };
    }
    queueMicrotask(() => { if (alive) { setExplanation(null); setFailed(false); } });
    return () => { alive = false; };
  }, [job.entity_id, job.fit_explanation]);
  return <section className="ai-fit-card"><header><div><Sparkles size={15}/><p className="eyebrow">AI GIẢI THÍCH VÌ SAO PHÙ HỢP</p></div><span>{explanation?.provider === "groq" ? "GROQ · BATCH · GROUNDED" : "EVIDENCE MODE"}</span></header>{explanation ? <m.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }}><p className="ai-fit-summary">{explanation.summary}</p><div className="ai-evidence-points">{explanation.evidence_points.map((point) => <div key={point.evidence_id}><code>{point.evidence_id}</code><p>{point.explanation}</p></div>)}</div><div className="ai-caution"><CircleAlert size={13}/><span>{explanation.caution}</span></div></m.div> : failed ? <div className="ai-fit-error"><CircleAlert size={14}/>Chưa tạo được diễn giải; điểm số evidence bên dưới vẫn dùng được.</div> : <div className="ai-fit-loading"><span/><span/><span/><p>Đã xếp vào batch · đang đối chiếu nhiều JD trong một lượt…</p></div>}</section>;
}

function ResumeStudio({ job, data, onClose }: { job: Job; data: Bootstrap; onClose: () => void }) {
  const [decisions, setDecisions] = useState<Record<string, "accept" | "original">>({});
  const [stage, setStage] = useState(0);
  const [facts, setFacts] = useState(data.vault_facts.slice(0, 4));
  const [proposals, setProposals] = useState<Array<{ fact_id: string; text: string; evidence_ids: string[] }>>([]);
  const [artifactId, setArtifactId] = useState<string | null>(null);
  const [renderState, setRenderState] = useState<"idle" | "rendering" | "ready" | "failed">("idle");
  useEffect(() => {
    let alive = true;
    const poll = async (taskId: string) => {
      while (alive) {
        const response = await fetch(`/api/task?id=${encodeURIComponent(taskId)}`, { cache: "no-store" });
        const task = await response.json();
        const phase = String(task.phase || "");
        setStage(phase.includes("evidence") || phase.includes("drafting") ? 1 : phase.includes("review") ? 2 : phase.includes("ready") ? 3 : 0);
        if (["succeeded", "failed", "partial"].includes(task.status)) {
          if (task.status === "succeeded" && task.result) {
            setArtifactId(task.result.artifact_id);
            if (task.result.facts?.length) setFacts(task.result.facts);
            setProposals(task.result.proposed_rewrites || []);
            setStage(3);
          } else setRenderState("failed");
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, 650));
      }
    };
    if (data.backend_connected) void fetch("/api/resume", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entity_id: job.entity_id }) }).then((response) => response.json()).then((value) => poll(value.task_id));
    return () => { alive = false; };
  }, [data.backend_connected, job.entity_id]);
  const reviewed = Object.keys(decisions).length;
  const proposalByFact = Object.fromEntries(proposals.map((proposal) => [proposal.fact_id, proposal]));
  const readyToRender = Boolean(artifactId) && reviewed === proposals.length;
  const render = async () => {
    if (!artifactId || !readyToRender) return;
    setRenderState("rendering");
    const accept = Object.entries(decisions).filter(([, value]) => value === "accept").map(([id]) => id);
    const reject = Object.entries(decisions).filter(([, value]) => value === "original").map(([id]) => id);
    const decisionResponse = await fetch("/api/resume-decision", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ artifact_id: artifactId, accept, reject }) });
    if (!decisionResponse.ok) { setRenderState("failed"); return; }
    const response = await fetch("/api/render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ artifact_id: artifactId }) });
    const { task_id: taskId } = await response.json();
    while (true) {
      const task = await fetch(`/api/task?id=${encodeURIComponent(taskId)}`, { cache: "no-store" }).then((value) => value.json());
      if (task.status === "succeeded") { setRenderState("ready"); return; }
      if (task.status === "failed") { setRenderState("failed"); return; }
      await new Promise((resolve) => setTimeout(resolve, 700));
    }
  };
  const openAndFill = async () => {
    const response = await fetch("/api/apply-context", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entity_id: job.entity_id, url: job.url }) });
    if (!response.ok) return;
    const opened = window.open(job.url, "_blank", "noopener,noreferrer");
    if (opened) opened.opener = null;
  };
  return <m.div className="studio-backdrop" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}><m.section className={`resume-studio stage-${stage} render-${renderState}`} initial={{ opacity: 0, y: 24, scale: .985 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 12 }} transition={{ duration: .24 }}><header><div><span className="studio-icon"><FileText size={18}/></span><div><p>RESUME STUDIO</p><h2>{job.company} · {job.title}</h2></div></div><div className="trust-badge"><ShieldCheck size={15}/>{facts.length}/{facts.length} claims có evidence</div><button onClick={onClose} aria-label="Đóng"><X size={18}/></button></header><div className="studio-progress">{["Đọc JD", "Chọn evidence", "Kiểm chứng", "Duyệt"].map((label, index) => <span key={label} className={stage >= index ? "done" : ""}><i>{stage > index ? <Check size={11}/> : index + 1}</i>{label}</span>)}</div><div className="studio-body"><aside className="requirements-pane"><p className="eyebrow">REQUIREMENTS</p><h3>JD đang được đọc bằng evidence</h3><div className="requirement-chips">{job.matched_skills.map((skill, index) => <m.span key={skill} initial={{ opacity: 0, x: -8 }} animate={{ opacity: stage >= 1 ? 1 : .3, x: 0 }} transition={{ delay: index * .04 }}><Zap size={12}/>{skill}<i/></m.span>)}<span className="missing"><X size={12}/>Skill chưa có bằng chứng</span></div><div className="profile-lock"><Target size={16}/><div><small>BASE PROFILE</small><strong>{job.role_family || "PYTHON_SWE"}</strong></div><Check size={15}/></div><p className="eyebrow evidence-label">EVIDENCE ĐƯỢC CHỌN</p>{facts.map((fact, index) => <m.article key={fact.id} className="fact-card" initial={{ opacity: 0, y: 8 }} animate={{ opacity: stage >= 1 ? 1 : 0, y: 0 }} transition={{ delay: index * .05 }}><span>{fact.id}</span><p>{fact.text}</p></m.article>)}</aside><div className="paper-stage"><div className="paper-glow"/><div className="paper-build-label"><span>{stage + 1}/4</span>{stage === 0 ? "Đang đọc JD" : stage === 1 ? "Đang đặt evidence" : stage === 2 ? "Đang khóa claims" : renderState === "rendering" ? "Đang render PDF" : "Sẵn sàng để duyệt"}</div>{stage < 3 || renderState === "rendering" ? <div className="paper-scanline" aria-hidden="true"/> : null}<m.article className="resume-paper source-format-paper" layout><div className="paper-head"><h2>DINH DANH NAM <span>, Student of Computer Science</span></h2><small>Da Nang, Vietnam · contact inserted locally</small></div><section className="source-preview-row"><h3>PROFILE</h3><p>Artificial Intelligence student with grounded project and internship evidence.</p></section><section className="source-preview-row"><h3>EXPERIENCE</h3><div>{facts.slice(0, 3).map((fact, index) => <m.div className={`paper-bullet ${decisions[fact.id] ? "reviewed" : ""}`} key={fact.id} layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: stage >= 2 ? 1 : .12, y: 0 }} transition={{ delay: index * .05 }}><i>•</i><span>{decisions[fact.id] === "accept" ? proposalByFact[fact.id]?.text || fact.text : fact.text}</span></m.div>)}</div></section><section className="source-preview-row"><h3>SKILLS</h3><p>{job.matched_skills.join(" · ") || "Python · Software Engineering"}</p></section></m.article><div className="page-chip">A4 · 2 PAGES · FORMAT GỐC</div></div><aside className="review-pane"><div><p className="eyebrow">CHANGE DECK</p><h3>{stage < 3 ? "Đang kiểm chứng proposal…" : proposals.length ? `${reviewed}/${proposals.length} thay đổi đã duyệt` : "Không cần rewrite — dùng fact gốc"}</h3></div>{proposals.map((proposal, index) => { const fact = facts.find((item) => item.id === proposal.fact_id); return <m.article key={proposal.fact_id} className={`diff-card ${decisions[proposal.fact_id] ? "decided" : ""}`} layout><div><span>{index + 1}</span><code>{proposal.fact_id}</code><ShieldCheck size={13}/></div><small>FACT GỐC</small><p>{fact?.text}</p><small>ĐỀ XUẤT ĐÃ KIỂM CHỨNG</small><p className="proposal">{proposal.text}</p><div><button className={decisions[proposal.fact_id] === "accept" ? "chosen" : ""} onClick={() => setDecisions((current) => ({ ...current, [proposal.fact_id]: "accept" }))}><Check size={13}/>Dùng đề xuất</button><button className={decisions[proposal.fact_id] === "original" ? "chosen" : ""} onClick={() => setDecisions((current) => ({ ...current, [proposal.fact_id]: "original" }))}>Giữ bản gốc</button></div></m.article>; })}{renderState === "ready" ? <><a className="render-button ready" href={`/api/pdf?artifact=${encodeURIComponent(artifactId || "")}`} target="_blank" rel="noreferrer"><FileCheck2 size={17}/>Xem PDF đã kiểm tra</a><button className="render-button" onClick={openAndFill}><WandSparkles size={17}/>Open & fill</button></> : <button className="render-button" disabled={!readyToRender || renderState === "rendering"} onClick={render}>{renderState === "rendering" ? <RefreshCw className="spin" size={17}/> : <FileCheck2 size={17}/>} {renderState === "rendering" ? "Đang render & đọc lại PDF…" : renderState === "failed" ? "Render lỗi — thử lại" : readyToRender ? "Tạo CV theo format gốc" : "Đợi validator hoặc duyệt thay đổi"}</button>}</aside></div></m.section></m.div>;
}

function ApplicationsView({ data }: { data: Bootstrap }) {
  const groups = ["Cần Nam", "Đang chờ", "Đã xong"];
  return <><section className="page-heading compact"><div><p className="eyebrow">APPLICATION LOOP</p><h1>Chỉ giữ những gì <span>cần hành động.</span></h1></div></section><div className="application-groups">{groups.map((group, index) => <section key={group}><header><span>{group}</span><em>{index === 0 ? data.applications.filter((app) => ["ready_for_review", "applying"].includes(app.state)).length : 0}</em></header>{data.applications.length ? data.applications.map((app) => <article key={app.application_id}><div className="company-tile">{initials(app.company)}</div><div><strong>{app.title}</strong><p>{app.company} · {app.state}</p></div><button><ArrowRight/></button></article>) : <div className="application-empty"><BriefcaseBusiness/><p>{index === 0 ? "Chưa có đơn cần Nam xử lý." : "Kết quả sẽ tự xuất hiện đúng nhóm."}</p></div>}</section>)}</div></>;
}

function EvidenceView({ data }: { data: Bootstrap }) {
  return <><section className="page-heading compact"><div><p className="eyebrow">CAREER VAULT</p><h1>Bằng chứng trước, <span>câu chữ sau.</span></h1></div><div className="trust-large"><ShieldCheck/><strong>{data.vault_facts.length}</strong><span>facts đã khóa</span></div></section><div className="evidence-grid">{data.vault_facts.map((fact, index) => <m.article key={fact.id} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(index, 3) * .04 }}><header><code>{fact.id}</code><span><ShieldCheck size={13}/>Approved</span></header><p>{fact.text}</p><footer>{(fact.tags || []).map((tag) => <span key={tag}>{tag}</span>)}</footer></m.article>)}</div></>;
}

function SystemView({ data, motionMode, onMotion }: { data: Bootstrap; motionMode: MotionMode; onMotion: (mode: MotionMode) => void }) {
  const [pairing, setPairing] = useState<string | null>(null);
  const pair = async () => {
    const response = await fetch("/api/pair", { method: "POST" });
    const value = await response.json();
    if (response.ok) setPairing(`${value.challenge_id}:${value.code}`);
  };
  return <><section className="page-heading compact"><div><p className="eyebrow">SYSTEM HEALTH</p><h1>Magic có thể <span>kiểm chứng.</span></h1></div></section><div className="system-grid"><section><header><HeartPulse/><div><strong>FreshApply local</strong><p>{data.backend_connected ? "Đang kết nối qua loopback" : "Đang dùng visual preview"}</p></div><span className={data.backend_connected ? "status-ok" : "status-warn"}>{data.backend_connected ? "Healthy" : "Preview"}</span></header>{data.sources.map((source) => <div className="source-health" key={source.id}><span className={`source-status ${source.status}`}/><div><strong>{source.name}</strong><p>{source.tier} · {source.last_run || "chưa có baseline"}</p></div><em>{source.fetched} fetched</em></div>)}</section><section><header><Settings2/><div><strong>Trải nghiệm</strong><p>Preference chỉ lưu trên thiết bị này</p></div></header><div className="setting-row"><div><strong>Chuyển động</strong><p>Theo hệ thống, giảm hoặc tắt hoàn toàn</p></div><div className="segmented">{(["system", "reduced", "off"] as MotionMode[]).map((mode) => <button key={mode} onClick={() => onMotion(mode)} className={motionMode === mode ? "active" : ""}>{mode === "system" ? "Hệ thống" : mode === "reduced" ? "Giảm" : "Tắt"}</button>)}</div></div>{[["Cloud rewrite", data.integrations.llm], ["Telegram alert", data.integrations.telegram]].map(([label, ready]) => <div className="integration-row" key={String(label)}><span className={ready ? "status-ok" : "status-neutral"}>{ready ? <Check/> : <MoreHorizontal/>}</span><strong>{String(label)}</strong><em>{ready ? "Sẵn sàng" : "Chưa cấu hình"}</em></div>)}<div className="integration-row pair-row"><span className={data.integrations.extension ? "status-ok" : "status-neutral"}>{data.integrations.extension ? <Check/> : <MoreHorizontal/>}</span><strong>Chrome extension</strong><button onClick={pair}>{data.integrations.extension ? "Pair thiết bị khác" : "Pair extension"}</button></div>{pairing && <div className="pair-code"><small>Dán một lần vào popup · hết hạn sau 2 phút</small><code>{pairing}</code><button onClick={() => void navigator.clipboard.writeText(pairing)}>Copy pairing phrase</button></div>}</section></div></>;
}

function ActivityDock({ tasks, events }: { tasks: Bootstrap["tasks"]; events: TaskEvent[] }) {
  const active = tasks.filter((task) => ["queued", "running"].includes(task.status));
  if (!active.length && !events.length) return null;
  return <div className="activity-dock" role="status" aria-live="polite"><Activity size={15}/><div><strong>{active.length ? `${active.length} tác vụ đang chạy` : "Hoạt động gần đây"}</strong><span>{active[0]?.phase || eventLabel(events.at(-1)?.event_type || "ready")}</span></div>{active.length ? <RefreshCw className="spin" size={15}/> : <Check size={15}/>}</div>;
}

function CommandPalette({ data, onClose, onNavigate, onJob }: { data: Bootstrap; onClose: () => void; onNavigate: (view: ViewName) => void; onJob: (job: Job) => void }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  useEffect(() => { inputRef.current?.focus(); }, []);
  const matchingJobs = data.jobs.filter((job) => `${job.company} ${job.title} ${job.location}`.toLowerCase().includes(query.toLowerCase())).slice(0, 4);
  const matchingNav = NAV.filter((item) => item.label.toLowerCase().includes(query.toLowerCase()));
  return <m.div className="palette-backdrop" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onMouseDown={onClose}><m.div className="command-palette" initial={{ opacity: 0, y: -8, scale: .99 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0 }} onMouseDown={(event) => event.stopPropagation()}><label><Search/><input ref={inputRef} value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === "Enter" && matchingJobs[0] && onJob(matchingJobs[0])} placeholder="Tìm job hoặc chạy một lệnh…"/><kbd>ESC</kbd></label>{matchingNav.length > 0 && <p>ĐI ĐẾN</p>}{matchingNav.map((item) => { const Icon = item.icon; return <button key={item.id} onClick={() => onNavigate(item.id)}><Icon/><span>{item.label}</span><ChevronRight/></button>; })}<p>{query ? "KẾT QUẢ" : "GỢI Ý"}</p>{matchingJobs.map((job) => <button key={job.entity_id} onClick={() => onJob(job)}><div className="company-tile small">{initials(job.company)}</div><span>{job.title}<small>{job.company} · {job.score} match</small></span><ChevronRight/></button>)}</m.div></m.div>;
}

function JobRow({ job, index, onClick }: { job: Job; index: number; onClick: () => void }) {
  return <m.button className="job-row" onClick={onClick} layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(index, 3) * .04 }}><CompanyLogo job={job}/><div className="job-row-main"><strong>{job.title}</strong><p className="job-company">{job.company}</p><div className="job-row-meta"><span><MapPin size={11}/>{compactLocation(job.location)}</span><span><Clock3 size={11}/>{job.freshness}</span><span>{roleLabel(job.role_family)}</span><span>{sourceLabel(job.source)}</span></div><div className="job-row-reasons">{job.reasons.slice(0, 2).map((reason) => <span key={reason}>{reason}</span>)}</div></div><span className={`bucket bucket-${job.bucket}`}>{job.bucket}</span><div className="mini-score"><strong>{job.score}</strong><small>match</small></div><ChevronRight size={17}/></m.button>;
}

function CompanyLogo({ job, size = "medium" }: { job: Job; size?: "small" | "medium" | "large" }) {
  const domain = companyDomain(job.company, job.url);
  const logo = domain ? `https://www.google.com/s2/favicons?domain_url=${encodeURIComponent(`https://${domain}`)}&sz=128` : null;
  return <span className={`company-logo ${size}`} aria-hidden="true"><span>{initials(job.company)}</span>{logo && <img src={logo} alt="" loading="lazy" referrerPolicy="no-referrer" onError={(event) => { event.currentTarget.hidden = true; }}/>}</span>;
}

function ScoreRing({ score }: { score: number }) { return <div className="score-ring" style={{ "--score": `${score * 3.6}deg` } as React.CSSProperties}><div><strong>{score}</strong><span>match</span></div></div>; }
function initials(value: string) { return value.split(/\s+/).map((part) => part[0]).join("").slice(0, 2).toUpperCase(); }
function compactLocation(value: string) {
  return value.replace(/^Not Available,?\s*/i, "").replace(/Ho_Chi_Minh_City/gi, "Hồ Chí Minh").replace(/Vietnam|Viet Nam|VN/gi, "").replace(/,\s*,/g, ",").replace(/[\s,]+$/, "").trim() || "Việt Nam";
}
function roleLabel(value?: string | null) { return ({ AI_ML_EDGE: "AI / ML · Edge", AIOPS_CLOUD: "AIOps · Cloud", PYTHON_SWE: "Python · SWE" } as Record<string, string>)[value || ""] || "Tech"; }
function sourceLabel(value: string) { return ({ workday: "Workday", greenhouse: "Greenhouse", itviec: "ITviec", topdev: "TopDev", lever: "Lever", ashby: "Ashby" } as Record<string, string>)[value.toLowerCase()] || value; }
function employmentLabel(job: Job) {
  if (job.employment_type) return job.employment_type.replaceAll("_", " ");
  if (/intern/i.test(job.title)) return "Internship";
  if (/fresher|junior/i.test(job.title)) return "Fresher / Junior";
  return job.work_mode ? job.work_mode.replaceAll("_", " ") : "Full-time";
}
function companyDomain(company: string, url: string) {
  const normalized = company.toLowerCase();
  const known: Array<[RegExp, string]> = [
    [/innotech vietnam/, "innotech-vn.com"], [/intel/, "intel.com"], [/avepoint/, "avepoint.com"],
    [/motorola solutions/, "motorolasolutions.com"], [/bosch/, "bosch.com"], [/\baxon\b/, "axon.com"],
    [/\btelnyx\b/, "telnyx.com"], [/nvidia/, "nvidia.com"], [/speechify/, "speechify.com"],
    [/flodesk/, "flodesk.com"], [/naver/, "navercorp.com"], [/dxc/, "dxc.com"],
    [/ntt data/, "nttdata.com"], [/\bvng\b/, "vng.com.vn"], [/hitachi/, "hitachi.com"],
    [/\bfpt\b/, "fptsoftware.com"], [/viettel/, "viettel.com.vn"], [/\btma\b/, "tma.vn"],
    [/kms technology/, "kms-technology.com"], [/nashtech/, "nashtechglobal.com"],
  ];
  const mapped = known.find(([pattern]) => pattern.test(normalized));
  if (mapped) return mapped[1];
  try {
    const hostname = new URL(url).hostname.replace(/^www\./, "");
    const ats = /itviec|topdev|workdayjobs|greenhouse|lever|ashbyhq|linkedin|facebook|google/i;
    return ats.test(hostname) ? null : hostname;
  } catch { return null; }
}
function eventLabel(value: string) { return value.replace(/^scan\.|^resume\.|^task\./, "").replaceAll(".", " · ").replaceAll("_", " "); }
function componentLabel(value: string) { return ({ skills: "Evidence skill fit", role: "Role family", seniority: "Seniority", location: "Location", freshness: "Freshness & trust", friction: "Apply friction" } as Record<string, string>)[value] || value; }
function componentMax(value: string) { return ({ skills: 30, role: 25, seniority: 20, location: 10, freshness: 10, friction: 5 } as Record<string, number>)[value] || 10; }
