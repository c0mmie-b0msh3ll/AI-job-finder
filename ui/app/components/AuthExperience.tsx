"use client";
/* eslint-disable @next/next/no-html-link-for-pages -- Vinext RSC prefetch currently errors on next/link. */

import { ArrowRight, Mail, Radar, ShieldCheck, Sparkles } from "lucide-react";
import { useState } from "react";
import { createFreshApplyBrowserClient, supabaseConfigured } from "../../lib/supabase/client";

export function AuthExperience() {
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const configured = supabaseConfigured();

  const callback = () => {
    const requested = new URLSearchParams(window.location.search).get("next") || "/onboarding";
    const safe = requested.startsWith("/") && !requested.startsWith("//") ? requested : "/onboarding";
    return `${window.location.origin}/auth/callback?next=${encodeURIComponent(safe)}`;
  };
  const google = async () => {
    const client = createFreshApplyBrowserClient();
    if (!client) return;
    setBusy(true);
    const { error } = await client.auth.signInWithOAuth({ provider: "google", options: { redirectTo: callback() } });
    if (error) { setMessage(error.message); setBusy(false); }
  };
  const magicLink = async (event: React.FormEvent) => {
    event.preventDefault();
    const client = createFreshApplyBrowserClient();
    if (!client || !email.trim()) return;
    setBusy(true);
    const { error } = await client.auth.signInWithOtp({ email: email.trim(), options: { emailRedirectTo: callback() } });
    setMessage(error ? error.message : "Đã gửi magic link. Mở email để tiếp tục — không cần mật khẩu.");
    setBusy(false);
  };

  return <main className="auth-shell">
    <section className="auth-story">
      <a className="auth-brand" href="/"><span><Radar size={20}/></span>fresh/apply</a>
      <div className="auth-orbit" aria-hidden="true"><i/><i/><i/><span><Sparkles size={28}/></span></div>
      <p className="eyebrow mint">JOB RADAR CÓ BẰNG CHỨNG</p>
      <h1>Kể một lần.<br/><em>FreshApply canh job.</em></h1>
      <p>Profile riêng tư, shortlist có lý do và CV chỉ dùng những gì bạn thật sự đã làm.</p>
      <div className="auth-proof"><ShieldCheck size={17}/><span>CV private · Không mass apply · Bạn luôn tự Submit</span></div>
    </section>
    <section className="auth-card">
      <div><p className="eyebrow">THÀNH VIÊN MỚI</p><h2>Bắt đầu trong một phút.</h2><p>Google một chạm hoặc magic link qua email.</p></div>
      {configured ? <>
        <button className="google-button" onClick={google} disabled={busy}><span>G</span>Tiếp tục với Google<ArrowRight size={17}/></button>
        <div className="auth-divider"><i/>hoặc<i/></div>
        <form onSubmit={magicLink}><label htmlFor="auth-email">Email của bạn</label><div><Mail size={16}/><input id="auth-email" type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="you@example.com" required/></div><button disabled={busy}>Gửi magic link<ArrowRight size={16}/></button></form>
      </> : <div className="auth-local"><p>Cloud auth chưa được cấu hình trên máy này. Bạn vẫn có thể xem và QA toàn bộ onboarding bằng profile local.</p><a href="/onboarding?fresh=1">Mở onboarding local <ArrowRight size={16}/></a></div>}
      {message && <p className="auth-message" role="status">{message}</p>}
      <small>Bằng cách tiếp tục, bạn đồng ý để FreshApply dùng thông tin nghề nghiệp nhằm tìm job và tạo hồ sơ có kiểm chứng.</small>
    </section>
  </main>;
}
