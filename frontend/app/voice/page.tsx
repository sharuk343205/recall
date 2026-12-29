"use client";

import { useCallback, useState, useEffect } from "react";
import { useVoiceAgent } from "@/hooks/useVoiceAgent";
import { VoiceOrb } from "@/components/voice/VoiceOrb";
import { VoiceTranscript } from "@/components/voice/VoiceTranscript";
import { VoiceProgress } from "@/components/voice/VoiceProgress";
import { VoiceReviewQueue, type VoiceReviewItem } from "@/components/voice/VoiceReviewQueue";
import { Button } from "@/components/ui/button";
import { toast } from "@/hooks/use-toast";
import { forgetCall, getLastCall } from "@/lib/api";
import { cn, formatRelativeDate } from "@/lib/utils";
import type { LastCall } from "@/types/api";

const SUGGESTION_CHIPS = [
  { label: "Quiz me", icon: "🧠" },
  { label: "Teach me a topic", icon: "📚" },
  { label: "Let me explain something", icon: "🗣️" },
  { label: "Save what I learned today", icon: "💡" },
  { label: "How am I doing?", icon: "📊" },
];

export default function VoicePage() {
  const {
    status,
    isAgentSpeaking,
    isUserSpeaking,
    transcript,
    partial,
    notice,
    error,
    sessionDuration,
    lastFunctionResult,
    sessionSummary,
    connect,
    disconnect,
  } = useVoiceAgent();

  const isActive = status === "active" || status === "ready";
  const isConnecting = status === "connecting";

  // What the tutor remembers of the previous call; the page works without it
  const [lastCall, setLastCall] = useState<LastCall | null>(null);
  useEffect(() => {
    getLastCall().then(setLastCall).catch(() => {});
  }, []);

  const handleForget = async (id: string) => {
    try {
      await forgetCall(id);
      setLastCall(null);
    } catch {
      toast({ title: "Couldn't forget that call", variant: "destructive" });
    }
  };

  // Track voice review queue state
  const [reviewQueue, setReviewQueue] = useState<VoiceReviewItem[]>([]);
  const [reviewCurrent, setReviewCurrent] = useState(0);
  const [reviewTotal, setReviewTotal] = useState(0);
  const [reviewActive, setReviewActive] = useState(false);

  // Last evaluation result for visual feedback
  const [lastEval, setLastEval] = useState<{
    score: string;
    feedback: string;
    correct_answer: string;
  } | null>(null);

  useEffect(() => {
    if (!lastFunctionResult) return;
    const { name, result: r } = lastFunctionResult;
    if (r.error) return;

    if (name === "grade_answer") {
      setLastEval({
        score: (r.score as string) || "",
        feedback: (r.feedback as string) || "",
        correct_answer: (r.correct_answer as string) || "",
      });
      window.dispatchEvent(new CustomEvent("review-completed"));
    }

    // Starting a review, moving on and skipping all carry the next question, in
    // slightly different places.
    const started = r.first_question as Record<string, unknown> | undefined;
    const next = started ?? (r.next_question as Record<string, unknown> | undefined) ?? (r.question_number ? r : undefined);

    if (r.done) {
      setReviewActive(false);
      setReviewQueue([]);
    } else if (next) {
      const item: VoiceReviewItem = {
        question_id: next.question_id as string,
        question_text: (next.question_text as string) || "",
        question_type: (next.question_type as string) || "recall",
        question_number: (next.question_number as number) || 1,
      };
      if (started) setLastEval(null);
      setReviewQueue((prev) => [
        ...(started ? [] : prev.filter((q) => q.question_id !== item.question_id)),
        item,
      ].slice(-4));
      setReviewCurrent(item.question_number);
      setReviewTotal((total) => (next.total_questions as number) || total);
      setReviewActive(true);
    }
  }, [lastFunctionResult]);

  // Reset queue when session ends
  useEffect(() => {
    if (!isActive) {
      setReviewActive(false);
      setReviewQueue([]);
    }
  }, [isActive]);

  const orbState = isActive
    ? isAgentSpeaking
      ? "speaking"
      : isUserSpeaking
        ? "listening"
        : "listening"
    : isConnecting
      ? "thinking"
      : "idle";

  const handleStart = useCallback(async () => {
    await connect();
  }, [connect]);

  const handleEnd = useCallback(() => {
    disconnect();
  }, [disconnect]);

  // Derive active workflow from last function result
  const activeWorkflow = lastFunctionResult
    ? lastFunctionResult.name.includes("review") || lastFunctionResult.name.includes("question") || lastFunctionResult.name.includes("grade") || lastFunctionResult.name.includes("rate")
      ? "review"
      : lastFunctionResult.name.includes("teach") || lastFunctionResult.name.includes("chunk")
        ? "teach"
        : lastFunctionResult.name.includes("capture") || lastFunctionResult.name === "finish_capture"
          ? "capture"
          : null
    : null;

  return (
    <div className="flex flex-col items-center gap-6">
      {/* Header */}
      <div className="text-center">
        <h1 className="text-2xl font-bold">ReCall</h1>
        <p className="text-sm text-muted-foreground mt-1">
          Your voice tutor. Headphones work best.
        </p>
      </div>

      {/* Suggestion chips — shown when idle */}
      {!isActive && !isConnecting && !sessionSummary && (
        <div className="flex flex-wrap justify-center gap-2 max-w-sm">
          {SUGGESTION_CHIPS.map((chip) => (
            <span
              key={chip.label}
              className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted/50 px-3 py-1.5 text-xs text-muted-foreground"
            >
              <span>{chip.icon}</span>
              {chip.label}
            </span>
          ))}
        </div>
      )}

      {!isActive && !isConnecting && !sessionSummary && lastCall && (
        <div className="w-full rounded-lg border border-border p-4 text-sm">
          <div className="flex items-start justify-between gap-3">
            <p className="font-medium">
              Last time <span className="font-normal text-muted-foreground">· {formatRelativeDate(lastCall.started_at)}</span>
            </p>
            <Button size="sm" variant="ghost" onClick={() => handleForget(lastCall.id)}>
              Forget this
            </Button>
          </div>
          <p className="text-muted-foreground">{lastCall.summary}</p>
          {lastCall.next_step && <p className="mt-2">Next: {lastCall.next_step}</p>}
        </div>
      )}

      {/* Active workflow indicator */}
      {isActive && activeWorkflow && (
        <div className="inline-flex items-center gap-2 rounded-full bg-primary/10 px-3 py-1 text-xs font-medium text-primary">
          <span className="h-1.5 w-1.5 rounded-full bg-primary animate-pulse" />
          {activeWorkflow === "review" ? "Reviewing" : activeWorkflow === "teach" ? "Teaching" : "Capturing"}
        </div>
      )}

      {/* Orb */}
      <VoiceOrb state={orbState} className="py-6" />

      {/* Error display */}
      {error && (
        <div className="w-full rounded-lg border border-destructive/50 bg-destructive/10 p-3 text-sm text-destructive text-center">
          {error}
        </div>
      )}

      {/* Session summary */}
      {sessionSummary && (
        <div className="w-full rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">
          <p className="font-medium text-primary mb-1">Session Complete</p>
          <p className="text-muted-foreground">
            Duration: {Math.floor((sessionSummary.duration_seconds as number) || 0)}s
            {(sessionSummary.captures as number) > 0 && (
              <> &middot; Captures: {sessionSummary.captures as number}</>
            )}
            {(sessionSummary.reviews as number) > 0 && (
              <> &middot; Reviews: {sessionSummary.reviews as number}</>
            )}
            {sessionSummary.reviewed_count !== undefined && (
              <> &middot; {sessionSummary.review_correct as number}/{sessionSummary.reviewed_count as number} correct</>
            )}
          </p>
        </div>
      )}

      {/* Last evaluation result */}
      {isActive && lastEval && (
        <div className={cn(
          "w-full rounded-lg border p-3 text-sm transition-all",
          lastEval.score === "correct"
            ? "border-green-500/30 bg-green-500/10"
            : lastEval.score === "partial"
              ? "border-yellow-500/30 bg-yellow-500/10"
              : "border-red-500/30 bg-red-500/10"
        )}>
          <div className="flex items-center gap-2 mb-1">
            <span className={cn(
              "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold",
              lastEval.score === "correct"
                ? "bg-green-500/20 text-green-600 dark:text-green-400"
                : lastEval.score === "partial"
                  ? "bg-yellow-500/20 text-yellow-600 dark:text-yellow-400"
                  : "bg-red-500/20 text-red-600 dark:text-red-400"
            )}>
              {lastEval.score === "correct" ? "✓ Correct" : lastEval.score === "partial" ? "◐ Partial" : "✗ Wrong"}
            </span>
          </div>
          {lastEval.feedback && (
            <p className="text-muted-foreground text-xs mt-1">{lastEval.feedback}</p>
          )}
        </div>
      )}

      {/* Transcript */}
      {(isActive || transcript.length > 0) && (
        <VoiceTranscript entries={transcript} partial={partial} className="w-full" />
      )}
      {isActive && notice && (
        <p role="status" className="text-sm text-yellow-600 dark:text-yellow-400">{notice}</p>
      )}

      {/* Progress */}
      {isActive && (
        <VoiceProgress
          duration={sessionDuration}
          lastFunctionResult={lastFunctionResult}
          className="w-full"
        />
      )}

      {/* Voice review queue */}
      {isActive && reviewActive && reviewQueue.length > 0 && (
        <VoiceReviewQueue
          items={reviewQueue}
          currentNumber={reviewCurrent}
          totalQuestions={reviewTotal}
          className="w-full md:fixed md:right-4 md:top-1/2 md:-translate-y-1/2 md:w-64 md:max-w-xs md:z-10"
        />
      )}

      {/* Connect / Disconnect button */}
      <div className="flex gap-3">
        {!isActive && !isConnecting ? (
          <Button size="lg" onClick={handleStart}>
            Start Conversation
          </Button>
        ) : (
          <Button
            size="lg"
            variant="destructive"
            onClick={handleEnd}
            disabled={isConnecting}
          >
            {isConnecting ? "Connecting..." : "End Session"}
          </Button>
        )}
      </div>
    </div>
  );
}
