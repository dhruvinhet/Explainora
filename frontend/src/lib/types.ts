export type Audience = 'beginner' | 'intermediate' | 'developer'
export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'canceled'
export type SceneStatus = 'pending' | 'active' | 'done'

export interface Scene {
  index: number
  title: string
  narration: string
  status: SceneStatus
  imageUrl?: string
  videoUrl?: string
  /** Measured position of this scene in the final video (seconds). */
  startSec?: number
  durationSec?: number
}

export interface VisualWarning {
  code: string
  message: string
  scene_ids: number[]
}

export interface Job {
  id: string
  prompt: string
  audience: Audience
  style: string
  durationSec: number
  status: JobStatus
  percent: number
  elapsedSec: number
  stage: string
  detail?: string
  scenes: Scene[]
  error?: string
  visualWarnings: VisualWarning[]
  /** Answer-first pipeline: the written answer, then the script. */
  script?: JobScript
  reviewSubmitted?: boolean
}

export interface AnswerStep {
  heading: string
  explanation: string
}

export interface WrittenAnswer {
  title?: string
  direct_answer?: string
  steps?: AnswerStep[]
  example?: string
  analogy?: string
  misconception?: string
  key_terms?: { term: string; definition: string }[]
  takeaways?: string[]
  markdown?: string
}

export interface ScriptScene {
  index: number
  title: string
  narration: string
  template?: string
}

export interface JobScript {
  answer: WrittenAnswer
  storyboard: {
    title?: string
    budget?: { scene_words_range?: [number, number] | null }
    scenes: ScriptScene[]
  } | null
  awaitingReview: boolean
  reviewDeadline?: string | null
}

export interface ScriptEdits {
  title?: string
  scenes?: { index: number; title?: string; narration?: string }[]
}

export interface TranscriptWord {
  w: string
  s: number
  e: number
}

export interface TranscriptScene {
  scene_index: number
  title: string
  start_seconds: number
  duration_seconds?: number
  words: TranscriptWord[]
  /** Caption lines as [start, end) word ranges (same as burnt-in captions). */
  lines?: [number, number][]
}

export interface VideoFeedback {
  rating: 1 | -1
  unclear?: string | null
}

export interface SceneRedo {
  id: string
  scene_index: number
  status: 'queued' | 'running' | 'completed' | 'failed'
  detail?: string | null
  error_message?: string | null
}

export interface VideoSummary {
  id: string
  title: string
  durationSec: number
  audience: string
  createdAt: string
  posterUrl?: string
  status: 'ready' | 'generating'
  progressPercent?: number
}

export interface VideoDetail {
  id: string
  title: string
  description: string
  audience: string
  durationSec: number
  style: string
  scenes: Scene[]
  coverage: string[]
  coverageSceneMap: number[]
  videoUrl: string
  posterUrl?: string
  /** True when captions are rendered into the frames; null when unknown. */
  captionsBurnedIn?: boolean | null
  visualWarnings?: VisualWarning[]
  request?: VideoRequest
  /** Answer-first videos: takeaways, written answer, transcript and scene tools. */
  interactive?: boolean
  answer?: { title?: string; directAnswer?: string; markdown?: string }
  takeaways?: string[]
  transcript?: TranscriptScene[]
  sceneRedo?: { limit: number }
  sceneRedosUsed?: number
  feedback?: VideoFeedback | null
}

/** The inputs a video was generated from (used by Edit and Duplicate). */
export interface VideoRequest {
  prompt: string
  audience: string
  style: string
  durationSec: number
  sourceDocument: { id: string; name: string } | null
}

export type LibrarySort = 'newest' | 'oldest' | 'title' | 'duration'

export interface VideoPage {
  videos: VideoSummary[]
  total: number
  nextOffset: number | null
}

export interface GenerationInput {
  prompt: string
  audience: Audience
  style: string
  durationSec: number
  sourceFile?: File
  /** Reuse a document already stored with an earlier video. */
  sourceDocumentId?: string
  /** Pause after the script is written so it can be edited and approved. */
  review?: boolean
}
