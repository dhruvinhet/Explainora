import { useEffect, type CSSProperties } from 'react'
import groundEffectPoster from '../../../assets/examples/ground-effect.png'
import { Paper } from '../../../components/Paper/Paper'
import { useReveal, useSpotlight } from '../../../hooks'
import styles from '../Sections.module.css'

export function Showcase() {
  const reveal = useReveal<HTMLDivElement>()
  const renderedSpotlight = useSpotlight<HTMLElement>()
  useEffect(() => {
    const grid = reveal.ref.current
    if (!grid) return
    let frame = 0
    const update = () => {
      window.cancelAnimationFrame(frame)
      frame = window.requestAnimationFrame(() => {
        const section = grid.closest('section') as HTMLElement | null
        const sticky = window.matchMedia('(min-width:901px)').matches && section
        const bounds = (sticky || grid).getBoundingClientRect()
        const travel = sticky ? Math.max(1, sticky.offsetHeight - window.innerHeight) : window.innerHeight * .56
        const progress = sticky
          ? Math.min(1, Math.max(0, (84 - bounds.top) / travel))
          : Math.min(1, Math.max(0, (window.innerHeight * .82 - bounds.top) / travel))
        grid.style.setProperty('--resolve', progress.toFixed(3))
      })
    }
    update()
    window.addEventListener('scroll', update, { passive: true })
    window.addEventListener('resize', update)
    return () => {
      window.cancelAnimationFrame(frame)
      window.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
    }
  }, [reveal.ref])

  return (
    <section className={`${styles.section} ${styles.showcase} ${styles.sequenceSection}`} id="showcase">
      <div className={`shell ${styles.sequenceInner}`}>
        <div className={styles.sectionHead}>
          <div className="eyebrow">Notes to visual</div>
          <h2>Your rough notes, rendered clearly</h2>
          <p>Bring the messy thinking. Explainora turns it into a visual story with structure, narration, and polish.</p>
        </div>
        <div className={`${styles.showcaseGrid} ${styles.reveal} ${reveal.className}`} ref={reveal.ref} style={{ '--resolve': 0 } as CSSProperties}>
          <Paper className={styles.notesPaper} tape={false}>
            <h3 className="hand">F1 aerodynamics — notes</h3>
            <ul className="hand">
              <li><i />air moves around + under car</li>
              <li><i />wings create <span>downforce</span></li>
              <li><i />floor speeds up the airflow</li>
              <li><i />more grip, but also more drag</li>
            </ul>
          </Paper>
          <div className={styles.renderArrow} aria-hidden="true"><b>→</b><span className="hand">Explainora renders it</span></div>
          <article className={styles.renderedCard} ref={renderedSpotlight}>
            <div className={styles.renderedMedia}>
              <img alt="Side view of an F1 car with the floor, rear wing, and front wing labeled" decoding="async" loading="lazy" src={groundEffectPoster} />
            </div>
            <div className={styles.renderedCaption}><b className="mono">04</b><div><strong>Ground effect</strong><p>Air accelerates beneath the floor, lowering pressure and pulling the car toward the track.</p></div></div>
          </article>
        </div>
      </div>
    </section>
  )
}
