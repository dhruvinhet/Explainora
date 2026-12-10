import type { Scene, TranscriptScene } from './types'

function timestamp(seconds: number) {
  const clamped = Math.max(0, seconds)
  const hours = Math.floor(clamped / 3600)
  const minutes = Math.floor((clamped % 3600) / 60)
  const secs = clamped % 60
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${secs.toFixed(3).padStart(6, '0')}`
}

function sentences(text: string) {
  return (text.match(/[^.!?]+[.!?]+["')\]]*|[^.!?]+$/g) ?? [])
    .map((part) => part.trim())
    .filter(Boolean)
}

/** True when every scene has a measured position in the final video. */
export function hasMeasuredTimeline(scenes: Scene[]) {
  return scenes.length > 0 && scenes.every((scene) => (
    Number.isFinite(scene.startSec) && Number.isFinite(scene.durationSec) && (scene.durationSec ?? 0) > 0
  ))
}

/**
 * WebVTT captions from each scene's narration. Cues never cross the scene's
 * measured start/end; inside a scene each sentence gets a share of the time
 * proportional to its length.
 */
export function narrationCaptions(scenes: Scene[]) {
  if (!hasMeasuredTimeline(scenes)) return ''
  const cues: string[] = []
  for (const scene of scenes) {
    const start = scene.startSec as number
    const duration = scene.durationSec as number
    const parts = sentences(scene.narration)
    const totalLength = parts.reduce((sum, part) => sum + part.length, 0)
    let cursor = start
    for (const part of parts) {
      const length = (part.length / Math.max(1, totalLength)) * duration
      const end = Math.min(start + duration, cursor + length)
      if (end - cursor >= 0.2) cues.push(`${timestamp(cursor)} --> ${timestamp(end)}\n${part}`)
      cursor = end
    }
  }
  return cues.length ? `WEBVTT\n\n${cues.join('\n\n')}\n` : ''
}

/**
 * WebVTT captions from the narrator's word timings and the caption lines the
 * renderer uses for burnt-in captions: each cue starts when its first word is
 * said and ends when its last word ends.
 */
export function wordCaptions(transcript: TranscriptScene[]) {
  const cues: string[] = []
  for (const scene of transcript) {
    const words = scene.words ?? []
    for (const [start, end] of scene.lines ?? []) {
      const line = words.slice(start, end)
      if (!line.length || !line.every((word) => Number.isFinite(word.s) && Number.isFinite(word.e))) continue
      const from = line[0].s
      const to = Math.max(line[line.length - 1].e, from + 0.2)
      cues.push(`${timestamp(from)} --> ${timestamp(to)}\n${line.map((word) => word.w).join(' ')}`)
    }
  }
  return cues.length ? `WEBVTT\n\n${cues.join('\n\n')}\n` : ''
}
