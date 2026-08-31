"use client";
/* eslint-disable @next/next/no-html-link-for-pages -- Vinext RSC prefetch currently errors on next/link. */

import {
  ArrowRight, BriefcaseBusiness, Check, ChevronRight, FileText, MapPin,
  MessageSquareText, Radar, RefreshCw, ShieldCheck, Sparkles, Target, Upload, WandSparkles, X,
} from "lucide-react";
import { AnimatePresence, LayoutGroup, LazyMotion, MotionConfig, useReducedMotion } from "motion/react";
import * as m from "motion/react-m";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Job, JobDescriptionSections, OnboardingSession, ProfileTarget, Task, TaskEvent } from "../../lib/types";
import { createFreshApplyBrowserClient, supabaseConfigured } from "../../lib/supabase/client";

type Stage = "input" | "extracting" | "clarify" | "review" | "scanning" | "reveal" | "empty";
type Candidate = Pick<Job, "entity_id" | "title" | "company" | "location" | "source"> & {
  score?: number; bucket?: string; description_excerpt?: string; jd_sections?: JobDescriptionSections;
  scan_signal?: "shortlisted" | "outside_location";
};
const loadMotionFeatures = () => import("../motion-features").then((module) => module.default);

function unwrap<T>(value: { data?: T } | T): T { return ((value as { data?: T }).data || value) as T; }

