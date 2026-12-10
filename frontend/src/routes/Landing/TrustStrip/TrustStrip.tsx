import { useEffect, useState } from 'react'
import { usePublicStats, useReveal } from '../../../hooks'
import styles from '../Sections.module.css'

function useMetric(target: number, active: boolean) {
  const [value, setValue] = useState(0)

  useEffect(() => {
    if (!active) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setValue(target)
      return
    }
    let frame = 0
    const started = performance.now()
    const tick = (now: number) => {
      const progress = Math.min(1, (now - started) / 1100)
      const eased = 1 - Math.pow(1 - progress, 3)
      setValue(Math.round(target * eased))
      if (progress < 1) frame = window.requestAnimationFrame(tick)
    }
    frame = window.requestAnimationFrame(tick)
    return () => window.cancelAnimationFrame(frame)
  }, [active, target])

  return value
}

export function TrustStrip() {
  const reveal = useReveal<HTMLElement>()
  const stats = usePublicStats()
  const explanations = useMetric(stats?.explanations ?? 0, reveal.revealed)
  const scenes = useMetric(stats?.scenesRendered ?? 0, reveal.revealed)

  return (
    <section className={`${styles.strip} ${styles.reveal} ${reveal.className}`} ref={reveal.ref} aria-label="Explainora metrics">
      <div className={`shell ${styles.stripInner}`}>
        <div className={styles.trustMain}>
          <p>Ideas made visible for curious minds, students, and teams</p>
          {stats && (
            <div className={styles.metrics}>
              <span><b className="mono">{explanations.toLocaleString()}</b> explanations generated</span>
              <span><b className="mono">{scenes.toLocaleString()}</b> scenes rendered</span>
            </div>
          )}
        </div>
        <div className={styles.breadth}>
          <div className={styles.topicMarquee} aria-label="Topics include Physics, Code, Biology, Finance, History and Design"><div>{['Physics','Code','Biology','Finance','History','Design','Physics','Code','Biology','Finance','History','Design'].map((topic, index) => <span key={`${topic}-${index}`}>{topic}<i>·</i></span>)}</div></div>
        </div>
      </div>
    </section>
  )
}
