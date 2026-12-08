import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AUDIENCE_OPTIONS,
  DURATION_OPTIONS,
  MAX_VIDEO_PROMPT_LENGTH,
  VISUAL_STYLES,
  saveVideoDraft,
  suggestVideoDraft,
  type VideoDraft,
  type VisualStyle,
} from '../../lib/videoDraft'
import type { Audience } from '../../lib/types'
import styles from './ChatWidget.module.css'

export function VideoDraftCard({ subject, maxDuration, onNavigate }: {
  subject?: string
  maxDuration: number
  onNavigate: () => void
}) {
  const navigate = useNavigate()
  const [topic, setTopic] = useState('')
  const [draft, setDraft] = useState<VideoDraft | null>(() => subject ? suggestVideoDraft(subject) : null)
  const [error, setError] = useState('')
  const editorRef = useRef<HTMLFormElement>(null)
  const ready = draft !== null

  useEffect(() => {
    if (ready) editorRef.current?.scrollIntoView({ block: 'nearest', behavior: 'instant' })
  }, [ready])

  if (!draft) {
    return (
      <form className={styles.draftForm} onSubmit={(event) => {
        event.preventDefault()
        if (topic.trim()) setDraft(suggestVideoDraft(topic))
      }}>
        <label>Video topic
          <input value={topic} onChange={(event) => setTopic(event.target.value)} maxLength={MAX_VIDEO_PROMPT_LENGTH} placeholder="Photosynthesis for a 10-year-old" required />
        </label>
        <button disabled={!topic.trim()} type="submit">Draft a prompt</button>
      </form>
    )
  }

  const duration = draft.duration <= maxDuration ? draft.duration : 2

  function openStudio(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!draft?.prompt.trim()) return
    try {
      const route = saveVideoDraft({ ...draft, duration, prompt: draft.prompt.trim() })
      onNavigate()
      navigate(route)
    } catch {
      setError('I couldn’t open the draft in Studio. You can copy the prompt and paste it there.')
    }
  }

  return (
    <form aria-label="Video draft" className={styles.draftForm} onSubmit={openStudio} ref={editorRef}>
      <label>Prompt
        <textarea maxLength={MAX_VIDEO_PROMPT_LENGTH} onChange={(event) => setDraft({ ...draft, prompt: event.target.value })} rows={3} value={draft.prompt} required />
      </label>
      <div className={styles.draftSettings}>
        <label>Audience
          <select onChange={(event) => setDraft({ ...draft, audience: event.target.value as Audience })} value={draft.audience}>
            {AUDIENCE_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
        </label>
        <label>Length
          <select onChange={(event) => {
            const option = DURATION_OPTIONS.find(({ value }) => String(value) === event.target.value)
            if (option) setDraft({ ...draft, duration: option.value })
          }} value={duration}>
            {DURATION_OPTIONS.filter((option) => option.value <= maxDuration).map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
        </label>
        <label>Visual style
          <select onChange={(event) => setDraft({ ...draft, style: event.target.value as VisualStyle })} value={draft.style}>
            {VISUAL_STYLES.map((style) => <option key={style}>{style}</option>)}
          </select>
        </label>
      </div>
      <button disabled={!draft.prompt.trim()} type="submit">Open in Studio <span aria-hidden="true">↗</span></button>
      {error && <p role="alert">{error}</p>}
    </form>
  )
}