export function OnboardingExperience() {
  const reduced = useReducedMotion();
  const [stage, setStage] = useState<Stage>("input");
  const [mode, setMode] = useState<"prompt" | "cv">("prompt");
  const [prompt, setPrompt] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [session, setSession] = useState<OnboardingSession | null>(null);
  const [answer, setAnswer] = useState("");
  const [target, setTarget] = useState<ProfileTarget>({ roles: [], locations: [], level: "" });
  const [taskId, setTaskId] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [phase, setPhase] = useState("Đang chuẩn bị radar");
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const scanStartedAt = useRef(0);

  useEffect(() => {
    void fetch("/api/auth/session", { cache: "no-store" }).then((response) => response.json()).then((identity) => {
      if (identity.configured && !identity.user) location.replace(`/auth?next=${encodeURIComponent(location.pathname)}`);
    });
  }, []);

  const applySession = useCallback((next: OnboardingSession) => {
    setSession(next);
    setTarget(next.extracted.target);
    setStage(next.status === "needs_clarification" ? "clarify" : "review");
  }, []);

  useEffect(() => {
    if (new URLSearchParams(location.search).get("fresh") === "1") return;
    let active = true;
    void fetch("/api/onboarding", { cache: "no-store" })
      .then(async (response) => response.ok ? response.json() : null)
      .then(async (envelope) => {
        if (!active || !envelope) return;
        const profile = envelope.data || envelope;
        const latest = profile.latest_session;
        if (!latest?.session_id) return;
        const sessionResponse = await fetch(`/api/onboarding/session?id=${encodeURIComponent(latest.session_id)}`, { cache: "no-store" });
        if (!active || !sessionResponse.ok) return;
        const sessionEnvelope = await sessionResponse.json();
        const restored = unwrap<OnboardingSession>(sessionEnvelope);
        if (["needs_clarification", "review_ready"].includes(restored.status)) {
          applySession(restored);
        } else if (restored.status === "confirmed" && profile.latest_task?.task_id) {
          setSession(restored);
          setTarget(restored.extracted.target);
          setTaskId(profile.latest_task.task_id);
          scanStartedAt.current = performance.now();
          setStage("scanning");
        }
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, [applySession]);

  const submit = async () => {
    setError("");
    if (mode === "prompt" && !prompt.trim()) { setError("Kể FreshApply một chút về bạn trước nhé."); return; }
    if (mode === "cv" && !file) { setError("Chọn một file PDF hoặc DOCX trước nhé."); return; }
    if (file && file.size > 10 * 1024 * 1024) { setError("CV cần nhỏ hơn 10 MB."); return; }
    setStage("extracting");
    const body: BodyInit = mode === "cv" ? (() => { const data = new FormData(); data.append("file", file as File); return data; })() : JSON.stringify({ text: prompt });
    const response = await fetch("/api/onboarding", { method: "POST", body, headers: mode === "prompt" ? { "Content-Type": "application/json" } : undefined });
    const payload = await response.json();
    if (!response.ok) { setError(payload?.error?.message || payload?.detail?.message || "FreshApply chưa đọc được nội dung này."); setStage("input"); return; }
    applySession(unwrap<OnboardingSession>(payload));
  };

  const clarify = async () => {
    if (!session || !answer.trim()) return;
    setError("");
    const response = await fetch("/api/onboarding/answer", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: session.session_id, text: answer }) });
    const payload = await response.json();
    if (!response.ok) { setError(payload?.error?.message || "Chưa lưu được câu trả lời."); return; }
    setAnswer(""); applySession(unwrap<OnboardingSession>(payload));
  };

  const confirm = async () => {
    if (!session) return;
    setError("");
    const response = await fetch("/api/onboarding/confirm", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: session.session_id, target }) });
    if (!response.ok) { const payload = await response.json(); setError(payload?.error?.message || "Ba trường mục tiêu vẫn chưa đủ."); return; }
    scanStartedAt.current = performance.now();
    setStage("scanning"); setProgress(1); setCandidates([]); setJobs([]);
    const match = await fetch("/api/onboarding/match", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: session.session_id }) });
    const payload = await match.json();
    if (!match.ok) { setError(payload?.error?.message || "Radar chưa thể bắt đầu."); setStage("review"); return; }
    setTaskId(unwrap<{ task_id: string }>(payload).task_id);
  };

  useEffect(() => {
    if (!taskId || stage !== "scanning") return;
    const receive = (item: TaskEvent) => {
      try {
        if (item.task_id !== taskId || item.event_type !== "match.candidate.observed") return;
        const raw = item.payload.candidate as Candidate;
        if (!raw?.entity_id) return;
        setCandidates((current) => current.some((candidate) => candidate.entity_id === raw.entity_id) ? current : [...current, { ...raw, score: Number(item.payload.score || 0), bucket: String(item.payload.bucket || "") }].slice(-12));
      } catch { /* event replay remains best-effort; task snapshot is authoritative */ }
    };
    if (supabaseConfigured()) {
      const client = createFreshApplyBrowserClient();
      if (!client) return;
      let channel: ReturnType<typeof client.channel> | null = null;
      void client.auth.getUser().then(({ data }) => {
        if (!data.user) return;
        channel = client.channel(`user:${data.user.id}:tasks`, { config: { private: true } })
          .on("broadcast", { event: "task_event" }, (message) => {
            const row = (message.payload || {}) as TaskEvent;
            receive(row);
          })
          .subscribe();
      });
      return () => { if (channel) void client.removeChannel(channel); };
    }
    const stream = new EventSource("/api/events");
    stream.onmessage = (event) => receive(JSON.parse(event.data) as TaskEvent);
    return () => stream.close();
  }, [taskId, stage]);

  useEffect(() => {
    if (!taskId || stage !== "scanning") return;
    let alive = true;
    const poll = async () => {
      while (alive) {
        const response = await fetch(`/api/task?id=${encodeURIComponent(taskId)}`, { cache: "no-store" });
        const task = (await response.json()) as Task & { result?: { jobs?: Job[]; observed?: Candidate[]; first_results_ready?: boolean } };
        const next = Number(task.progress?.completed || 0);
        setProgress((current) => Math.max(current, next));
        setPhase(phaseLabel(task.phase));
        if (["succeeded", "failed", "partial"].includes(task.status)) {
          if (task.status === "succeeded") {
            const readyJobs = task.result?.jobs || [];
            setJobs(readyJobs);
            setCandidates((current) => current.length ? current : (task.result?.observed || readyJobs).slice(0, 12).map((job) => ({ ...job })));
            setProgress(100);
            const elapsed = performance.now() - scanStartedAt.current;
            const remaining = reduced ? 100 : Math.max(900, 4600 - elapsed);
            await new Promise((resolve) => setTimeout(resolve, remaining));
            if (alive) setStage(readyJobs.length ? "reveal" : "empty");
          } else { setError("Radar bị gián đoạn. Dữ liệu partial không được giả thành kết quả hoàn chỉnh."); setStage("review"); }
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, 320));
      }
    };
    void poll();
    return () => { alive = false; };
  }, [taskId, stage, reduced]);

  const reset = () => { setStage("input"); setSession(null); setTaskId(null); setProgress(0); setCandidates([]); setJobs([]); setError(""); };

  return <MotionConfig reducedMotion="user"><LazyMotion features={loadMotionFeatures} strict><LayoutGroup id="onboarding"><main className={`onboarding-shell stage-${stage}`}>
    <header className="onboarding-top"><a href="/" className="auth-brand"><span><Radar size={19}/></span>fresh/apply</a><div><span>{stageIndex(stage)}</span><i/><em>Profile → Radar → CV</em></div><a href="/">Thoát</a></header>
    <AnimatePresence mode="wait" initial={false}>
      {stage === "input" && <InputStage key="input" mode={mode} setMode={setMode} prompt={prompt} setPrompt={setPrompt} file={file} setFile={setFile} dragging={dragging} setDragging={setDragging} fileRef={fileRef} submit={submit} error={error}/>} 
      {stage === "extracting" && <ExtractingStage key="extracting" source={file?.name || "mô tả của bạn"}/>} 
      {stage === "clarify" && session && <ClarifyStage key="clarify" session={session} answer={answer} setAnswer={setAnswer} submit={clarify} error={error}/>} 
      {stage === "review" && session && <ReviewStage key="review" session={session} target={target} setTarget={setTarget} confirm={confirm} reset={reset} error={error}/>} 
      {stage === "scanning" && <ScanningStage key="scanning" progress={progress} phase={phase} candidates={candidates} reduced={Boolean(reduced)}/>} 
      {stage === "reveal" && <RevealStage key="reveal" jobs={jobs} reset={reset}/>} 
      {stage === "empty" && <EmptyStage key="empty" edit={()=>setStage("review")} reset={reset}/>} 
    </AnimatePresence>
  </main></LayoutGroup></LazyMotion></MotionConfig>;
}

