import { freshapplyFetch } from "../../../lib/freshapply";

export async function GET(request: Request) {
  const artifact = new URL(request.url).searchParams.get("artifact") || "";
  const response = await freshapplyFetch(`/v1/resumes/${encodeURIComponent(artifact)}/pdf`);
  return new Response(response.body, {
    status: response.status,
    headers: { "Content-Type": response.headers.get("Content-Type") || "application/pdf", "Cache-Control": "no-store" },
  });
}
