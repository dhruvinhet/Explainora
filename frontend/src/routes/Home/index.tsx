import { useSearchParams } from 'react-router-dom'
import { draftFromPrompt, readVideoDraft } from '../../lib/videoDraft'
import { Composer } from './components/Composer'
import { ExamplesBento } from './components/ExamplesBento'
import { Footer } from './components/Footer'
import { Hero } from './components/Hero'
import { ProcessSteps } from './components/ProcessSteps'

export function Home() {
  const [searchParams] = useSearchParams()
  const draftId = searchParams.get('draft')
  const promptParam = searchParams.get('prompt')
  const studioDraft = readVideoDraft(draftId) ?? draftFromPrompt(promptParam)

  return (
    <section aria-label="Home">
      <Hero />
      <Composer key={draftId ?? promptParam ?? 'composer'} studioDraft={studioDraft} />
      <ExamplesBento />
      <ProcessSteps />
      <Footer />
    </section>
  )
}
