import { useEffect, useState } from 'react'
import { approveScript } from '../../lib/api'
import type { JobScript, ScriptEdits } from '../../lib/types'
import { Button } from '../../components/Button/Button'
import styles from './ScriptPanel.module.css'

type Draft = Record<number, { title: string; narration: string }>

function clock(iso?: string | null) {
  if (!iso) return ''
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat(undefined, { timeStyle: 'short' }).format(date)
}

/**
 * The written answer appears seconds after the job starts, then the script
 * (one line per scene). When the owner asked to review it, each scene's title
 * and narration can be edited before the render starts; otherwise the render
 * continues on its own.
 */
export function ScriptPanel({ jobId, script, reviewSubmitted }: { jobId: string; script: JobScript; reviewSubmitted?: boolean }) {
  const scenes = script.storyboard?.scenes ?? []
  const [draft, setDraft] = useState<Draft>({})
  const [submitting, setSubmitting] = useState(false)
  const [submitted, setSubmitted] = useState(false)
  const [error, setError] = useState('')
  const reviewing = script.awaitingReview && !reviewSubmitted && !submitted
  const answer = script.answer

  useEffect(() => {
    if (!reviewing) setDraft({})
  }, [reviewing])

  const edit = (index: number, field: 'title' | 'narration', value: string) => {
    const scene = scenes.find((item) => item.index === index)
    if (!scene) return
    setDraft((current) => ({
      ...current,
      [index]: { title: current[index]?.title ?? scene.title, narration: current[index]?.narration ?? scene.narration, [field]: value },
    }))
  }

  const approve = async () => {
    const edits: ScriptEdits = {
      scenes: scenes
        .filter((scene) => draft[scene.index] && (draft[scene.index].title !== scene.title || draft[scene.index].narration !== scene.narration))
        .map((scene) => ({ index: scene.index, title: draft[scene.index].title.trim(), narration: draft[scene.index].narration.trim() })),
    }
    setSubmitting(true)
    setError('')
    try {
      await approveScript(jobId, edits)
      setSubmitted(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The script could not be approved.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section aria-labelledby="script-panel-title" className={styles.panel} data-testid="script-panel">
      <div className={styles.answer}>
        <div className="eyebrow" id="script-panel-title">The answer</div>
        {answer.title && <h3>{answer.title}</h3>}
        {answer.direct_answer && <p className={styles.direct}>{answer.direct_answer}</p>}
        {Boolean(answer.steps?.length) && (
          <ol className={styles.steps}>
            {answer.steps?.map((step) => <li key={step.heading}><b>{step.heading}.</b> {step.explanation}</li>)}
          </ol>
        )}
        {answer.example && <p className={styles.extra}><b>Example.</b> {answer.example}</p>}
        {answer.analogy && <p className={styles.extra}><b>Think of it like this.</b> {answer.analogy}</p>}
      </div>

      <div className={styles.script}>
        <div className={styles.head}>
          <span className="eyebrow">Script</span>
          {reviewing && <span className={styles.hint}>Edit anything, then approve. Starts automatically{clock(script.reviewDeadline) ? ` at ${clock(script.reviewDeadline)}` : ''}.</span>}
          {(submitted || reviewSubmitted) && script.awaitingReview && <span className={styles.hint} role="status">Approved — rendering your edits.</span>}
        </div>
        {scenes.length === 0 && <p className={styles.waiting}>Turning the answer into scenes…</p>}
        <ol className={styles.scenes}>
          {scenes.map((scene) => (
            <li key={scene.index}>
              <span className={styles.n}>{String(scene.index + 1).padStart(2, '0')}</span>
              {reviewing
                ? (
                  <div className={styles.fields}>
                    <input aria-label={`Scene ${scene.index + 1} title`} maxLength={80} onChange={(event) => edit(scene.index, 'title', event.target.value)} value={draft[scene.index]?.title ?? scene.title} />
                    <textarea aria-label={`Scene ${scene.index + 1} narration`} onChange={(event) => edit(scene.index, 'narration', event.target.value)} rows={3} value={draft[scene.index]?.narration ?? scene.narration} />
                  </div>
                )
                : <div><b>{scene.title}</b><p>{scene.narration}</p></div>}
            </li>
          ))}
        </ol>
        {reviewing && scenes.length > 0 && (
          <div className={styles.actions}>
            <Button disabled={submitting} onClick={() => void approve()}>{submitting ? 'Approving…' : 'Approve and render'}</Button>
          </div>
        )}
        {error && <p className={styles.error} role="alert">{error}</p>}
      </div>
    </section>
  )
}
