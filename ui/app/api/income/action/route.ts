import { freshapplyFetch, mutationGuard } from "../../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const body = await request.json();
  const opportunityId = String(body.opportunity_id || "");
  const response = await freshapplyFetch(
    `/v1/income/opportunities/${encodeURIComponent(opportunityId)}/action`,
    { method: "POST", body: JSON.stringify({ state: body.state, note: body.note || "" }) },
  );
  const result = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(result.data || result, { status: response.status });
}
