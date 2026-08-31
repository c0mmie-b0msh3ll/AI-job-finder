import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const body = await request.json();
  const entity = encodeURIComponent(String(body.entity_id || ""));
  const response = await freshapplyFetch(`/v1/entities/${entity}/action`, {
    method: "PATCH", body: JSON.stringify({ action: body.action, hours: body.hours, reason: body.reason }),
  });
  const result = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(result.data || result, { status: response.status });
}
