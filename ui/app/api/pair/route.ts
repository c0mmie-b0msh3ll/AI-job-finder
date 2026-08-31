import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const response = await freshapplyFetch("/v1/pairing/challenges", { method: "POST", body: "{}" });
  const body = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(body.data || body, { status: response.status });
}
