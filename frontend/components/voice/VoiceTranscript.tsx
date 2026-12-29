"use client";

import { useEffect, useRef } from "react";
import { cn } from "@/lib/utils";
import type { TranscriptEntry } from "@/hooks/useVoiceAgent";

interface VoiceTranscriptProps {
  entries: TranscriptEntry[];
  /** What the learner is saying right now, still being recognised */
  partial?: string;
  className?: string;
}

export function VoiceTranscript({ entries, partial, className }: VoiceTranscriptProps) {
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [entries, partial]);

  if (entries.length === 0 && !partial) {
    return (
      <div
        className={cn(
          "rounded-lg border border-border bg-card p-4 text-center text-sm text-muted-foreground",
          className,
        )}
      >
        Conversation will appear here...
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      className={cn(
        "rounded-lg border border-border bg-card overflow-y-auto max-h-[60vh] p-4 space-y-3",
        className,
      )}
    >
      {entries.map((entry, i) => {
        const isAgent = entry.role === "agent";
        return (
          <div key={i} className={cn("flex gap-2 text-sm rounded-lg px-3 py-2", isAgent ? "bg-primary/5" : "bg-muted/50")}>
            <span
              className={cn(
                "font-semibold shrink-0",
                isAgent ? "text-primary" : "text-foreground",
              )}
            >
              {isAgent ? "ReCall:" : "You:"}
            </span>
            <span className="text-foreground/90">{entry.text}</span>
          </div>
        );
      })}
      {partial && (
        <div className="flex gap-2 text-sm rounded-lg px-3 py-2 bg-muted/50 opacity-60">
          <span className="font-semibold shrink-0 text-foreground">You:</span>
          <span className="italic text-foreground/90">{partial}</span>
        </div>
      )}
    </div>
  );
}