function InputStage({ mode, setMode, prompt, setPrompt, file, setFile, dragging, setDragging, fileRef, submit, error }: {
  mode: "prompt"|"cv"; setMode:(value:"prompt"|"cv")=>void; prompt:string; setPrompt:(value:string)=>void; file:File|null; setFile:(value:File|null)=>void; dragging:boolean; setDragging:(value:boolean)=>void; fileRef:React.RefObject<HTMLInputElement|null>; submit:()=>void; error:string;
}) {
  const choose = (next: "prompt"|"cv") => setMode(next);
  return <m.section className="onboarding-input" initial={{opacity:0,y:18}} animate={{opacity:1,y:0}} exit={{opacity:0,y:-12}}>
    <div className="onboarding-copy"><p className="eyebrow mint">HELLO, NEW SIGNAL</p><h1>Bạn là ai?<br/><span>Kể theo cách của bạn.</span></h1><p>Không có form dài. FreshApply sẽ đọc CV hoặc hiểu lời kể tự nhiên, rồi chỉ hỏi những gì thật sự còn thiếu.</p><div className="privacy-note"><ShieldCheck size={17}/><span>Contact được tách riêng. AI chỉ nhận phần thông tin nghề nghiệp cần thiết.</span></div></div>
    <div className="input-console"><div className="input-tabs"><button className={mode === "prompt" ? "active" : ""} onClick={() => choose("prompt")}><MessageSquareText/>Kể về bản thân</button><button className={mode === "cv" ? "active" : ""} onClick={() => choose("cv")}><Upload/>Tải CV lên</button></div>
      {mode === "prompt" ? <div className="prompt-panel"><label htmlFor="profile-story">Kể FreshApply bạn đang ở đâu, muốn làm role gì và ở level nào.</label><textarea id="profile-story" value={prompt} onChange={(event)=>setPrompt(event.target.value)} placeholder="Ví dụ: Mình là sinh viên năm cuối ngành AI ở Đà Nẵng, đang tìm internship hoặc fresher AI/ML. Mình từng làm Computer Vision với Python, TensorRT…"/><div><span>{prompt.length.toLocaleString("vi-VN")} ký tự</span><button onClick={submit}>Đọc profile của tôi<WandSparkles size={17}/></button></div></div> : <div className={`upload-panel ${dragging ? "dragging" : ""}`} role="button" tabIndex={0} onKeyDown={(event)=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();fileRef.current?.click();}}} onDragOver={(event)=>{event.preventDefault();setDragging(true);}} onDragLeave={()=>setDragging(false)} onDrop={(event)=>{event.preventDefault();setDragging(false);setFile(event.dataTransfer.files[0] || null);}} onClick={()=>fileRef.current?.click()}><input ref={fileRef} type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" onChange={(event)=>setFile(event.target.files?.[0] || null)}/>{file ? <><span className="file-ready"><FileText size={27}/><i><strong>{file.name}</strong><small>{(file.size/1024/1024).toFixed(2)} MB · sẵn sàng đọc</small></i><Check size={20}/></span><button onClick={(event)=>{event.stopPropagation();void submit();}}>Bắt đầu với CV này<ArrowRight size={17}/></button></> : <><span className="upload-icon"><Upload size={24}/></span><strong>Thả PDF hoặc DOCX vào đây</strong><p>hoặc click để chọn · tối đa 10 MB</p></>}</div>}
      {error && <p className="onboarding-error"><X size={14}/>{error}</p>}
    </div>
  </m.section>;
}

