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
}
