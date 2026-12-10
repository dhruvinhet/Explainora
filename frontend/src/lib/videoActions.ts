import { getVideo, getVideoDownloadUrl } from './api'
import type { VideoDetail } from './types'
import { draftFromVideo, saveVideoDraft } from './videoDraft'

/**
 * Studio route prefilled with every input of an existing video (prompt,
 * audience, duration, style and its stored source document).
 */
export async function videoDraftRoute(video: string | VideoDetail) {
  const detail = typeof video === 'string' ? await getVideo(video) : video
  const request = detail.request ?? {
    prompt: detail.title,
    audience: detail.audience,
    style: detail.style,
    durationSec: detail.durationSec,
    sourceDocument: null,
  }
  return saveVideoDraft(draftFromVideo(request))
}

export async function downloadVideo(id: string) {
  window.location.assign(await getVideoDownloadUrl(id))
}

export function videoLink(id: string) {
  return `${window.location.origin}/app/videos/${encodeURIComponent(id)}`
}

export async function copyVideoLink(id: string) {
  await navigator.clipboard.writeText(videoLink(id))
}
