import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const body = await request.json();
  const entity = encodeURIComponent(String(body.entity_id || ""));
  const response = await freshapplyFetch(`/v1/entities/${entity}/fit-explanation`, { method: "POST", body: "{}" });
  const payload = await response.text();
  return new Response(payload, { status: response.status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
}
