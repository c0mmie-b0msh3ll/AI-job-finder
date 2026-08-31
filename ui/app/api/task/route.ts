import { freshapplyFetch } from "../../../lib/freshapply";

export async function GET(request: Request) {
  const taskId = new URL(request.url).searchParams.get("id") || "";
  const response = await freshapplyFetch(`/v1/tasks/${encodeURIComponent(taskId)}`);
  const body = await response.json().catch(() => ({ error: "backend_unavailable" }));
  return Response.json(body.data || body, { status: response.status });
}
