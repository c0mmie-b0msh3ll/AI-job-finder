import { freshapplyFetch } from "../../../../lib/freshapply";

export async function PATCH(request: Request) {
  const body = await request.json();
  const sessionId = String(body.session_id || "");
  const response = await freshapplyFetch(`/v1/onboarding/sessions/${encodeURIComponent(sessionId)}/confirm`, {
    method: "PATCH", body: JSON.stringify({ target: body.target }),
  });
  return new Response(response.body, { status: response.status, headers: { "Content-Type": "application/json" } });
}
