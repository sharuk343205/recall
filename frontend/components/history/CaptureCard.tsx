import Link from "next/link";
import { truncateText, formatRelativeDate } from "@/lib/utils";
import { sourceConfig, unfinishedLabel } from "@/lib/captureStatus";
import { ChevronRight } from "lucide-react";
import type { CaptureListItem } from "@/types/api";

interface CaptureCardProps {
  capture: CaptureListItem;
}

export function CaptureCard({ capture }: CaptureCardProps) {
  const source = sourceConfig[capture.source_type] || sourceConfig.text;
  const SourceIcon = source.icon;

  return (
    <Link
      href={`/history/${capture.id}`}
      className="group flex items-center gap-3 rounded-xl border border-border bg-card p-4 hover:border-primary/30 hover:shadow-sm transition-all"
    >
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium leading-relaxed line-clamp-2">
          {truncateText(capture.raw_text, 150)}
        </p>
        <div className="flex flex-wrap items-center gap-2 mt-2 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5">
            <SourceIcon className="h-3 w-3" />
            {source.label}
          </span>
          {unfinishedLabel[capture.status] ? (
            <span className="font-medium text-yellow-700 dark:text-yellow-400">{unfinishedLabel[capture.status]}</span>
          ) : (
            <span>{capture.facts_count} facts</span>
          )}
          <span>·</span>
          <span>{formatRelativeDate(capture.created_at)}</span>
          {capture.tags?.length > 0 && (
            <>
              <span>·</span>
              {capture.tags.slice(0, 3).map((tag) => (
                <span
                  key={tag}
                  className="inline-flex items-center rounded-full bg-primary/10 text-primary px-2 py-0.5 text-[10px] font-medium"
                >
                  {tag}
                </span>
              ))}
              {capture.tags.length > 3 && (
                <span className="text-[10px]">+{capture.tags.length - 3}</span>
              )}
            </>
          )}
        </div>
      </div>
      <ChevronRight className="h-4 w-4 text-muted-foreground shrink-0 group-hover:text-primary transition-colors" />
    </Link>
  );
}
