import { freshapplyFetch, mutationGuard } from "../../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request, 1_000_000);
  if (blocked) return blocked;
  const body = await request.text();
  const response = await freshapplyFetch("/v1/income/opportunities/import", { method: "POST", body });
  const result = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(result.data || result, { status: response.status });
}
