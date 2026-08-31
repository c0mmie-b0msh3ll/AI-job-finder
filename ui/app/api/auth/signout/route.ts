import { createFreshApplyServerClient } from "../../../../lib/supabase/server";

export async function POST() {
  const client = await createFreshApplyServerClient();
  if (client) await client.auth.signOut();
  return Response.json({ ok: true });
}
