import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const body = await request.json();
  const entityIds = Array.isArray(body.entity_ids) ? body.entity_ids.slice(0, 12) : [];
  const response = await freshapplyFetch("/v1/fit-explanations/batch", {
    method: "POST",
    body: JSON.stringify({ entity_ids: entityIds }),
  });
  const payload = await response.text();
  return new Response(payload, {
    status: response.status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}
