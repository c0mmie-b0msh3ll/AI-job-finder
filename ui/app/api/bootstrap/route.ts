import { demoBootstrap } from "../../../lib/demo";
import { freshapplyFetch } from "../../../lib/freshapply";

export async function GET() {
  try {
    const response = await freshapplyFetch("/v1/bootstrap");
    if (!response.ok) throw new Error(`FreshApply ${response.status}`);
    const body = await response.json();
    return Response.json(body.data || body, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return Response.json(demoBootstrap, {
      headers: { "Cache-Control": "no-store", "X-FreshApply-Mode": "preview" },
    });
  }
}
