import { CaptureDetailView } from "@/components/history/CaptureDetailView";

interface CaptureDetailPageProps {
  params: Promise<{ id: string }>;
}

export default async function CaptureDetailPage({ params }: CaptureDetailPageProps) {
  return <CaptureDetailView captureId={(await params).id} />;
}
