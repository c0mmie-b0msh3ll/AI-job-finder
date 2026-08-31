import { FreshApplyApp } from "../../../components/FreshApplyApp";

export default async function ResumePage({ params }: { params: Promise<{ entityId: string }> }) {
  const { entityId } = await params;
  return <FreshApplyApp initialView="radar" initialEntityId={entityId} initialResume />;
}
