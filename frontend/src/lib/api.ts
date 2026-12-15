import type {
  Audience,
  GenerationInput,
  Job,
  JobScript,
  JobStatus,
  LibrarySort,
  Scene,
  SceneRedo,
  SceneStatus,
  ScriptEdits,
  VideoDetail,
  VideoPage,
  VideoSummary,
  VideoFeedback,
  VisualWarning,
  WrittenAnswer,
} from './types'
import type { PaidPlan } from './plans'
import { getAccessToken, isSupabaseConfigured } from './supabase'

export const BACKEND_PATHS = {
  api: '/api',
  media: '/media',
  outputs: '/outputs',
  segments: '/segments',
  socket: '/socket.io',
} as const

function relativePath(base: string, path = '') {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  return path ? `${base}${normalizedPath}` : base
}

export function apiPath(path = '') {
  return relativePath(BACKEND_PATHS.api, path)
}

export function mediaPath(path = '') {
  return relativePath(BACKEND_PATHS.media, path)
}

export function outputPath(path = '') {
  return relativePath(BACKEND_PATHS.outputs, path)
}

export function segmentPath(path = '') {
  return relativePath(BACKEND_PATHS.segments, path)
}

export class ApiError extends Error {
  readonly status: number
  readonly payload: unknown

  constructor(status: number, payload: unknown) {
    const message = typeof payload === 'object'
      && payload !== null
      && 'error' in payload
      && typeof payload.error === 'string'
      ? payload.error
      : `Request failed with status ${status}`
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.payload = payload
  }
}

