import { freshapplyFetch, mutationGuard } from "../../../lib/freshapply";

export async function POST(request: Request) {
  const blocked = mutationGuard(request);
  if (blocked) return blocked;
  const body = await request.json();
  const artifact = encodeURIComponent(String(body.artifact_id || ""));
  const response = await freshapplyFetch(`/v1/resumes/${artifact}/decisions`, {
    method: "PATCH", body: JSON.stringify({ accept: body.accept || [], reject: body.reject || [] }),
  });
  const result = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(result.data || result, { status: response.status });
}
