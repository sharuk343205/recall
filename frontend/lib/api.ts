import { request } from "@/lib/http";
import type {
  DashboardStats,
  CaptureListItem,
  CaptureDetail,
  CaptureRequest,
  CaptureResponse,
  DueQuestionsResponse,
  EvaluateRequest,
  EvaluateResponse,
  RateRequest,
  RateResponse,
  SearchRequest,
  SearchResponse,
  TeachStartResponse,
  TeachRespondResponse,
  TeachSessionResponse,
  ReflectionResponse,
  ReflectionStatusResponse,
  ReflectionListItem,
  URLCaptureRequest,
  TagItem,
  QuestionListResponse,
  QuestionDetail,
  QuestionStatsSummary,
  TopicCoverageResponse,
  WeakCategoriesResponse,
  StreakInfoResponse,
  GymSessionRequest,
  GymSessionResponse,
  GymStatsResponse,
  LearningSettings,
  GradingAgreement,
  AiUsage,
  LastCall,
  MemorySuggestion,
  Mixup,
  RetiredFact,
} from "@/types/api";
import type {
  PushSubscriptionData,
  NotificationSettings,
  NotificationSettingsResponse,
} from "@/types/notification";
import type {
  LociCreateRequest,
  LociCreateResponse,
  LociRecallRequest,
  LociRecallResponse,
  LociListItem,
} from "@/types/loci";
import type {
  GraphDataResponse,
  NodeDetailResponse,
} from "@/types/graph";
import type {
  AnalyticsResponse,
  RetentionCurveResponse,
  WeakAreasResponse,
  ActivityResponse,
} from "@/types/analytics";

export async function fetchDashboardStats(): Promise<DashboardStats> {
  return request<DashboardStats>("/api/stats/dashboard");
}