export async function apiRequest<T>(
  path: string,
  { allowAnonymous = false, ...init }: RequestInit & { allowAnonymous?: boolean } = {},
): Promise<T> {
  const headers = new Headers(init.headers)
  const accessToken = await getAccessToken()
  if (isSupabaseConfigured && !accessToken && !allowAnonymous) {
    throw new ApiError(401, { error: 'Please sign in before using the studio.' })
  }
  if (accessToken && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${accessToken}`)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await fetch(apiPath(path), {
    ...init,
    headers,
  })
  const contentType = response.headers.get('content-type') ?? ''
  const payload: unknown = contentType.includes('application/json')
    ? await response.json()
    : await response.text()

  if (!response.ok) throw new ApiError(response.status, payload)
  return payload as T
}

export type ChatAction = 'sign_up' | 'sign_in' | 'reset_password' | 'account' | 'plans' | 'studio' | 'library' | 'refund' | 'support'

export interface ChatReply {
  topic: string | null
  reply: string
  actions: ChatAction[]
  draftSubject?: string
}

export function sendSupportMessage(message: string, previousTopic: string | null) {
  return apiRequest<ChatReply>('/chat', {
    method: 'POST',
    allowAnonymous: true,
    body: JSON.stringify({ message, previousTopic }),
    signal: AbortSignal.timeout(15000),
  })
}

export interface PublicStats {
  explanations: number
  scenesRendered: number
  averageScenes: number | null
}

/** Real product totals counted from stored videos (cached by the server). */
export function getPublicStats() {
  return apiRequest<PublicStats>('/public/stats', {
    allowAnonymous: true,
    signal: AbortSignal.timeout(10000),
  })
}

export interface AccountQuota {
  planId: 'free' | 'pro' | 'pro_ultra'
  limit: number
  remaining: number
  resetsAt: string | null
}

export async function getAccountQuota() {
  const { quota } = await apiRequest<{ quota: AccountQuota | null }>('/account/quota', {
    cache: 'no-store',
    signal: AbortSignal.timeout(10000),
  })
  return quota
}

interface RawScene {
  index?: number
  title?: string
  narration?: string
  status?: string
  image_url?: string | null
  imageUrl?: string | null
  video_url?: string | null
  videoUrl?: string | null
  duration_seconds?: number | null
  durationSec?: number | null
}

interface RawJob {
  job_id?: string
  prompt?: string
  audience?: string
  style?: string
  target_duration_seconds?: number
  status?: string
  progress?: number
  elapsed_sec?: number
  stage?: string
  detail?: string
  scenes?: RawScene[]
  error?: string
  visual_warnings?: VisualWarning[]
  script?: {
    answer?: WrittenAnswer
    storyboard?: JobScript['storyboard']
    awaiting_review?: boolean
    review_deadline?: string | null
  } | null
  review_submitted?: boolean
}

function normalizeScript(raw: RawJob['script']): JobScript | undefined {
  if (!raw || typeof raw !== 'object' || !raw.answer) return undefined
  return {
    answer: raw.answer,
    storyboard: raw.storyboard && Array.isArray(raw.storyboard.scenes) ? raw.storyboard : null,
    awaitingReview: Boolean(raw.awaiting_review),
    reviewDeadline: raw.review_deadline ?? null,
  }
}

function normalizeAudience(value?: string): Audience {
  const audience = value?.toLowerCase()
  if (audience === 'intermediate' || audience === 'developer') return audience
  return 'beginner'
}

function normalizeJobStatus(value?: string): JobStatus {
  if (value === 'completed' || value === 'done') return 'done'
  if (value === 'failed' || value === 'error') return 'error'
  if (value === 'canceled' || value === 'cancelled') return 'canceled'
  if (value === 'running') return 'running'
  return 'queued'
}

function normalizeSceneStatus(value?: string): SceneStatus {
  if (value === 'done') return 'done'
  if (value === 'active') return 'active'
  return 'pending'
}

function normalizeScene(scene: RawScene, fallbackIndex: number): Scene {
  const index = Number.isFinite(scene.index) ? Number(scene.index) : fallbackIndex
  const imageUrl = scene.imageUrl ?? scene.image_url ?? undefined
  const videoUrl = scene.videoUrl ?? scene.video_url ?? undefined
  const durationSec = Number(scene.durationSec ?? scene.duration_seconds)
  return {
    index,
    title: scene.title?.trim() || `Scene ${index + 1}`,
    narration: scene.narration ?? '',
    status: normalizeSceneStatus(scene.status),
    ...(imageUrl ? { imageUrl } : {}),
    ...(videoUrl ? { videoUrl } : {}),
    ...(Number.isFinite(durationSec) && durationSec > 0 ? { durationSec } : {}),
  }
}

function normalizeJob(raw: RawJob, requestedId: string): Job {
  return {
    id: raw.job_id || requestedId,
    prompt: raw.prompt ?? '',
    audience: normalizeAudience(raw.audience),
    style: raw.style || 'default',
    durationSec: Math.max(0, Number(raw.target_duration_seconds) || 0),
    status: normalizeJobStatus(raw.status),
    percent: Math.min(100, Math.max(0, Number(raw.progress) || 0)),
    elapsedSec: Math.max(0, Number(raw.elapsed_sec) || 0),
    stage: raw.stage || 'queued',
    detail: raw.detail,
    scenes: (raw.scenes ?? []).map(normalizeScene),
    error: raw.error,
    visualWarnings: Array.isArray(raw.visual_warnings) ? raw.visual_warnings : [],
    script: normalizeScript(raw.script),
    reviewSubmitted: Boolean(raw.review_submitted),
  }
}

function backendStyle(style: string) {
  const normalized = style.trim().toLowerCase()
  if (normalized === 'clean diagrams' || normalized === 'clean-diagrams') return 'clean-diagrams'
  if (normalized === 'whiteboard') return 'mono'
  if (normalized === 'blueprint') return 'ocean'
  return 'default'
}

export async function startGeneration(input: GenerationInput): Promise<{ id: string }> {
  const payload = {
    prompt: input.prompt,
    audience: input.audience,
    style: backendStyle(input.style),
    duration_seconds: input.durationSec,
    mode: 'streaming',
    ...(input.review ? { review: true } : {}),
    ...(input.sourceDocumentId && !input.sourceFile ? { source_document_id: input.sourceDocumentId } : {}),
  }
  const body = input.sourceFile
    ? (() => {
        const form = new FormData()
        Object.entries(payload).forEach(([key, value]) => form.append(key, String(value)))
        form.append('document', input.sourceFile as File)
        return form
      })()
    : JSON.stringify(payload)
  const result = await apiRequest<{ job_id: string }>('/videos', {
    method: 'POST',
    body,
  })
  return { id: result.job_id }
}

export async function getJob(id: string): Promise<Job> {
  const raw = await apiRequest<RawJob>(`/jobs/${encodeURIComponent(id)}`)
  return normalizeJob(raw, id)
}

/** Re-run a failed or canceled job from the request stored with that job. */
export async function retryGeneration(id: string): Promise<{ id: string }> {
  const result = await apiRequest<{ job_id: string }>(`/jobs/${encodeURIComponent(id)}/retry`, {
    method: 'POST',
  })
  return { id: result.job_id }
}

export function cancelGeneration(id: string) {
  return apiRequest<{ job_id: string; status: 'canceled' }>(
    `/jobs/${encodeURIComponent(id)}`,
    { method: 'DELETE' },
  )
}

/** A problem keeping a job's status up to date (null once it recovers). */
export interface TrackingIssue {
  message: string
  /** The job cannot be tracked any more (signed out, not found). */
  fatal: boolean
  /** Seconds until the next attempt for a temporary failure. */
  retryInSec?: number
}

export const JOB_POLL_VISIBLE_MS = 2000
export const JOB_POLL_HIDDEN_MS = 10000
const JOB_POLL_MAX_BACKOFF_MS = 30000

function isFatalTrackingError(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
}

function retryAfterMs(error: unknown) {
  if (!(error instanceof ApiError) || typeof error.payload !== 'object' || error.payload === null) return 0
  const seconds = Number((error.payload as { retry_after_seconds?: unknown }).retry_after_seconds)
  return Number.isFinite(seconds) && seconds > 0 ? seconds * 1000 : 0
}

/**
 * Poll a job until it finishes. Temporary failures (network errors, 5xx,
 * 429) never stop tracking: they are reported and retried with exponential
 * backoff while the render keeps running server-side. Only 401/403/404 end
 * the subscription. Polling slows down while the tab is hidden.
 */
export function subscribeJob(
  id: string,
  onUpdate: (job: Job) => void,
  onTrackingIssue?: (issue: TrackingIssue | null) => void,
) {
  let stopped = false
  let inFlight = false
  let failures = 0
  let timer: number | undefined
  let controller: AbortController | undefined

  const schedule = (delay: number) => {
    if (stopped) return
    if (timer !== undefined) window.clearTimeout(timer)
    timer = window.setTimeout(() => void poll(), delay)
  }
  const regularDelay = () => (document.visibilityState === 'hidden' ? JOB_POLL_HIDDEN_MS : JOB_POLL_VISIBLE_MS)

  const poll = async () => {
    timer = undefined
    inFlight = true
    controller = new AbortController()
    try {
      const raw = await apiRequest<RawJob>(`/jobs/${encodeURIComponent(id)}`, {
        signal: controller.signal,
        cache: 'no-store',
      })
      if (stopped) return
      if (failures) {
        failures = 0
        onTrackingIssue?.(null)
      }
      const job = normalizeJob(raw, id)
      onUpdate(job)
      if (job.status === 'done' || job.status === 'error' || job.status === 'canceled') return
      schedule(regularDelay())
    } catch (error) {
      if (stopped || (error instanceof DOMException && error.name === 'AbortError')) return
      const message = error instanceof Error ? error.message : 'Render status is temporarily unavailable.'
      if (isFatalTrackingError(error)) {
        onTrackingIssue?.({ message, fatal: true })
        return
      }
      failures += 1
      const delay = Math.max(
        retryAfterMs(error),
        Math.min(JOB_POLL_MAX_BACKOFF_MS, JOB_POLL_VISIBLE_MS * 2 ** (failures - 1)),
      )
      onTrackingIssue?.({ message, fatal: false, retryInSec: Math.round(delay / 1000) })
      schedule(delay)
    } finally {
      inFlight = false
    }
  }

  const onVisibility = () => {
    // Catch up immediately when the tab becomes visible again (not while
    // backing off from failures).
    if (document.visibilityState === 'visible' && !inFlight && failures === 0 && timer !== undefined) {
      window.clearTimeout(timer)
      void poll()
    }
  }
  document.addEventListener('visibilitychange', onVisibility)

  void poll()
  return () => {
    stopped = true
    document.removeEventListener('visibilitychange', onVisibility)
    controller?.abort()
    if (timer !== undefined) window.clearTimeout(timer)
  }
}

export interface LibraryQuery {
  limit?: number
  offset?: number
  sort?: LibrarySort
  q?: string
  audience?: string
}

/** One page of the library, filtered, sorted and paginated by the server. */
export async function listVideos(query: LibraryQuery = {}, signal?: AbortSignal): Promise<VideoPage> {
  const params = new URLSearchParams()
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value))
  })
  const suffix = params.size ? `?${params}` : ''
  const raw = await apiRequest<{ videos: VideoSummary[]; total: number; next_offset: number | null }>(`/videos${suffix}`, { signal })
  return { videos: raw.videos, total: raw.total, nextOffset: raw.next_offset ?? null }
}

/**
 * Delete one of the caller's videos. It is hidden from them (the server keeps
 * the record and files) and the plan's usage count does not change.
 */
export function deleteVideo(id: string) {
  return apiRequest<{ id: string; deleted: boolean }>(`/videos/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export function getVideo(id: string): Promise<VideoDetail> {
  return apiRequest<VideoDetail>(`/videos/${encodeURIComponent(id)}`)
}

export async function getVideoDownloadUrl(id: string): Promise<string> {
  const { download_url } = await apiRequest<{ download_url: string }>(`/videos/${encodeURIComponent(id)}/download`, {
    cache: 'no-store',
    signal: AbortSignal.timeout(15000),
  })
  return download_url
}

export function startBillingCheckout(plan: PaidPlan) {
  return apiRequest<{ checkout_url: string }>('/billing/checkout', {
    method: 'POST',
    body: JSON.stringify({ plan: plan === 'Pro Ultra' ? 'pro_ultra' : 'pro' }),
  })
}

/**
 * The server rate-limits the request and, when allowed, has Supabase send
 * the recovery email. The browser never asks Supabase directly, so the
 * limiter controls delivery. The reply is the same whether or not the
 * account exists.
 */
export function requestPasswordRecovery(email: string) {
  return apiRequest<{ accepted: boolean }>('/account/password-reset-request', {
    method: 'POST',
    allowAnonymous: true,
    body: JSON.stringify({ email }),
  })
}

export function recordPasswordResetComplete() {
  return apiRequest<{ recorded: boolean }>('/account/password-reset-complete', { method: 'POST' })
}

export function changeAccountPassword(
  currentPassword: string,
  newPassword: string,
  confirmation: string,
) {
  return apiRequest<{ changed: boolean; reauthentication_required: boolean }>('/account/password', {
    method: 'POST',
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
      new_password_confirmation: confirmation,
    }),
  })
}

