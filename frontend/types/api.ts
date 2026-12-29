// TypeScript interfaces matching backend API models

export interface DashboardStats {
  due_today: number;
  streak_days: number;
  total_captures: number;
  total_questions: number;
  retention_rate: number | null;
  reviews_today: number;
  failed_captures: number;
  open_suggestions: number;
  reflection_completed_today: boolean;
  reflection_streak: number;
  active_teach_session: { session_id: string; topic: string } | null;
}

export type CaptureStatus =
  | "complete"
  | "no_facts"
  | "extraction_failed"
  | "questions_failed"
  | "pending";

export interface CaptureListItem {
  id: string;
  raw_text: string;
  source_type: string;
  facts_count: number;
  status: CaptureStatus;
  tags: string[];
  created_at: string;
}

export interface Fact {
  id: string;
  content: string;
  content_type: string;
  created_at: string;
  also_seen: number;
  from_other_capture: boolean;
  replaced_by: string | null;
}

export interface Question {
  id: string;
  question_text: string;
  answer_text: string;
  question_type: string;
  technique_used?: string;
  mnemonic_hint?: string;
  state: number;
  due: string;
}

export interface CaptureDetail {
  id: string;
  raw_text: string;
  source_type: string;
  why_it_matters?: string;
  source_url: string | null;
  status: CaptureStatus;
  next_retry_at: string | null;
  tags: string[];
  created_at: string;
  facts: Fact[];
  questions: Question[];
}

export interface CaptureRequest {
  raw_text: string;
  source_type: "text" | "voice" | "url";
  why_it_matters?: string;
  tags?: string[];
}

export interface TagItem {
  id: string;
  name: string;
  count: number;
}

export interface CaptureResponse {
  capture_id: string;
  facts_count: number;
  questions_count: number;
  duplicates_count: number;
  replaced_count: number;
  conflicts_count: number;
  status: "complete" | "no_facts" | "extraction_failed" | "questions_failed";
  processing_time_ms: number;
  message?: string;
}

export interface ReviewQuestion {
  question_id: string;
  question_text: string;
  question_type: string;
  mnemonic_hint?: string;
  technique_used?: string;
  category?: string | null;
}

export interface DueQuestionsResponse {
  questions: ReviewQuestion[];
  total_due: number;
}

export interface EvaluateRequest {
  question_id: string;
  user_answer: string;
  attempt?: number;
  hint_used?: boolean;
}

export interface EvaluateResponse {
  correct_answer: string;
  score: "correct" | "partial" | "wrong";
  feedback: string;
  suggested_rating: number;
  nudge: string | null; // a clue for a second try; only after a first miss
  graded_by_ai: boolean;
}

export interface RateRequest {
  question_id: string;
  rating: number;
  user_answer?: string;
  ai_feedback?: string;
  suggested_rating?: number;
  attempts?: number;
  hint_used?: boolean;
}

export interface RateResponse {
  next_due: string;
  interval_days: number;
  state: number;
  state_label: string;
  is_leech: boolean;
  fail_count: number;
}

// Knowledge Search
export interface SearchRequest {
  query: string;
  limit?: number;
  min_similarity?: number;
}

export interface SearchSource {
  index: number;
  capture_id: string;
  content: string;
  content_type: string;
  similarity: number;
  captured_at: string;
}

export interface SearchResponse {
  answer: string;
  has_answer: boolean;
  result_count: number;
  sources: SearchSource[];
}

// Phase 3: Teach Me Mode
export interface TeachStartRequest {
  topic: string;
}

export interface TeachStartResponse {
  session_id: string;
  topic: string;
  total_chunks: number;
  current_chunk: number;
  chunk_title: string;
  chunk_content: string;
  chunk_analogy: string | null;
  recall_question: string;
}

export interface TeachRespondRequest {
  session_id: string;
  answer: string;
}

export interface TeachRespondResponse {
  feedback: string;
  score: "correct" | "partial" | "wrong";
  is_complete: boolean;
  current_chunk?: number;
  chunk_title?: string;
  chunk_content?: string;
  chunk_analogy?: string | null;
  recall_question?: string;
  summary?: string;
  capture_id?: string;
}

export interface TeachSessionResponse {
  session_id: string;
  topic: string;
  total_chunks: number;
  current_chunk: number;
  chunk_title: string;
  chunk_content: string;
  chunk_analogy: string | null;
  recall_question: string;
  is_complete: boolean;
}

// Phase 3: Evening Reflection
export interface ReflectionRequest {
  content: string;
}

export interface ReflectionResponse {
  reflection_id: string;
  capture_id: string | null;
  facts_count: number;
  questions_count: number;
  streak_days: number;
  message: string | null;
}

export interface ReflectionStatusResponse {
  completed_today: boolean;
  streak_days: number;
  last_reflection_at: string | null;
}

