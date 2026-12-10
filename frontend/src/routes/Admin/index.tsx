import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, getAdminFeedback, type AdminFeedbackItem } from '../../lib/api'
import styles from './Admin.module.css'

type Summary = { total: number; up: number; down: number; withNotes: number }

/** Simple admin view of viewer feedback (admins only; others see "not available"). */
export function AdminFeedback() {
  const [summary, setSummary] = useState<Summary | null>(null)
  const [items, setItems] = useState<AdminFeedbackItem[]>([])
  const [error, setError] = useState('')
  const [onlyDown, setOnlyDown] = useState(false)

  useEffect(() => {
    getAdminFeedback()
      .then((data) => {
        setSummary(data.summary)
        setItems(data.items)
      })
      .catch((reason: unknown) => setError(reason instanceof ApiError && reason.status === 404
        ? 'This page is not available.'
        : reason instanceof Error ? reason.message : 'Feedback could not be loaded.'))
  }, [])

  const shown = onlyDown ? items.filter((item) => item.rating === -1) : items
  return (
    <section aria-labelledby="admin-feedback-title" className={`shell ${styles.wrap}`}>
      <h1 id="admin-feedback-title">Viewer feedback</h1>
      {error && <p className={styles.error} role="alert">{error}</p>}
      {summary && (
        <dl className={styles.summary}>
          <div><dt>Total</dt><dd>{summary.total}</dd></div>
          <div><dt>👍</dt><dd>{summary.up}</dd></div>
          <div><dt>👎</dt><dd>{summary.down}</dd></div>
          <div><dt>With notes</dt><dd>{summary.withNotes}</dd></div>
          <div><dt>Clear rate</dt><dd>{summary.total ? `${Math.round((100 * summary.up) / summary.total)}%` : '—'}</dd></div>
        </dl>
      )}
      {summary && (
        <label className={styles.filter}>
          <input checked={onlyDown} onChange={(event) => setOnlyDown(event.target.checked)} type="checkbox" /> Only 👎
        </label>
      )}
      {summary && shown.length === 0 && <p className={styles.empty}>No feedback yet.</p>}
      {shown.length > 0 && (
        <div className={styles.tableWrap}>
          <table>
            <thead><tr><th>When</th><th>Video</th><th>Audience</th><th>Rating</th><th>What was unclear</th></tr></thead>
            <tbody>
              {shown.map((item) => (
                <tr key={`${item.videoId}-${item.updatedAt}`}>
                  <td className="mono">{item.updatedAt ? new Date(item.updatedAt).toLocaleString() : ''}</td>
                  <td><Link to={`/app/videos/${encodeURIComponent(item.videoId)}`}>{item.title || item.videoId}</Link></td>
                  <td>{item.audience}</td>
                  <td>{item.rating === 1 ? '👍' : '👎'}</td>
                  <td>{item.unclear}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
