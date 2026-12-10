import { type CSSProperties, type MouseEvent, type PointerEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { exampleThumbnails } from '../../../assets/examples'
import { useReveal, useSpotlight } from '../../../hooks'
import { examplePromptRoute } from '../../../lib/videoDraft'
import styles from '../Sections.module.css'

// Starting points, not finished videos: each card opens Studio with the
// question filled in. The only finished sample is the one in the hero and
// the "Real output" section.
const EXAMPLES: ReadonlyArray<{ title: string; category: string; thumbnail: keyof typeof exampleThumbnails }> = [
  { title: 'How do F1 cars corner so fast?', category: 'Engineering', thumbnail: 'car' },
  { title: 'How does a compiler understand code?', category: 'Computer science', thumbnail: 'compiler' },
  { title: "Why doesn't the Moon fall to Earth?", category: 'Science', thumbnail: 'moon' },
]

export function LandingExamples() {
  const reveal = useReveal<HTMLDivElement>()
  return (
    <section className={`${styles.section} ${styles.fit}`} id="examples">
      <div className="shell">
        <div className={styles.sectionHead}>
          <div className="eyebrow">Try a question</div>
          <h2>See ideas become explanations</h2>
          <p>Pick a question to open it in Studio, ready to generate.</p>
        </div>
        <div className={`${styles.exampleGrid} ${styles.reveal} ${reveal.className}`} ref={reveal.ref}>
          <ExampleCard {...EXAMPLES[0]} big />
          <div className={styles.exampleSide}>
            <ExampleCard {...EXAMPLES[1]} />
            <ExampleCard {...EXAMPLES[2]} />
          </div>
        </div>
      </div>
    </section>
  )
}

function ExampleCard({ title, category, thumbnail, big = false }: typeof EXAMPLES[number] & { big?: boolean }) {
  const spotlight = useSpotlight<HTMLAnchorElement>()
  const navigate = useNavigate()
  const to = examplePromptRoute(title)

  const resetTilt = (event: PointerEvent<HTMLAnchorElement>) => {
    event.currentTarget.style.transform = ''
  }

  const tilt = (event: PointerEvent<HTMLAnchorElement>) => {
    if (!window.matchMedia('(hover:hover) and (prefers-reduced-motion:no-preference)').matches) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const x = (event.clientX - bounds.left) / bounds.width - .5
    const y = (event.clientY - bounds.top) / bounds.height - .5
    event.currentTarget.style.transform = `rotateX(${-y * 3}deg) rotateY(${x * 3}deg)`
  }

  const openWithTransition = (event: MouseEvent<HTMLAnchorElement>) => {
    const transitionDocument = document as Document & { startViewTransition?: (update: () => void) => void }
    if (!transitionDocument.startViewTransition) return
    event.preventDefault()
    transitionDocument.startViewTransition(() => navigate(to))
  }

  return (
    <Link aria-label={`Try this question in Studio: ${title}`} className={`${styles.exampleCard} ${big ? styles.exampleBig : ''}`} onClick={openWithTransition} onPointerLeave={resetTilt} onPointerMove={tilt} ref={spotlight} style={{ viewTransitionName: `example-${thumbnail}` } as CSSProperties} to={to}>
      <span className={styles.exampleMedia}>
        <img alt="" decoding="async" loading="lazy" src={exampleThumbnails[thumbnail]} />
      </span>
      <span className={styles.exampleBody}>
        <span className={styles.category}>{category}</span>
        <strong>{title}</strong>
      </span>
      <span className={styles.cardButton}>Try this</span>
    </Link>
  )
}
