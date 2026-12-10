import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { listSceneRedos, sendVideoFeedback, simplifyScene } from '../../lib/api'
import { askEkoAboutScene } from '../../lib/ekoScene'
import type { TranscriptScene, VideoFeedback } from '../../lib/types'
import styles from './Interactive.module.css'

export function Takeaways({ items }: { items: string[] }) {
  if (!items.length) return null
  return (
    <section aria-labelledby="takeaways-title" className={styles.takeaways}>
      <h2 id="takeaways-title">Key takeaways</h2>
      <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </section>
  )
}

/** The written answer the video was made from (plain markdown subset). */
export function WrittenAnswer({ markdown }: { markdown?: string }) {
  const blocks = useMemo(() => {
    const out: { kind: 'h' | 'p' | 'li'; text: string }[] = []
    for (const raw of (markdown ?? '').split('\n')) {
      const line = raw.trim()
      if (!line) continue
      if (line.startsWith('#')) out.push({ kind: 'h', text: line.replace(/^#+\s*/, '') })
      else if (/^([-*]|\d+\.)\s+/.test(line)) out.push({ kind: 'li', text: line.replace(/^([-*]|\d+\.)\s+/, '') })
      else out.push({ kind: 'p', text: line })
    }
    return out
  }, [markdown])
  if (!blocks.length) return null
  const strip = (text: string) => text.replace(/\*\*(.+?)\*\*/g, '$1')
  return (
    <details className={styles.answer}>
      <summary>Read the written answer</summary>
      <div className={styles.answerBody}>
        {blocks.map((block, index) => block.kind === 'h'
          ? <h3 key={index}>{strip(block.text)}</h3>
          : block.kind === 'li' ? <p className={styles.li} key={index}>• {strip(block.text)}</p> : <p key={index}>{strip(block.text)}</p>)}
      </div>
    </details>
  )
}

function lineStart(scene: TranscriptScene, start: number) {
  return scene.words[start]?.s ?? scene.start_seconds
}

/**
 * Clickable transcript: every caption line seeks the video to the moment it is
 * said; the line and word being spoken are highlighted.
 */
export function Transcript({ transcript, time, onSeek }: { transcript: TranscriptScene[]; time: number; onSeek: (seconds: number) => void }) {
  const listRef = useRef<HTMLDivElement>(null)
  const activeKey = useMemo(() => {
    for (const scene of transcript) {
      for (const [start, end] of scene.lines ?? [[0, scene.words.length]]) {
        const first = scene.words[start]
        const last = scene.words[end - 1]
        if (first && last && time >= first.s - 0.05 && time < last.e + 0.25) return `${scene.scene_index}:${start}`
      }
    }
    return ''
  }, [time, transcript])

  useEffect(() => {
    const list = listRef.current
    const active = list?.querySelector<HTMLElement>('[data-active="true"]')
    if (!list || !active) return
    const top = active.offsetTop - list.clientHeight / 2 + active.offsetHeight / 2
    if (Math.abs(list.scrollTop - top) > active.offsetHeight) list.scrollTo({ top, behavior: 'auto' })
  }, [activeKey])

  if (!transcript.length) return null
  return (
    <section aria-labelledby="transcript-title" className={styles.transcript}>
      <h2 id="transcript-title">Transcript</h2>
      <div className={styles.lines} ref={listRef}>
        {transcript.map((scene) => (
          <div className={styles.tscene} key={scene.scene_index}>
            <button className={styles.tsceneTitle} onClick={() => onSeek(scene.start_seconds)} type="button">
              <span className="mono">{String(scene.scene_index + 1).padStart(2, '0')}</span> {scene.title}
            </button>
            <p>
              {(scene.lines ?? [[0, scene.words.length] as [number, number]]).map(([start, end]) => {
                const key = `${scene.scene_index}:${start}`
                const active = key === activeKey
                return (
                  <button
                    aria-label={`Play from ${Math.floor(lineStart(scene, start) / 60)}:${String(Math.floor(lineStart(scene, start) % 60)).padStart(2, '0')}`}
                    className={styles.tline}
                    data-active={active ? 'true' : undefined}
                    data-start={lineStart(scene, start)}
                    key={key}
                    onClick={() => onSeek(lineStart(scene, start))}
                    type="button"
                  >
                    {scene.words.slice(start, end).map((word, offset) => (
                      <span className={active && time >= word.s && time < word.e + 0.05 ? styles.spoken : undefined} key={start + offset}>{word.w} </span>
                    ))}
                  </button>
                )
              })}
            </p>
          </div>
        ))}
      </div>
    </section>
  )
}

/** "Ask about this scene" (Eko) and "Explain this part simpler" (re-render). */
export function SceneTools({ videoId, sceneIndex, sceneTitle, limit, used, onRedone }: {
  videoId: string
  sceneIndex: number
  sceneTitle: string
  limit: number
  used: number
  onRedone: (sceneIndex: number) => void
}) {
  const [redo, setRedo] = useState<{ id: string; scene: number } | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [remaining, setRemaining] = useState(Math.max(0, limit - used))

  useEffect(() => setRemaining(Math.max(0, limit - used)), [limit, used])

  useEffect(() => {
    if (!redo) return
    let stopped = false
    const poll = async () => {
      try {
        const { redos } = await listSceneRedos(videoId)
        const current = redos.find((item) => item.id === redo.id)
        if (stopped || !current) return
        if (current.status === 'completed') {
          setRedo(null)
          setStatus(`Scene ${redo.scene + 1} was re-explained more simply.`)
          onRedone(redo.scene)
          return
        }
        if (current.status === 'failed') {
          setRedo(null)
          setStatus('')
          setRemaining((value) => Math.min(limit, value + 1))
          setError(current.error_message || 'The scene could not be redone. It did not count toward your limit.')
          return
        }
        setStatus(current.detail || 'Rewriting the scene…')
      } catch {
        // Keep polling; the redo continues on the server.
      }
      if (!stopped) timer = window.setTimeout(() => void poll(), 2500)
    }
    let timer = window.setTimeout(() => void poll(), 1500)
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [limit, onRedone, redo, videoId])

  const simplify = async () => {
    setError('')
    setStatus('Starting…')
    try {
      const result = await simplifyScene(videoId, sceneIndex)
      setRemaining(result.remaining)
      setRedo({ id: result.redo.id, scene: sceneIndex })
      setStatus('Rewriting the scene…')
    } catch (reason) {
      setStatus('')
      setError(reason instanceof Error ? reason.message : 'The scene could not be redone.')
    }
  }

  return (
    <div className={styles.tools} data-testid="scene-tools">
      <span className={styles.toolsLabel}>Scene {String(sceneIndex + 1).padStart(2, '0')}</span>
      <button className={styles.tool} onClick={() => askEkoAboutScene({ videoId, sceneIndex, sceneTitle })} type="button">Ask about this scene</button>
      <button className={styles.tool} disabled={Boolean(redo) || remaining <= 0} onClick={() => void simplify()} title={remaining <= 0 ? `This video has used its ${limit} scene redos` : undefined} type="button">
        {redo ? 'Re-explaining…' : 'Explain this part simpler'}
      </button>
      <span className={styles.toolsHint}>{remaining} of {limit} redos left</span>
      {status && <p className={styles.toolsStatus} role="status">{status}</p>}
      {error && <p className={styles.toolsError} role="alert">{error}</p>}
    </div>
  )
}

export function FeedbackWidget({ videoId, initial }: { videoId: string; initial?: VideoFeedback | null }) {
  const [rating, setRating] = useState<1 | -1 | null>(initial?.rating ?? null)
  const [note, setNote] = useState(initial?.unclear ?? '')
  const [saved, setSaved] = useState(Boolean(initial))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const save = async (value: 1 | -1, text = note) => {
    setRating(value)
    setSaving(true)
    setError('')
    try {
      await sendVideoFeedback(videoId, value, text)
      setSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Feedback could not be saved.')
    } finally {
      setSaving(false)
    }
  }

  const submitNote = (event: FormEvent) => {
    event.preventDefault()
    if (rating) void save(rating, note)
  }

  return (
    <section aria-labelledby="feedback-title" className={styles.feedback}>
      <h2 id="feedback-title">Was this explanation clear?</h2>
      <div className={styles.thumbs} role="group" aria-label="Rate this video">
        <button aria-pressed={rating === 1} disabled={saving} onClick={() => void save(1)} type="button">👍 Yes</button>
        <button aria-pressed={rating === -1} disabled={saving} onClick={() => { setRating(-1); setSaved(false) }} type="button">👎 Not really</button>
      </div>
      {rating === -1 && (
        <form className={styles.note} onSubmit={submitNote}>
          <label htmlFor="feedback-note">What was unclear? (optional)</label>
          <textarea id="feedback-note" maxLength={1000} onChange={(event) => setNote(event.target.value)} rows={3} value={note} />
          <button className={styles.tool} disabled={saving} type="submit">{saving ? 'Sending…' : 'Send feedback'}</button>
        </form>
      )}
      {saved && !saving && <p className={styles.toolsStatus} role="status">Thanks — your feedback was saved.</p>}
      {error && <p className={styles.toolsError} role="alert">{error}</p>}
    </section>
  )
}
