"use client";

import { useRef, useEffect, useState, useCallback, useMemo } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useReviewSession } from "@/hooks/useReviewSession";
import { useVoiceReview } from "@/hooks/useVoiceReview";
import { SessionHeader } from "./SessionHeader";
import { ReviewProgressBar } from "./ProgressBar";
import { QuestionCard } from "./QuestionCard";
import { FeedbackCard } from "./FeedbackCard";
import { NudgeCard } from "./NudgeCard";
import { RatingButtons } from "./RatingButtons";
import { SessionSummary } from "./SessionSummary";
import { EmptyReviewState } from "./EmptyReviewState";
import { VoiceControls } from "./VoiceControls";
import { UpcomingQuestions } from "./UpcomingQuestions";
import { LoadingSpinner } from "@/components/shared/LoadingSpinner";
import { ErrorState } from "@/components/shared/ErrorState";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export function ReviewSession() {
  const searchParams = useSearchParams();
  const categoriesParam = searchParams.get("categories");
  const focusCategories = useMemo(
    () => categoriesParam ? categoriesParam.split(",").filter(Boolean) : undefined,
    [categoriesParam]
  );
  const daily = searchParams.get("daily") === "1";

  const {
    state,
    currentQuestion,
    setAnswer,
    checkAnswer,
    submitRating,
    nextQuestion,
    markHintUsed,
    tryAgain,
    showAnswer,
    endSession,
    retryLoad,
  } = useReviewSession({ focusCategories, daily });

  const voice = useVoiceReview();

  const answerRef = useRef<HTMLTextAreaElement>(null);
  const feedbackRef = useRef<HTMLDivElement>(null);
  const summaryRef = useRef<HTMLHeadingElement>(null);
  const [showConfirm, setShowConfirm] = useState(false);
  const prevPhaseRef = useRef(state.phase);
  const prevIndexRef = useRef(state.currentIndex);

  // Voice: speak question when entering question phase
  useEffect(() => {
    const phaseChanged = prevPhaseRef.current !== state.phase;
    const indexChanged = prevIndexRef.current !== state.currentIndex;
    prevPhaseRef.current = state.phase;
    prevIndexRef.current = state.currentIndex;

    if (state.phase === "question" && (phaseChanged || indexChanged) && currentQuestion) {
      if (voice.voiceEnabled) {
        voice.speak(currentQuestion.question_text);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.phase, state.currentIndex, currentQuestion?.question_id]);

  // Voice: speak feedback when entering feedback phase
  useEffect(() => {
    if (state.phase === "nudge" && state.nudge && voice.voiceEnabled) {
      voice.speak(state.nudge);
    }
    if (state.phase === "feedback" && state.evaluation && voice.voiceEnabled) {
      const feedbackText = state.evaluation.score === "correct"
        ? state.evaluation.feedback
        : `${state.evaluation.feedback}. The correct answer is: ${state.evaluation.correct_answer}`;
      voice.speak(feedbackText);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.phase, state.evaluation?.feedback]);

  // Voice: auto-listen for answer after question TTS finishes
  // F11: Don't start mic while TTS is playing
  // F10: If already recording, stop instead of starting new
  const handleVoiceAnswer = useCallback(async () => {
    if (!voice.voiceEnabled || state.phase !== "question") return;

    // If already recording, toggle off
    if (voice.isRecording) {
      voice.stopRecording();
      return;
    }

    // Wait for TTS to finish before opening mic
    if (voice.isSpeaking) {
      voice.stopSpeaking();
    }

    const answer = await voice.listenForAnswer();
    if (answer) {
      setAnswer(answer);
    }
  }, [voice, state.phase, setAnswer]);

  // Focus management: move focus on phase transitions
  useEffect(() => {
    if (state.phase === "question") {
      setTimeout(() => answerRef.current?.focus(), 100);
    } else if (state.phase === "feedback" || state.phase === "nudge") {
      setTimeout(() => feedbackRef.current?.focus(), 100);
    } else if (state.phase === "complete" && state.sessionStats.answered > 0) {
      setTimeout(() => summaryRef.current?.focus(), 100);
    }
  }, [state.phase, state.currentIndex, state.sessionStats.answered]);

  const handleEndSession = () => {
    if (state.sessionStats.answered > 0 && state.sessionStats.answered < state.questions.length) {
      setShowConfirm(true);
    } else {
      endSession();
    }
  };

  if (state.error && state.questions.length === 0) {
    return <ErrorState message={state.error} onRetry={retryLoad} />;
  }

  if (state.phase === "loading") {
    return <LoadingSpinner message="Loading review questions..." />;
  }

  if (state.phase === "complete" && state.sessionStats.answered === 0 && state.questions.length === 0) {
    return <EmptyReviewState />;
  }

  if (state.phase === "complete") {
    return <SessionSummary daily={daily} stats={state.sessionStats} headingRef={summaryRef} />;
  }

  if (!currentQuestion) {
    return <EmptyReviewState />;
  }

  return (
    <div className="space-y-6">
      {daily && <Badge variant="secondary">Daily session</Badge>}
      {focusCategories && focusCategories.length > 0 && (
        <div className="flex items-center gap-2">
          <Badge variant="secondary" className="gap-1">
            Focus: {focusCategories.map(c => c.replace(/_/g, " ")).join(", ")}
          </Badge>
        </div>
      )}
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <SessionHeader
          currentIndex={state.currentIndex}
          total={state.questions.length}
          onEndSession={handleEndSession}
        />
        <VoiceControls
          voiceEnabled={voice.voiceEnabled}
          isSpeaking={voice.isSpeaking}
          isRecording={voice.isRecording}
          onToggleVoice={voice.toggle}
          onStopSpeaking={voice.stopSpeaking}
        />
      </div>

      <ReviewProgressBar
        current={state.sessionStats.answered}
        total={state.questions.length}
      />

      <div className="flex gap-6">
        {/* Main content area */}
        <div className="flex-1 min-w-0 space-y-6">
          {(state.phase === "question" || state.phase === "evaluating") && (
            <div className="animate-slide-in-left" key={`q-${state.currentIndex}`}>
              <QuestionCard
                question={currentQuestion}
                answer={state.currentAnswer}
                onAnswerChange={setAnswer}
                onCheckAnswer={checkAnswer}
                isEvaluating={state.phase === "evaluating"}
                answerRef={answerRef}
                onVoiceAnswer={voice.voiceEnabled && voice.isSpeechSupported ? handleVoiceAnswer : undefined}
                isRecording={voice.isRecording}
                nudge={state.nudge}
                onHintUsed={markHintUsed}
              />
              <div className="flex justify-end mt-2">
                <button
                  onClick={nextQuestion}
                  disabled={state.phase === "evaluating"}
                  title="Leaves this question due"
                  className="text-xs text-muted-foreground hover:text-foreground transition-colors px-3 py-1.5 rounded-md hover:bg-muted"
                >
                  Skip →
                </button>
              </div>
            </div>
          )}

          {state.phase === "nudge" && state.evaluation && (
            <div className="animate-crossfade-in outline-none" ref={feedbackRef} tabIndex={-1}>
              <NudgeCard
                question={currentQuestion.question_text}
                answer={state.currentAnswer}
                nudge={state.nudge ?? ""}
                isPartial={state.evaluation.score === "partial"}
                onTryAgain={tryAgain}
                onShowAnswer={showAnswer}
              />
            </div>
          )}

          {(state.phase === "feedback" || state.phase === "rating") && state.evaluation && (
            <div className="space-y-6 animate-crossfade-in" ref={feedbackRef} tabIndex={-1}>
              {state.error && (
                <p className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive" role="alert">
                  Your rating was not saved: {state.error} Please rate again.
                </p>
              )}
              <FeedbackCard evaluation={state.evaluation} />

              <RatingButtons
                suggestedRating={state.evaluation.graded_by_ai ? state.evaluation.suggested_rating : undefined}
                onRate={submitRating}
                disabled={state.phase === "rating"}
              />
              <div className="flex justify-end">
                <button
                  onClick={nextQuestion}
                  disabled={state.phase === "rating"}
                  className="text-xs text-muted-foreground hover:text-foreground transition-colors px-3 py-1.5 rounded-md hover:bg-muted"
                >
                  Skip without rating →
                </button>
              </div>
            </div>
          )}

          {state.phase === "feedback" && !state.evaluation && state.error && (
            <div className="space-y-6 animate-crossfade-in" ref={feedbackRef} tabIndex={-1}>
              <div className="rounded-lg border border-yellow-200 dark:border-yellow-800 p-4 text-sm text-yellow-800 dark:text-yellow-200">
                {state.error} You can still rate this one yourself, or skip it.
              </div>
              <RatingButtons
                onRate={submitRating}
                disabled={false}
              />
            </div>
          )}

          {state.phase === "scheduled" && state.lastSchedule && (
        <div className="flex flex-col items-center gap-3 py-8 animate-crossfade-in">
          {state.lastSchedule.is_leech && (
            <div className="w-full rounded-lg border border-red-200 dark:border-red-800 bg-red-50/50 dark:bg-red-950/20 p-3 text-center mb-2">
              <p className="text-sm font-semibold text-red-700 dark:text-red-400">This question isn&apos;t working</p>
              <p className="text-xs text-red-600 dark:text-red-500 mt-1">
                You&apos;ve missed it {state.lastSchedule.fail_count} times. Rewording it or splitting it into simpler
                questions usually helps more than repeating it.
              </p>
              <div className="mt-3 flex justify-center gap-2">
                <Button asChild variant="outline" size="sm">
                  <Link href={`/questions?id=${currentQuestion.question_id}`}>Edit question</Link>
                </Button>
                <Button size="sm" onClick={nextQuestion}>Continue</Button>
              </div>
            </div>
          )}
          <div className="rounded-full bg-primary/10 p-3">
            <svg className="h-6 w-6 text-primary" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 6v6h4.5m4.5 0a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z" />
            </svg>
          </div>
          <p className="text-sm font-medium text-foreground">
            {state.lastSchedule.interval_days < 1
              ? `Next review in ${Math.max(1, Math.round(state.lastSchedule.interval_days * 24 * 60))} min`
              : state.lastSchedule.interval_days < 2
                ? "Next review tomorrow"
                : `Next review in ${Math.round(state.lastSchedule.interval_days)} days`}
          </p>
          <p className="text-xs text-muted-foreground">
            {state.lastSchedule.state_label}
          </p>
        </div>
      )}
        </div>

        {/* Sidebar: upcoming questions — hidden on mobile, sticky on desktop */}
        {(state.phase === "question" || state.phase === "evaluating" || state.phase === "nudge" || state.phase === "feedback" || state.phase === "rating") && (
          <div className="hidden lg:block w-56 shrink-0">
            <div className="sticky top-24">
              <UpcomingQuestions questions={state.questions} currentIndex={state.currentIndex} />
            </div>
          </div>
        )}
      </div>

      {/* End Session confirmation dialog */}
      {showConfirm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 animate-crossfade-in">
          <div className="bg-card border rounded-lg p-6 max-w-sm mx-4 space-y-4 shadow-md">
            <h3 className="text-lg font-semibold">End session?</h3>
            <p className="text-sm text-muted-foreground">
              You&apos;ve reviewed {state.sessionStats.answered} of {state.questions.length} questions.
              Remaining questions will stay in your review queue.
            </p>
            <div className="flex gap-3 justify-end">
              <button
                onClick={() => setShowConfirm(false)}
                className="px-4 py-2 text-sm rounded-md border hover:bg-muted transition-colors"
              >
                Cancel
              </button>
              <button
                onClick={() => { setShowConfirm(false); endSession(); }}
                className="px-4 py-2 text-sm rounded-md bg-destructive text-destructive-foreground hover:opacity-90 transition-colors"
              >
                End Session
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
