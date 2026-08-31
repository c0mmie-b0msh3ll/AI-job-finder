import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request, 1_000_000);
  if (blocked) return blocked;
  const body = await request.text();
  if (body.length > 1_000_000) return Response.json({ error: "too_large" }, { status: 413 });
  const response = await freshapplyFetch("/v1/inbox", { method: "POST", body });
  const result = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(result.data || result, { status: response.status });
}
