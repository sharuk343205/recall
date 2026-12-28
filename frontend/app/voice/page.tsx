"use client";

import { useCallback, useState, useEffect, useRef } from "react";
import { useVoiceAgent } from "@/hooks/useVoiceAgent";
import { VoiceOrb } from "@/components/voice/VoiceOrb";
import { VoiceTranscript } from "@/components/voice/VoiceTranscript";
import { VoiceProgress } from "@/components/voice/VoiceProgress";
import { VoiceReviewQueue, type VoiceReviewItem } from "@/components/voice/VoiceReviewQueue";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const SUGGESTION_CHIPS = [
  { label: "Quiz me", icon: "🧠" },
  { label: "Capture something", icon: "💡" },
  { label: "Teach me a topic", icon: "📚" },
  { label: "How am I doing?", icon: "📊" },
];

export default function VoicePage() {
  const {
    status,
    isAgentSpeaking,
    isUserSpeaking,
    transcript,
    error,
    sessionDuration,
    lastFunctionResult,
    sessionSummary,
    connect,
    disconnect,
  } = useVoiceAgent();

  const isActive = status === "active" || status === "ready";
  const isConnecting = status === "connecting";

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

  // A missed question is rated on the first try; the second try is practice only.
  const retryingRef = useRef(false);

  useEffect(() => {
    if (!lastFunctionResult) return;
    const { name, result: r } = lastFunctionResult;
    if (r.error) return;

    if (name === "evaluate_answer") {
      setLastEval({
        score: (r.score as string) || "",
        feedback: (r.feedback as string) || "",
        correct_answer: (r.correct_answer as string) || "",
      });
      if (!retryingRef.current) window.dispatchEvent(new CustomEvent("review-completed"));
      retryingRef.current = Boolean(r.retry_question);
    } else {
      retryingRef.current = false;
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
    ? lastFunctionResult.name.includes("review") || lastFunctionResult.name.includes("question") || lastFunctionResult.name.includes("evaluate") || lastFunctionResult.name.includes("rate")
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
          Your personal study companion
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
            {(sessionSummary.teaches as number) > 0 && (
              <> &middot; Teaches: {sessionSummary.teaches as number}</>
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
        <VoiceTranscript entries={transcript} className="w-full" />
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
