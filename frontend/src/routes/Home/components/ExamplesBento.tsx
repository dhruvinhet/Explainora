import { type MutableRefObject, type PointerEvent } from 'react'
import { Link } from 'react-router-dom'
import { exampleThumbnails } from '../../../assets/examples'
import { useReveal, useSpotlight } from '../../../hooks'
import { examplePromptRoute } from '../../../lib/videoDraft'
import styles from '../Home.module.css'

interface ExampleCardProps {
  category: string
  thumbnail: string
  title: string
  big?: boolean
  delay: number
}

// Suggested questions, not finished videos: a card fills the composer above
// with its question so the user can generate it.
function ExampleCard({ category, thumbnail, title, big = false, delay }: ExampleCardProps) {
  const reveal = useReveal<HTMLAnchorElement>()
  const spotlightRef = useSpotlight<HTMLAnchorElement>()

  const handlePointerMove = (event: PointerEvent<HTMLAnchorElement>) => {
    if (!window.matchMedia('(hover: hover) and (prefers-reduced-motion: no-preference)').matches) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const x = (event.clientX - bounds.left) / bounds.width - 0.5
    const y = (event.clientY - bounds.top) / bounds.height - 0.5
    event.currentTarget.style.transform = `translateY(-4px) rotateX(${-y * 6}deg) rotateY(${x * 6}deg)`
  }

  const handlePointerLeave = (event: PointerEvent<HTMLAnchorElement>) => {
    event.currentTarget.style.transform = ''
  }

  const setRefs = (element: HTMLAnchorElement | null) => {
    ;(reveal.ref as MutableRefObject<HTMLAnchorElement | null>).current = element
    ;(spotlightRef as MutableRefObject<HTMLAnchorElement | null>).current = element
  }

  return (
    <Link
      aria-label={`Try this question: ${title}`}
      className={`${styles.vcard} ${big ? styles.big : ''} ${styles.reveal} ${reveal.className}`}
      onPointerLeave={handlePointerLeave}
      onPointerMove={handlePointerMove}
      ref={setRefs}
      style={{ transitionDelay: `${delay}ms` }}
      to={examplePromptRoute(title)}
    >
      <div className={styles.media}>
        <img alt="" decoding="async" loading="lazy" src={thumbnail} />
      </div>
      <div className={styles.body}>
        <span className={styles.badge}>{category}</span>
        <h3>{title}</h3>
        <div className={styles['try-cta']}>Try this <span aria-hidden="true">→</span></div>
      </div>
    </Link>
  )
}

export function ExamplesBento() {
  const heading = useReveal<HTMLDivElement>()

  return (
    <section className={styles.sec}>
      <div className="shell">
        <div
          className={`${styles['sec-head']} ${styles.reveal} ${heading.className}`}
          ref={heading.ref}
          style={{ transitionDelay: '0ms' }}
        >
          <h2>Not sure what to ask?</h2>
          <p>Pick a question to fill in the composer, then generate it.</p>
        </div>
        <div className={styles.bento}>
          <ExampleCard
            big
            category="AI"
            delay={90}
            thumbnail={exampleThumbnails.neural}
            title="How do neural networks learn?"
          />
          <div className={styles['bento-side']}>
            <ExampleCard
              category="Computer science"
              delay={180}
              thumbnail={exampleThumbnails.compiler}
              title="How does a compiler understand code?"
            />
            <ExampleCard
              category="Science"
              delay={270}
              thumbnail={exampleThumbnails.moon}
              title="Why doesn't the Moon fall onto Earth?"
            />
          </div>
        </div>
      </div>
    </section>
  )
}
