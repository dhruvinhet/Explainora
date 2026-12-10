import { useEffect, useRef, useState, type CSSProperties, type PointerEvent } from 'react'
import { useCountUp, useMagnetic, usePublicStats } from '../../../hooks'
import { Button, ButtonLink } from '../../../components/Button/Button'
import { SampleVideoDialog, type SampleVideoDialogHandle } from '../../../components/SampleVideoDialog/SampleVideoDialog'
import { SAMPLE_VIDEO } from '../../../lib/sampleVideo'
import styles from './Hero.module.css'

type DemoPhase = 'typing' | 'generating' | 'ready'
type DemoStyle = CSSProperties & { '--fill'?: number; '--px'?: string; '--py'?: string }

// The animated demo replays the real sample: the question typed is the one
// that produced the video its play button opens.
const DEMO_QUESTION = `${SAMPLE_VIDEO.prompt}?`

export function LandingHero() {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const [phase, setPhase] = useState<DemoPhase>(reduced ? 'ready' : 'typing')
  const [typed, setTyped] = useState(reduced ? DEMO_QUESTION : '')
  const [generation, setGeneration] = useState(reduced ? 100 : 0)
  const heroRef = useRef<HTMLElement>(null)
  const demoRef = useRef<HTMLDivElement>(null)
  const sampleRef = useRef<SampleVideoDialogHandle>(null)
  const primaryRef = useMagnetic<HTMLAnchorElement>(.18, 72, 1)
  const stats = usePublicStats()
  const count = useCountUp(stats?.explanations ?? 0)

  const restartDemo = () => {
    setTyped('')
    setGeneration(0)
    setPhase(reduced ? 'ready' : 'typing')
  }

  const openVideoDemo = () => sampleRef.current?.open()

  useEffect(() => {
    if (reduced) return
    if (phase === 'typing') {
      if (typed.length < DEMO_QUESTION.length) {
        const timer = window.setTimeout(() => setTyped(DEMO_QUESTION.slice(0, typed.length + 1)), 38)
        return () => window.clearTimeout(timer)
      }
      const timer = window.setTimeout(() => { setGeneration(3); setPhase('generating') }, 220)
      return () => window.clearTimeout(timer)
    }
    if (phase === 'generating') {
      if (generation < 100) {
        const timer = window.setTimeout(() => setGeneration((value) => Math.min(100, value + 4)), 38)
        return () => window.clearTimeout(timer)
      }
      const timer = window.setTimeout(() => setPhase('ready'), 180)
      return () => window.clearTimeout(timer)
    }
  }, [generation, phase, reduced, typed.length])

  const moveGrid = (event: PointerEvent<HTMLElement>) => {
    if (reduced) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const x = ((event.clientX - bounds.left) / bounds.width - .5) * 12
    const y = ((event.clientY - bounds.top) / bounds.height - .5) * 12
    heroRef.current?.style.setProperty('--px', `${x}px`)
    heroRef.current?.style.setProperty('--py', `${y}px`)
  }

  return (
    <section className={styles.hero} onPointerMove={moveGrid} ref={heroRef} style={{ '--px': '0px', '--py': '0px' } as DemoStyle}>
      <div className={styles.grid} aria-hidden="true" />
      <div className={`shell ${styles.layout}`}>
        <div className={styles.copy}>
          <div className="eyebrow">AI visual explanations</div>
          <h1>Turn any question into a <span>video.</span></h1>
          <p>Ask a question. Explainora plans the explanation, creates every visual, narrates each scene, and gives you a complete video in minutes.</p>
          <div className={styles.actions}>
            <div className={styles.primaryGroup}>
              <ButtonLink arrow className={styles.primary} ref={primaryRef} to="/app" viewTransition>Start explaining</ButtonLink>
              <small>~6 min · no editing</small>
            </div>
            <Button className={styles.secondary} onClick={openVideoDemo} variant="ghost">▶ <span>Watch a 30s demo</span></Button>
          </div>
          {stats && (
            <div className={styles.trust}>
              <span className={styles.trustCopy}>
                <strong className="num">{count}</strong> explanations generated
                {stats.averageScenes !== null && <><i /> {stats.averageScenes} scenes on average</>}
              </span>
            </div>
          )}
        </div>

        <div className={`${styles.demoWrap} ${phase === 'generating' ? styles.thinkingWrap : ''}`} id="hero-demo" ref={demoRef}>
          <span className={`hand ${styles.scribble}`}>watch it think ✎</span>
          <div className={`${styles.demo} ${phase === 'generating' ? styles.thinking : ''}`}>
            <div className={styles.chrome}>
              <span className={styles.dots}><i /><i /><i /></span>
              <span className={styles.address}>explainora.dev</span>
              <span className={`${styles.status} ${phase === 'ready' ? styles.ready : ''}`}><i />{phase === 'ready' ? 'ready' : 'generating'}</span>
            </div>
            <div className={styles.ask}><b>ASK</b><span>{typed}</span>{phase === 'typing' && <i className={styles.caret} />}</div>
            <div className={styles.morph}>
              <div className={styles.generating} data-active={phase === 'generating'} aria-hidden={phase !== 'generating'}>
                <span className={styles.genRing} style={{ '--fill': generation } as DemoStyle}><b className="num">{generation}%</b></span>
                <small>Building the visual explanation…</small>
              </div>
              <div className={styles.scene} data-active={phase === 'ready'} aria-hidden={phase !== 'ready'}>
                <img alt="" decoding="async" src={SAMPLE_VIDEO.poster} />
                <button aria-label={`Play the sample video: ${DEMO_QUESTION}`} className={styles.play} onClick={openVideoDemo} type="button">▶</button>
                <span className={styles.duration}>{SAMPLE_VIDEO.duration}</span>
                {phase === 'ready' && <svg className={styles.cursor} viewBox="0 0 24 28" aria-hidden="true"><path d="M3 2v20l5.4-5.1 4.2 8.5 4-2-4.1-8.1H20z" /></svg>}
              </div>
            </div>
            <div className={styles.progress} aria-hidden="true">
              <i style={{ '--fill': phase === 'ready' ? 1 : phase === 'generating' ? generation / 100 : .08 } as DemoStyle} />
            </div>
            <button className={styles.restart} onClick={restartDemo} type="button">↻ Restart demo</button>
          </div>
        </div>
      </div>
      <a className={styles.scrollCue} href="#sample"><span>Scroll to explore</span><i aria-hidden="true">↓</i></a>
      <SampleVideoDialog ref={sampleRef} />
    </section>
  )
}
