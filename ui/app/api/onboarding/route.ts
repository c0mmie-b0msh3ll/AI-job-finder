import { freshapplyFetch } from "../../../lib/freshapply";

export async function GET() {
  const response = await freshapplyFetch("/v1/onboarding/me");
  return new Response(response.body, { status: response.status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
}

export async function POST(request: Request) {
  const contentType = request.headers.get("content-type") || "";
  const body = contentType.startsWith("multipart/form-data") ? await request.formData() : await request.text();
  const response = await freshapplyFetch("/v1/onboarding/sessions", {
    method: "POST", body: body as BodyInit,
    headers: typeof body === "string" ? { "Content-Type": "application/json" } : undefined,
  });
  return new Response(response.body, { status: response.status, headers: { "Content-Type": "application/json" } });
}