export function deleteAccount(currentPassword: string, confirmation: string) {
  return apiRequest<{ deleted: boolean; pending?: boolean; message?: string }>('/account', {
    method: 'DELETE',
    body: JSON.stringify({ current_password: currentPassword, confirmation }),
  })
}

/** Approve the script (with optional edits) so rendering starts now. */
export function approveScript(id: string, edits: ScriptEdits = {}) {
  return apiRequest<{ approved: boolean }>(`/jobs/${encodeURIComponent(id)}/script`, {
    method: 'POST',
    body: JSON.stringify({ edits }),
  })
}

/** Re-render one scene of a finished video with a simpler explanation. */
export function simplifyScene(videoId: string, sceneIndex: number) {
  return apiRequest<{ redo: SceneRedo; remaining: number }>(
    `/videos/${encodeURIComponent(videoId)}/scenes/${sceneIndex}/simplify`,
    { method: 'POST' },
  )
}

export function listSceneRedos(videoId: string) {
  return apiRequest<{ redos: SceneRedo[]; limit: number }>(`/videos/${encodeURIComponent(videoId)}/redos`)
}

/** Ask Eko about one scene of a video. */
export function askAboutScene(videoId: string, sceneIndex: number, question: string) {
  return apiRequest<{ reply: string; scene_index: number }>(`/videos/${encodeURIComponent(videoId)}/ask`, {
    method: 'POST',
    body: JSON.stringify({ scene_index: sceneIndex, question }),
  })
}

export function sendVideoFeedback(videoId: string, rating: 1 | -1, unclear?: string) {
  return apiRequest<VideoFeedback>(`/videos/${encodeURIComponent(videoId)}/feedback`, {
    method: 'POST',
    body: JSON.stringify({ rating, ...(unclear?.trim() ? { unclear: unclear.trim() } : {}) }),
  })
}

export interface AdminFeedbackItem {
  videoId: string
  title?: string | null
  audience?: string | null
  rating: 1 | -1
  unclear?: string | null
  updatedAt?: string | null
}

export function getAdminFeedback() {
  return apiRequest<{ summary: { total: number; up: number; down: number; withNotes: number }; items: AdminFeedbackItem[] }>(
    '/admin/feedback',
  )
}
