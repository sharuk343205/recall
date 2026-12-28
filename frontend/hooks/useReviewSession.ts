"use client";

import { useReducer, useCallback, useEffect, useRef } from "react";
import { getDailySession, getDueQuestions, evaluateAnswer, rateQuestion, startFocusSession } from "@/lib/api";
import type { ReviewQuestion, EvaluateResponse, RateResponse } from "@/types/api";

export type ReviewPhase = "loading" | "question" | "evaluating" | "nudge" | "feedback" | "rating" | "scheduled" | "complete";

export interface ReviewSessionState {
  questions: ReviewQuestion[];
  currentIndex: number;
  phase: ReviewPhase;
  currentAnswer: string;
  attempt: number;
  hintUsed: boolean;
  nudge: string | null;
  evaluation: EvaluateResponse | null;
  lastSchedule: RateResponse | null;
  sessionStats: {
    total: number;
    answered: number;
    ratings: Record<1 | 2 | 3 | 4, number>;
    startTime: number;
  };
  error: string | null;
}

type ReviewAction =
  | { type: "LOAD_QUESTIONS"; questions: ReviewQuestion[] }
  | { type: "LOAD_EMPTY" }
  | { type: "SET_ANSWER"; answer: string }
  | { type: "START_EVALUATE" }
  | { type: "EVALUATE_SUCCESS"; evaluation: EvaluateResponse }
  | { type: "EVALUATE_ERROR"; error: string }
  | { type: "START_RATE" }
  | { type: "RATE_SUCCESS"; rating: 1 | 2 | 3 | 4; schedule: RateResponse }
  | { type: "ADVANCE_QUESTION" }
  | { type: "USE_HINT" }
  | { type: "TRY_AGAIN" }
  | { type: "SHOW_ANSWER" }
  | { type: "RATE_ERROR"; error: string }
  | { type: "END_SESSION" }
  | { type: "SET_ERROR"; error: string };

/** Everything that belongs to one question and is cleared when moving to the next. */
const freshQuestion = {
  currentAnswer: "",
  attempt: 1,
  hintUsed: false,
  nudge: null,
  evaluation: null,
  lastSchedule: null,
};

const initialState: ReviewSessionState = {
  questions: [],
  currentIndex: 0,
  phase: "loading",
  ...freshQuestion,
  sessionStats: {
    total: 0,
    answered: 0,
    ratings: { 1: 0, 2: 0, 3: 0, 4: 0 },
    startTime: Date.now(),
  },
  error: null,
};

function reducer(state: ReviewSessionState, action: ReviewAction): ReviewSessionState {
  switch (action.type) {
    case "LOAD_QUESTIONS":
      return {
        ...state,
        questions: action.questions,
        phase: action.questions.length > 0 ? "question" : "complete",
        currentIndex: 0,
        sessionStats: {
          ...state.sessionStats,
          total: action.questions.length,
          startTime: Date.now(),
        },
        error: null,
      };
    case "LOAD_EMPTY":
      return { ...state, phase: "complete", questions: [], error: null };
    case "SET_ANSWER":
      return { ...state, currentAnswer: action.answer };
    case "START_EVALUATE":
      return { ...state, phase: "evaluating", error: null };
    case "EVALUATE_SUCCESS":
      // A first miss comes with a clue: offer a second try before showing the answer.
      return {
        ...state,
        phase: action.evaluation.nudge ? "nudge" : "feedback",
        nudge: action.evaluation.nudge,
        evaluation: action.evaluation,
        error: null,
      };
    case "EVALUATE_ERROR":
      return { ...state, phase: "feedback", error: action.error, evaluation: null };
    case "START_RATE":
      return { ...state, phase: "rating", error: null };
    case "RATE_SUCCESS": {
      const newRatings = { ...state.sessionStats.ratings };
      newRatings[action.rating] += 1;
      const newAnswered = state.sessionStats.answered + 1;
      return {
        ...state,
        phase: "scheduled",
        lastSchedule: action.schedule,
        sessionStats: {
          ...state.sessionStats,
          answered: newAnswered,
          ratings: newRatings,
        },
        error: null,
      };
    }
    case "ADVANCE_QUESTION": {
      const nextIndex = state.currentIndex + 1;
      const isComplete = nextIndex >= state.questions.length;
      return {
        ...state,
        ...freshQuestion,
        currentIndex: isComplete ? state.currentIndex : nextIndex,
        phase: isComplete ? "complete" : "question",
        error: null,
      };
    }
    case "USE_HINT":
      return { ...state, hintUsed: true };
    case "TRY_AGAIN":
      return { ...state, phase: "question", attempt: state.attempt + 1, evaluation: null };
    case "SHOW_ANSWER":
      return { ...state, phase: "feedback" };
    case "RATE_ERROR":
      return { ...state, phase: "feedback", error: action.error };
    case "END_SESSION":
      return { ...state, phase: "complete" };
    case "SET_ERROR":
      return { ...state, error: action.error };
    default:
      return state;
  }
}

