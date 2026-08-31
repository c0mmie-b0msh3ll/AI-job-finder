import { freshapplyFetch } from "../../../../lib/freshapply";

export async function GET(request: Request) {
  const sessionId = new URL(request.url).searchParams.get("id") || "";
  const response = await freshapplyFetch(`/v1/onboarding/sessions/${encodeURIComponent(sessionId)}`);
  return new Response(response.body, { status: response.status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
}