function ExtractingStage({ source }: { source:string }) {
  const labels = ["identity", "experience", "skills", "projects", "target"];
  return <m.section className="extract-stage" initial={{opacity:0}} animate={{opacity:1}} exit={{opacity:0}}><div className="extract-core"><span><FileText size={31}/></span><i/><i/><i/></div><p className="eyebrow">CAREER VAULT ĐANG MỞ</p><h1>Đang đọc <span>{source}</span></h1><div className="extract-stream">{labels.map((label,index)=><m.span key={label} initial={{opacity:0,y:16}} animate={{opacity:1,y:0}} transition={{delay:index*.16}}><Check size={12}/>{label}</m.span>)}</div><p>Contact ở lại private. Evidence đang được gắn provenance.</p></m.section>;
}

function ClarifyStage({session,answer,setAnswer,submit,error}:{session:OnboardingSession;answer:string;setAnswer:(value:string)=>void;submit:()=>void;error:string}) {
  return <m.section className="clarify-stage" initial={{opacity:0,y:14}} animate={{opacity:1,y:0}} exit={{opacity:0}}><div className="agent-avatar"><Sparkles size={22}/></div><p className="eyebrow mint">CHỈ CÒN {session.missing_fields.length} MẢNH GHÉP</p><h1>Mình hiểu phần lớn rồi.<br/><span>Bổ sung chút này nhé.</span></h1><div className="agent-questions">{session.questions.map((question,index)=><m.div key={question} initial={{opacity:0,x:-12}} animate={{opacity:1,x:0}} transition={{delay:index*.08}}><span>{index+1}</span><p>{question}</p></m.div>)}</div><div className="clarify-input"><textarea aria-label="Câu trả lời bổ sung" value={answer} onChange={(event)=>setAnswer(event.target.value)} placeholder="Trả lời tự nhiên trong một câu là được…" onKeyDown={(event)=>{if((event.ctrlKey||event.metaKey)&&event.key==="Enter")submit();}}/><button onClick={submit}>Tiếp tục<ArrowRight size={17}/></button></div>{error&&<p className="onboarding-error"><X size={14}/>{error}</p>}<small>Ctrl + Enter để gửi</small></m.section>;
}