export function useReviewSession({ focusCategories, daily }: { focusCategories?: string[]; daily?: boolean }) {
  const [state, dispatch] = useReducer(reducer, initialState);
  const isSubmitting = useRef(false);
  const advanceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Auto-advance after 1.5s, except on a question that keeps failing: that message
  // asks for a decision, so it waits.
  const isLeech = state.lastSchedule?.is_leech ?? false;
  useEffect(() => {
    if (state.phase === "scheduled" && !isLeech) {
      advanceTimerRef.current = setTimeout(() => {
        dispatch({ type: "ADVANCE_QUESTION" });
      }, 1500);
      return () => {
        if (advanceTimerRef.current) clearTimeout(advanceTimerRef.current);
      };
    }
  }, [state.phase, isLeech]);

  const loadQuestions = useCallback(async () => {
    try {
      const data = focusCategories && focusCategories.length > 0
        ? await startFocusSession(focusCategories, 20)
        : daily
          ? await getDailySession()
          : await getDueQuestions(20);
      if (data.questions.length === 0) {
        dispatch({ type: "LOAD_EMPTY" });
      } else {
        dispatch({ type: "LOAD_QUESTIONS", questions: data.questions });
      }
    } catch (err) {
      dispatch({ type: "SET_ERROR", error: err instanceof Error ? err.message : "Failed to load questions" });
    }
  }, [focusCategories, daily]);

  useEffect(() => {
    loadQuestions();
  }, [loadQuestions]);

  const setAnswer = useCallback((answer: string) => {
    dispatch({ type: "SET_ANSWER", answer });
  }, []);

  const checkAnswer = useCallback(async () => {
    const question = state.questions[state.currentIndex];
    if (!question || !state.currentAnswer.trim() || isSubmitting.current) return;

    isSubmitting.current = true;
    dispatch({ type: "START_EVALUATE" });
    try {
      const evaluation = await evaluateAnswer({
        question_id: question.question_id,
        user_answer: state.currentAnswer,
        attempt: state.attempt,
        hint_used: state.hintUsed,
      });
      dispatch({ type: "EVALUATE_SUCCESS", evaluation });
    } catch (err) {
      dispatch({
        type: "EVALUATE_ERROR",
        error: err instanceof Error ? err.message : "Evaluation failed",
      });
    } finally {
      isSubmitting.current = false;
    }
  }, [state.questions, state.currentIndex, state.currentAnswer, state.attempt, state.hintUsed]);

  const submitRating = useCallback(
    async (rating: 1 | 2 | 3 | 4) => {
      const question = state.questions[state.currentIndex];
      if (!question || isSubmitting.current) return;

      isSubmitting.current = true;
      dispatch({ type: "START_RATE" });
      try {
        const schedule = await rateQuestion({
          question_id: question.question_id,
          rating,
          user_answer: state.currentAnswer,
          ai_feedback: state.evaluation?.feedback,
          // Without AI grading there is no suggestion to compare the rating with.
          suggested_rating: state.evaluation?.graded_by_ai ? state.evaluation.suggested_rating : undefined,
          attempts: state.attempt,
          hint_used: state.hintUsed,
        });
        dispatch({ type: "RATE_SUCCESS", rating, schedule });
        window.dispatchEvent(new CustomEvent("review-completed"));
      } catch (err) {
        dispatch({
          type: "RATE_ERROR",
          error: err instanceof Error ? err.message : "Rating failed",
        });
      } finally {
        isSubmitting.current = false;
      }
    },
    [state.questions, state.currentIndex, state.currentAnswer, state.evaluation, state.attempt, state.hintUsed]
  );

  // Moves on without rating: a skipped question says nothing about memory, so it stays due.
  const nextQuestion = useCallback(() => dispatch({ type: "ADVANCE_QUESTION" }), []);
  const markHintUsed = useCallback(() => dispatch({ type: "USE_HINT" }), []);
  const tryAgain = useCallback(() => dispatch({ type: "TRY_AGAIN" }), []);
  const showAnswer = useCallback(() => dispatch({ type: "SHOW_ANSWER" }), []);

  const endSession = useCallback(() => {
    dispatch({ type: "END_SESSION" });
  }, []);

  const currentQuestion = state.questions[state.currentIndex] ?? null;

  return {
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
    retryLoad: loadQuestions,
  };
}