export async function createCapture(data: CaptureRequest): Promise<CaptureResponse> {
  return request<CaptureResponse>("/api/captures/", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function listCaptures(
  limit: number = 20,
  offset: number = 0,
): Promise<CaptureListItem[]> {
  return request<CaptureListItem[]>(
    `/api/captures/?limit=${limit}&offset=${offset}`,
  );
}

export async function getCaptureDetail(id: string): Promise<CaptureDetail> {
  return request<CaptureDetail>(`/api/captures/${encodeURIComponent(id)}`);
}

export async function deleteCapture(id: string): Promise<void> {
  await request<{ ok: boolean }>(`/api/captures/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

/** Process a capture again after a failure. Nothing is stored twice. */
export async function retryCapture(id: string): Promise<CaptureResponse> {
  return request<CaptureResponse>(`/api/captures/${encodeURIComponent(id)}/retry`, { method: "POST" });
}

export async function captureFile(file: File, whyItMatters?: string): Promise<CaptureResponse> {
  const form = new FormData();
  form.append("file", file);
  if (whyItMatters) form.append("why_it_matters", whyItMatters);
  return request<CaptureResponse>("/api/captures/file", { method: "POST", body: form });
}

export async function getAllTags(): Promise<TagItem[]> {
  return request<TagItem[]>("/api/captures/tags");
}

export async function updateCaptureTags(captureId: string, tags: string[]): Promise<{ tags: string[] }> {
  return request<{ tags: string[] }>(`/api/captures/${encodeURIComponent(captureId)}/tags`, {
    method: "PUT",
    body: JSON.stringify({ tags }),
  });
}

export async function getDueQuestions(
  limit: number = 20,
): Promise<DueQuestionsResponse> {
  return request<DueQuestionsResponse>(`/api/reviews/due?limit=${limit}`);
}

/** A short, mixed set of due questions — about five minutes. */
export async function getDailySession(limit: number = 10): Promise<DueQuestionsResponse> {
  return request<DueQuestionsResponse>(`/api/reviews/daily?limit=${limit}`);
}

export async function evaluateAnswer(
  data: EvaluateRequest,
): Promise<EvaluateResponse> {
  return request<EvaluateResponse>("/api/reviews/evaluate", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function rateQuestion(data: RateRequest): Promise<RateResponse> {
  return request<RateResponse>("/api/reviews/rate", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function searchKnowledge(data: SearchRequest): Promise<SearchResponse> {
  return request<SearchResponse>("/api/knowledge/search", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

// Phase 3: Teach Me Mode
export async function startTeachSession(topic: string): Promise<TeachStartResponse> {
  return request<TeachStartResponse>("/api/teach/start", {
    method: "POST",
    body: JSON.stringify({ topic }),
  });
}

export async function respondToTeach(sessionId: string, answer: string): Promise<TeachRespondResponse> {
  return request<TeachRespondResponse>("/api/teach/respond", {
    method: "POST",
    body: JSON.stringify({ session_id: sessionId, answer }),
  });
}

export async function getTeachSession(sessionId: string): Promise<TeachSessionResponse> {
  return request<TeachSessionResponse>(`/api/teach/${encodeURIComponent(sessionId)}`);
}

// Phase 3: Evening Reflection
export async function submitReflection(content: string): Promise<ReflectionResponse> {
  return request<ReflectionResponse>("/api/reflections/", {
    method: "POST",
    body: JSON.stringify({ content }),
  });
}

export async function getReflectionStatus(): Promise<ReflectionStatusResponse> {
  return request<ReflectionStatusResponse>("/api/reflections/status");
}

export async function listReflections(limit: number = 20, offset: number = 0): Promise<ReflectionListItem[]> {
  return request<ReflectionListItem[]>(`/api/reflections/?limit=${limit}&offset=${offset}`);
}

// Phase 3: URL Ingestion
export async function captureURL(data: URLCaptureRequest): Promise<CaptureResponse> {
  return request<CaptureResponse>("/api/captures/url", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

// Phase 4: Voice Agent
export interface VoiceStatusResponse {
  available: boolean;
  provider: string | null;
  modes: string[];
}

export async function getVoiceStatus(): Promise<VoiceStatusResponse> {
  return request<VoiceStatusResponse>("/api/voice/status");
}

// Phase 5: Push Notifications
export async function subscribeToNotifications(subscription: PushSubscriptionData): Promise<void> {
  await request("/api/notifications/subscribe", {
    method: "POST",
    body: JSON.stringify(subscription),
  });
}

export async function unsubscribeFromNotifications(subscription: PushSubscriptionData): Promise<void> {
  await request("/api/notifications/subscribe", {
    method: "DELETE",
    body: JSON.stringify(subscription),
  });
}

export async function getNotificationSettings(): Promise<NotificationSettingsResponse> {
  return request<NotificationSettingsResponse>("/api/notifications/settings");
}

export async function updateNotificationSettings(settings: NotificationSettings): Promise<void> {
  await request("/api/notifications/settings", {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

export async function sendTestNotification(): Promise<void> {
  await request("/api/notifications/test", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

// Loci (Memory Palace) API
export async function createLociSession(data: LociCreateRequest): Promise<LociCreateResponse> {
  return request<LociCreateResponse>("/api/loci/create", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function getLociSession(sessionId: string): Promise<LociCreateResponse> {
  return request<LociCreateResponse>(`/api/loci/${encodeURIComponent(sessionId)}`);
}

export async function submitLociRecall(
  sessionId: string,
  data: LociRecallRequest,
): Promise<LociRecallResponse> {
  return request<LociRecallResponse>(`/api/loci/${encodeURIComponent(sessionId)}/recall`, {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function listLociSessions(): Promise<LociListItem[]> {
  return request<LociListItem[]>("/api/loci/");
}

export async function addLociToReviews(sessionId: string): Promise<{ capture_id: string }> {
  return request(`/api/loci/${encodeURIComponent(sessionId)}/reviews`, { method: "POST" });
}

export async function deleteLociSession(sessionId: string): Promise<void> {
  await request(`/api/loci/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}

// Knowledge Graph API
export async function getGraphData(
  minSimilarity: number = 0.7,
  limit: number = 200,
): Promise<GraphDataResponse> {
  return request<GraphDataResponse>(
    `/api/graph/data?min_similarity=${minSimilarity}&limit=${limit}`,
  );
}

export async function getNodeDetail(pointId: string): Promise<NodeDetailResponse> {
  return request<NodeDetailResponse>(`/api/graph/node/${encodeURIComponent(pointId)}`);
}

// Analytics API
export async function getAnalytics(): Promise<AnalyticsResponse> {
  return request<AnalyticsResponse>("/api/stats/analytics");
}

export async function getRetentionCurve(weeks: number = 12): Promise<RetentionCurveResponse> {
  return request<RetentionCurveResponse>(`/api/stats/retention-curve?weeks=${weeks}`);
}

export async function getWeakAreas(limit: number = 10): Promise<WeakAreasResponse> {
  return request<WeakAreasResponse>(`/api/stats/weak-areas?limit=${limit}`);
}

export async function getActivity(days: number = 90): Promise<ActivityResponse> {
  return request<ActivityResponse>(`/api/stats/activity?days=${days}`);
}

// Question Bank
export async function listQuestions(params: {
  limit?: number; offset?: number; search?: string;
  question_type?: string; state?: number; sort?: string;
  order?: string; capture_id?: string; tag?: string;
}): Promise<QuestionListResponse> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
  });
  return request<QuestionListResponse>(`/api/questions/?${qs.toString()}`);
}