function ReviewStage({session,target,setTarget,confirm,reset,error}:{session:OnboardingSession;target:ProfileTarget;setTarget:(value:ProfileTarget)=>void;confirm:()=>void;reset:()=>void;error:string}) {
  const setList=(key:"roles"|"locations",value:string)=>setTarget({...target,[key]:value.split(",").map(item=>item.trim()).filter(Boolean)});
  return <m.section className="review-stage" initial={{opacity:0,y:14}} animate={{opacity:1,y:0}} exit={{opacity:0}}><div className="review-heading"><div><p className="eyebrow mint">PROFILE LOCK</p><h1>Radar sẽ tìm theo<br/><span>ba tín hiệu này.</span></h1></div><div className="evidence-count"><ShieldCheck/><strong>{session.extracted.facts.length}</strong><span>evidence<br/>đã đọc</span></div></div><div className="target-editor"><label><BriefcaseBusiness/><span>ROLE</span><input value={target.roles.join(", ")} onChange={(event)=>setList("roles",event.target.value)}/></label><label><MapPin/><span>LOCATION</span><input value={target.locations.join(", ")} onChange={(event)=>setList("locations",event.target.value)}/></label><label><Target/><span>LEVEL</span><input value={target.level} onChange={(event)=>setTarget({...target,level:event.target.value})}/></label></div><div className="evidence-peek"><p className="eyebrow">FRESHAPPLY ĐÃ HIỂU</p>{session.extracted.facts.slice(0,5).map((fact,index)=><m.article key={fact.id} initial={{opacity:0,y:8}} animate={{opacity:1,y:0}} transition={{delay:index*.05}}><code>{fact.id}</code><span>{fact.text}</span><Check size={14}/></m.article>)}</div>{error&&<p className="onboarding-error"><X size={14}/>{error}</p>}<div className="review-actions"><button onClick={reset}>Đọc lại</button><button onClick={confirm}><Radar size={17}/>Bắt đầu tìm job<ArrowRight size={17}/></button></div></m.section>;
}

function ScanningStage({progress,phase,candidates,reduced}:{progress:number;phase:string;candidates:Candidate[];reduced:boolean}) {
  const [focusIndex,setFocusIndex]=useState(0);
  useEffect(()=>{if(!candidates.length||reduced)return;let timer:ReturnType<typeof setTimeout>;let stopped=false;const rotate=()=>{timer=setTimeout(()=>{if(stopped)return;setFocusIndex(index=>(index+1)%candidates.length);rotate();},620);};rotate();return()=>{stopped=true;clearTimeout(timer);};},[candidates.length,reduced]);
  const current=candidates[focusIndex%candidates.length]||candidates.at(-1);
  const requirement=current?.jd_sections?.requirements?.[0]||current?.jd_sections?.responsibilities?.[0]||current?.description_excerpt;
  return <m.section className={`magical-scan ${reduced?"reduced":""}`} initial={{opacity:0}} animate={{opacity:1}} exit={{opacity:0,scale:.98}}><div className="scan-noise"/><div className="scan-status"><span className="live-dot"/><p>{phase}</p><em>{Math.round(progress)}%</em></div><div className="title-orbit" aria-hidden="true">{candidates.map((candidate,index)=><m.span key={candidate.entity_id} className={`orbit-title orbit-${index%12} ${candidate.entity_id===current?.entity_id?"active":""}`} initial={{opacity:0,scale:.7}} animate={{opacity:candidate.entity_id===current?.entity_id?1:.56,scale:candidate.entity_id===current?.entity_id?1.06:1}}><b>{candidate.title}</b><small>{candidate.company}</small></m.span>)}<i className="orbit-line line-a"/><i className="orbit-line line-b"/><i className="orbit-line line-c"/></div><m.div className="scan-center" layoutId={current?`job-${current.entity_id}`:"scan-core"}><span><Radar size={23}/></span><p>ĐANG ĐỌC JOB THẬT · {current?.source||"SOURCE"}</p><AnimatePresence mode="wait"><m.div className="scan-changing" key={current?.entity_id||phase} initial={{opacity:0,y:16,filter:"blur(7px)"}} animate={{opacity:1,y:0,filter:"blur(0px)"}} exit={{opacity:0,y:-14,filter:"blur(5px)"}}><h1>{current?.title||"Đang chạm vào nguồn job thật…"}</h1><em>{current?`${current.company} · ${current.location}`:"Không dùng title giả trong lúc chờ"}</em>{requirement&&<small><Sparkles size={11}/>{requirement}</small>}</m.div></AnimatePresence></m.div><div className="scan-meter"><i style={{width:`${progress}%`}}/><span>{progress<70?"Đọc title · company · JD":progress<85?"Normalize & dedup":progress<95?"Xếp hạng riêng cho bạn":"Đóng gói shortlist"}</span><strong>{Math.round(progress)} / 100</strong></div><div className="candidate-ledger">{candidates.slice(-4).map(candidate=><span key={candidate.entity_id}><Check size={11}/>{candidate.company}<i>{candidate.title}</i></span>)}</div></m.section>;
}

