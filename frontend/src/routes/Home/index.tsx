import { useSearchParams } from 'react-router-dom'
import { readVideoDraft } from '../../lib/videoDraft'
import { Composer } from './components/Composer'
import { ExamplesBento } from './components/ExamplesBento'
import { Footer } from './components/Footer'
import { Hero } from './components/Hero'
import { ProcessSteps } from './components/ProcessSteps'

export function Home() {
  const [searchParams] = useSearchParams()
  const draftId = searchParams.get('draft')

  return (
    <section aria-label="Home">
      <Hero />
      <Composer key={draftId ?? 'composer'} studioDraft={readVideoDraft(draftId)} />
      <ExamplesBento />
      <ProcessSteps />
      <Footer />
    </section>
  )
}
