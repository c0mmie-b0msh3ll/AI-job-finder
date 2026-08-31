import { freshapplyFetch } from "../../../../lib/freshapply";

export async function POST(request: Request) {
  const body = await request.json();
  const sessionId = String(body.session_id || "");
  const response = await freshapplyFetch(`/v1/onboarding/sessions/${encodeURIComponent(sessionId)}/match`, {
    method: "POST", body: "{}",
  });
  return new Response(response.body, { status: response.status, headers: { "Content-Type": "application/json" } });
}
