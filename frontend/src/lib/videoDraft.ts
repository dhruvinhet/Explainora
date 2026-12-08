import type { Audience } from './types'

export const MAX_VIDEO_PROMPT_LENGTH = 500

export const AUDIENCE_OPTIONS = [
  { label: 'Beginner', value: 'beginner' },
  { label: 'Intermediate', value: 'intermediate' },
  { label: 'Developer', value: 'developer' },
] as const satisfies readonly { label: string; value: Audience }[]

export const DURATION_OPTIONS = [
  { label: '2 min', value: 2 },
  { label: '4 min', value: 4 },
  { label: '6 min', value: 6 },
] as const

export const VISUAL_STYLES = ['Clean diagrams', 'Whiteboard', 'Blueprint'] as const
export type VisualStyle = typeof VISUAL_STYLES[number]
export type VideoDuration = typeof DURATION_OPTIONS[number]['value']

export interface VideoDraft {
  prompt: string
  audience: Audience
  duration: VideoDuration
  style: VisualStyle
}

const STORAGE_KEY = 'simi_chat_video_draft'

export function suggestVideoDraft(topic: string): VideoDraft {
  const subject = topic.trim().replace(/[.!]+$/, '')
  const youngAudience = /\b(?:kids?|children|child|year[- ]old|elementary school)\b/i.test(subject)
  const developerAudience = /\b(?:developers?|programmers?|software engineers?|technical audience)\b/i.test(subject)
  const intermediateAudience = /\b(?:intermediate|college students?|some background)\b/i.test(subject)
  const guidance = ' Use a concrete example and a step-by-step visual walkthrough.'
  const focus = subject.slice(0, MAX_VIDEO_PROMPT_LENGTH - guidance.length - 'Explain .'.length).trimEnd()
  return {
    prompt: `${focus.endsWith('?') ? focus : `Explain ${focus}.`}${guidance}`,
    audience: developerAudience && !youngAudience ? 'developer' : intermediateAudience && !youngAudience ? 'intermediate' : 'beginner',
    duration: 2,
    style: youngAudience ? 'Whiteboard' : developerAudience ? 'Blueprint' : 'Clean diagrams',
  }
}

export function saveVideoDraft(draft: VideoDraft) {
  const id = crypto.randomUUID()
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ ...draft, id }))
  return `/app?draft=${id}`
}

export function readVideoDraft(id: string | null): VideoDraft | undefined {
  if (!id) return
  try {
    const saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? 'null') as (Partial<VideoDraft> & { id?: string }) | null
    if (saved?.id !== id || typeof saved.prompt !== 'string' || !saved.prompt.trim()) return
    const { prompt, audience, duration, style } = saved
    if (!audience || !AUDIENCE_OPTIONS.some((option) => option.value === audience)) return
    if (!duration || !DURATION_OPTIONS.some((option) => option.value === duration)) return
    if (!style || !VISUAL_STYLES.includes(style)) return
    return { prompt: prompt.slice(0, MAX_VIDEO_PROMPT_LENGTH), audience, duration, style }
  } catch {
    return undefined
  }
}
