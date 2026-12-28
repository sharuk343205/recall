import { FileText, Mic, Link as LinkIcon, FileType2, Youtube, Puzzle, Sunset, GraduationCap, Castle } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { CaptureStatus } from "@/types/api";

export const sourceConfig: Record<string, { label: string; icon: LucideIcon }> = {
  text: { label: "Text", icon: FileText },
  voice: { label: "Voice", icon: Mic },
  url: { label: "Web page", icon: LinkIcon },
  pdf: { label: "PDF", icon: FileType2 },
  youtube: { label: "YouTube", icon: Youtube },
  extension: { label: "Extension", icon: Puzzle },
  reflection: { label: "Reflection", icon: Sunset },
  teach: { label: "Lesson", icon: GraduationCap },
  loci: { label: "Palace", icon: Castle },
};

/** Captures whose text is saved but which still need AI processing. */
export const unfinishedLabel: Partial<Record<CaptureStatus, string>> = {
  pending: "Processing",
  extraction_failed: "Not processed yet",
  questions_failed: "No questions yet",
};