export interface ReflectionListItem {
  id: string;
  content: string;
  capture_id: string | null;
  created_at: string;
}

// Phase 3: URL Ingestion
export interface URLCaptureRequest {
  url: string;
  why_it_matters?: string;
  tags?: string[];
}

// Question Bank
export interface QuestionListItem {
  id: string;
  question_text: string;
  answer_text: string;
  question_type: string;
  technique_used?: string;
  mnemonic_hint?: string;
  state: number;
  due: string;
  stability?: number;
  difficulty?: number;
  last_review?: string;
  created_at: string;
  capture_id?: string;
  review_count: number;
  last_rating?: number;
  source_text?: string;
}

export interface QuestionDetail extends QuestionListItem {
  accuracy_rate?: number;
  extracted_point_content?: string;
  capture_raw_text?: string;
  review_logs: ReviewLogEntry[];
}

export interface ReviewLogEntry {
  rating: number;
  suggested_rating: number | null;
  user_answer?: string;
  ai_feedback?: string;
  reviewed_at: string;
}

export interface QuestionListResponse {
  questions: QuestionListItem[];
  total: number;
}

export interface QuestionStatsSummary {
  total_questions: number;
  by_type: { question_type: string; count: number }[];
  by_state: { state: number; count: number }[];
  avg_difficulty?: number;
  avg_stability?: number;
  most_failed: { id: string; question_text: string; accuracy_rate: number }[];
}

// Topic coverage types
export interface TopicCoverage {
  category: string;
  total_questions: number;
  reviewed_count: number;
  mastered_count: number;
  weak_count: number;
  last_reviewed: string | null;
}

export interface TopicCoverageResponse {
  categories: TopicCoverage[];
  uncategorized_count: number;
}

// Weak categories
export interface WeakCategory {
  category: string;
  total_questions: number;
  avg_retention: number;
  fail_rate: number;
  suggested_action: string;
}

export interface WeakCategoriesResponse {
  weak_categories: WeakCategory[];
}

// Streak info
export interface StreakMilestone {
  milestone: number;
  achieved_at: string;
}

export interface StreakInfoResponse {
  current_streak: number;
  longest_streak: number;
  next_milestone: number | null;
  days_to_milestone: number | null;
  streak_at_risk: boolean;
  milestones_achieved: StreakMilestone[];
}

// Focus session
export interface FocusSessionRequest {
  categories: string[];
  limit: number;
}

// Memory Gym
export type GymExercise =
  | "dual_n_back"
  | "span"
  | "math_ladder"
  | "pattern"
  | "name_face";

export interface GymSessionRequest {
  exercise: GymExercise;
  score: number;
  max_score?: number | null;
  level?: number | null;
  duration_seconds?: number | null;
  detail?: Record<string, unknown> | null;
}

export interface GymSessionResponse {
  session_id: string;
  created_at: string;
  is_best: boolean;
}

export interface GymExerciseStat {
  exercise: GymExercise;
  best_score: number;
  best_level: number | null;
  sessions: number;
  last_played_at: string | null;
}

export interface GymStatsResponse {
  total_sessions: number;
  exercises: GymExerciseStat[];
}

// Learning settings and quality checks
export interface LearningSettings {
  desired_retention: number;
  personalised: boolean;
  tuned_at: string | null;
  tuned_on_reviews: number | null;
  reviews: number;
  reviews_needed: number;
}

export interface GradingAgreement {
  answers: number;
  answers_needed: number;
  exact_match: number | null;
  pass_fail_match: number | null;
  too_strict: number;
  too_generous: number;
  kappa: number | null;
  disagreements: {
    id: string;
    question_text: string;
    answer_text: string;
    user_answer: string | null;
    suggested_rating: number;
    rating: number;
  }[];
}

export interface AiUsage {
  days: number;
  by_purpose: {
    purpose: string;
    model: string;
    calls: number;
    failures: number;
    input_tokens: number;
    output_tokens: number;
    avg_ms: number | null;
  }[];
}

// Memory upkeep
export interface MemorySuggestion {
  id: string;
  kind: "duplicate" | "conflict";
  reason: string;
  keep_id: string;
  keep_content: string;
  keep_created_at: string;
  other_id: string;
  other_content: string;
  other_created_at: string;
}

export interface RetiredFact {
  id: string;
  content: string;
  superseded_at: string;
  superseded_reason: string | null;
  replaced_by: string | null;
}

/** A wrong belief the learner showed, and how it really is. */
export interface Mixup {
  id: string;
  said: string;
  correction: string;
  question_id: string | null;
  times_seen: number;
  last_seen_at: string;
  resolved_at: string | null;
}

export interface LastCall {
  id: string;
  started_at: string;
  summary: string;
  next_step: string | null;
}