export async function getQuestionDetail(id: string): Promise<QuestionDetail> {
  return request<QuestionDetail>(`/api/questions/${encodeURIComponent(id)}`);
}

export async function updateQuestion(id: string, data: { question_text?: string; answer_text?: string; mnemonic_hint?: string; question_type?: string }): Promise<QuestionDetail> {
  return request<QuestionDetail>(`/api/questions/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(data) });
}

export async function deleteQuestion(id: string): Promise<void> {
  await request(`/api/questions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function bulkDeleteQuestions(ids: string[]): Promise<{ deleted_count: number }> {
  return request(`/api/questions/bulk-delete`, { method: "POST", body: JSON.stringify({ question_ids: ids }) });
}

export async function rescheduleQuestion(id: string, action: string, days?: number): Promise<void> {
  await request(`/api/questions/${encodeURIComponent(id)}/reschedule`, { method: "POST", body: JSON.stringify({ action, days }) });
}

export async function getQuestionStats(): Promise<QuestionStatsSummary> {
  return request<QuestionStatsSummary>(`/api/questions/stats/summary`);
}

// Stats APIs
export async function getTopicCoverage() {
  return request<TopicCoverageResponse>('/api/stats/topic-coverage');
}

export async function getWeakCategories() {
  return request<WeakCategoriesResponse>('/api/stats/weak-categories');
}

export async function getStreakInfo() {
  return request<StreakInfoResponse>('/api/stats/streak-info');
}

// Focus session
export async function startFocusSession(categories: string[], limit = 10) {
  return request<DueQuestionsResponse>('/api/reviews/focus-session', {
    method: 'POST',
    body: JSON.stringify({ categories, limit }),
  });
}

// Memory Gym
export async function recordGymSession(data: GymSessionRequest): Promise<GymSessionResponse> {
  return request<GymSessionResponse>('/api/gym/', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function getGymStats(): Promise<GymStatsResponse> {
  return request<GymStatsResponse>('/api/gym/stats');
}

// Learning settings and quality checks
export async function getLearningSettings(): Promise<LearningSettings> {
  return request<LearningSettings>("/api/learning/settings");
}

export async function setTargetRetention(desiredRetention: number): Promise<LearningSettings> {
  return request<LearningSettings>("/api/learning/settings", {
    method: "PUT",
    body: JSON.stringify({ desired_retention: desiredRetention }),
  });
}

export async function tuneSchedule(): Promise<LearningSettings> {
  return request<LearningSettings>("/api/learning/tune", { method: "POST" });
}

export async function resetTuning(): Promise<LearningSettings> {
  return request<LearningSettings>("/api/learning/tune", { method: "DELETE" });
}

export async function getGradingAgreement(): Promise<GradingAgreement> {
  return request<GradingAgreement>("/api/learning/grading");
}

export async function getAiUsage(days = 30): Promise<AiUsage> {
  return request<AiUsage>(`/api/learning/ai-usage?days=${days}`);
}

// Memory upkeep
export async function getMemorySuggestions(): Promise<MemorySuggestion[]> {
  return request<MemorySuggestion[]>("/api/memory/suggestions");
}

/** keepId is the fact to keep; null keeps both. */
export async function resolveSuggestion(id: string, keepId: string | null): Promise<void> {
  await request(`/api/memory/suggestions/${encodeURIComponent(id)}/resolve`, {
    method: "POST",
    body: JSON.stringify({ keep_id: keepId }),
  });
}

export async function getRetiredFacts(): Promise<RetiredFact[]> {
  return request<RetiredFact[]>("/api/memory/history");
}

export async function restoreFact(id: string): Promise<void> {
  await request(`/api/memory/facts/${encodeURIComponent(id)}/restore`, { method: "POST" });
}

export async function runTidy(): Promise<{ suggestions: number }> {
  return request<{ suggestions: number }>("/api/memory/tidy", { method: "POST" });
}

// What the learner mixes up
export async function getMixups(): Promise<Mixup[]> {
  return request<Mixup[]>("/api/memory/mixups");
}

export async function markMixupFixed(id: string): Promise<void> {
  await request(`/api/memory/mixups/${encodeURIComponent(id)}/fixed`, { method: "POST" });
}

export async function deleteMixup(id: string): Promise<void> {
  await request(`/api/memory/mixups/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function getLastCall(): Promise<LastCall | null> {
  return request<LastCall | null>("/api/voice/last-call");
}

export async function forgetCall(id: string): Promise<void> {
  await request(`/api/voice/calls/${encodeURIComponent(id)}`, { method: "DELETE" });
}