function RevealStage({jobs,reset}:{jobs:Job[];reset:()=>void}) {
  return <m.section className="reveal-stage" initial={{opacity:0}} animate={{opacity:1}}><div className="reveal-heading"><div><p className="eyebrow mint">FIRST MATCHES READY</p><h1>Tìm thấy <span>{jobs.length} tín hiệu</span><br/>đáng để bạn xem.</h1><p>Các nguồn còn lại vẫn tiếp tục chạy nền. Chọn một job để FreshApply bắt đầu tạo CV thật.</p></div><span><RefreshCw className="spin" size={14}/>Tiếp tục tìm trong nền</span></div><div className={`reveal-grid count-${Math.min(jobs.length,3)}`}>{jobs.slice(0,6).map((job,index)=><m.button key={job.entity_id} layoutId={`job-${job.entity_id}`} initial={{opacity:0,y:28,rotate:index%2?1.5:-1.5}} animate={{opacity:1,y:0,rotate:0}} transition={{delay:index*.07}} onClick={()=>{location.href=`/jobs/${job.entity_id}/resume`;}}><header><i>{initials(job.company)}</i><span className={`bucket bucket-${job.bucket}`}>{job.bucket}</span></header><small>{job.company}</small><h2>{job.title}</h2><p><MapPin size={12}/>{job.location}</p>{job.jd_sections&&<section className="reveal-jd"><strong>JD chính chủ · {job.description_length?.toLocaleString("vi-VN")} ký tự</strong><p>{job.jd_sections.responsibilities[0]||job.jd_sections.summary}</p><div>{job.jd_sections.must_have_tags.slice(0,5).map(tag=><span key={tag}>{tag}</span>)}</div></section>}<div><strong>{job.score}</strong><span>% match</span><i/></div><footer><Sparkles size={13}/>{job.reasons[0]||"Evidence fit đã được xếp hạng"}<ChevronRight size={15}/></footer></m.button>)}</div><button className="start-over" onClick={reset}>Điều chỉnh profile và tìm lại</button></m.section>;
}

function EmptyStage({edit,reset}:{edit:()=>void;reset:()=>void}) { return <m.section className="empty-onboarding" initial={{opacity:0,y:12}} animate={{opacity:1,y:0}}><span><Radar size={33}/></span><p className="eyebrow">RADAR TRẢ KẾT QUẢ THẬT</p><h1>Chưa có A/B match<br/>trong lần quét này.</h1><p>Không có job giả để lấp màn hình. Bạn có thể sửa ngay ba tín hiệu đã nhập mà không cần upload hay kể lại từ đầu.</p><div className="empty-actions"><button onClick={edit}>Sửa role · location · level<ArrowRight size={16}/></button><button onClick={reset}>Bắt đầu lại</button></div></m.section>; }

function stageIndex(stage:Stage){return stage==="input"||stage==="extracting"||stage==="clarify"||stage==="review"?"01":stage==="scanning"?"02":"03";}
function initials(value:string){return value.split(/\s+/).map(part=>part[0]).join("").slice(0,2).toUpperCase();}
function phaseLabel(value:string){return ({contacting_priority_sources:"Đang mở các nguồn ưu tiên",reading_real_jobs:"Đang đọc job thật",canonicalizing:"Đang gộp tín hiệu trùng",personalized_ranking:"Đang xếp hạng riêng cho bạn",first_matches_ready:"First matches đã sẵn sàng",no_matches:"Đã kiểm tra xong"} as Record<string,string>)[value]||value.replaceAll("_"," ");}
